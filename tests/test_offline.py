"""Offline tests: no model calls, no network beyond localhost."""

import asyncio
import json
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import websockets

from agent import documents
from agent.ledger import Ledger, LedgerError

ROOT = Path(__file__).resolve().parents[1]
NOTE = "Uniform load w = 1.5 kip/ft on a span L = 20 ft."


def ledger_with_inputs():
  ledger = Ledger()
  ledger.record_input("w", 1.5, "kip/ft", "note.txt", "w = 1.5 kip/ft", NOTE)
  ledger.record_input("L", 20, "ft", "note.txt", "L = 20 ft", NOTE)
  return ledger


def test_calculate_converts_units():
  ledger = ledger_with_inputs()
  ledger.calculate("M", "w * L**2 / 8", "kip*ft")
  assert ledger.entries["M"]["quantity"].magnitude == pytest.approx(75)
  ledger.calculate("M_in", "M", "kip*inch")
  assert ledger.entries["M_in"]["quantity"].magnitude == pytest.approx(900)


def test_rejects_bad_values():
  ledger = ledger_with_inputs()
  with pytest.raises(LedgerError, match="unit mismatch"):
    ledger.calculate("bad", "w + L", "ft")
  with pytest.raises(LedgerError, match="not found"):
    ledger.record_input("x", 25, "ft", "note.txt", "L = 25 ft", NOTE)
  with pytest.raises(LedgerError, match="does not contain"):
    ledger.record_input("x", 25, "ft", "note.txt", "L = 20 ft", NOTE)
  with pytest.raises(LedgerError, match="not in the ledger"):
    ledger.calculate("bad", "unknown * 2", "ft")
  with pytest.raises(LedgerError):
    ledger.calculate("bad", "__import__('os')", "ft")


def test_untraced_flags_only_unsupported_numbers():
  ledger = ledger_with_inputs()
  ledger.calculate("M", "w * L**2 / 8", "kip*ft")
  text = "Per ASCE 7-22 Section 12.8, M = 75.0 kip-ft. Deflection is 0.83 in."
  flagged = ledger.untraced(text)
  assert len(flagged) == 1 and flagged[0].startswith("0.83")


def test_untraced_ignores_numbering_and_dates():
  ledger = ledger_with_inputs()
  text = ("**Date:** March 30, 2025\n## 14. Loads\n### 3.1 Span\n"
          "15. Check the span.\nIssued 2025-03-30.\nCapacity is 44.7 kip.")
  flagged = ledger.untraced(text)
  assert len(flagged) == 1 and flagged[0].startswith("44.7")


def test_extract_and_render():
  import io
  from PIL import Image
  import openpyxl
  book = openpyxl.Workbook()
  book.active.append(["span", 20])
  out = io.BytesIO()
  book.save(out)
  assert "span | 20" in documents.extract_text(out.getvalue(), "a.xlsx")
  image = io.BytesIO()
  Image.new("RGB", (400, 200), "white").save(image, "PNG")
  zoomed = documents.render(image.getvalue(), "d.png", box=[0, 0, 0.5, 0.5])
  assert Image.open(io.BytesIO(zoomed)).size == (200, 100)


def _call(i, tool, **args):
  return {"id": f"c{i}", "type": "function",
          "function": {"name": tool, "arguments": json.dumps(args)}}


# The fake model's replies, in order. It reports an unsupported number first, so
# the gate has to send it back.
SCRIPT = [
    [_call(7, "set_requirements", items=["memo with the moment"]),
     _call(8, "complete_requirement", number=1, evidence="memo.md",
           check="test -s /app/memo.md"),
     _call(1, "set_deliverables", paths=["/app/memo.md"]),
     _call(2, "record_input", name="w", value=1.5, unit="kip/ft",
           path="note.txt", quote="w = 1.5 kip/ft"),
     _call(3, "record_input", name="L", value=20, unit="ft", path="note.txt",
           quote="L = 20 ft"),
     _call(4, "calculate", name="M", formula="w * L**2 / 8", unit="kip*ft"),
     _call(5, "write_file", path="/app/memo.md", content="M = 82.5 kip-ft")],
    "Done, see memo.md.",
    [_call(6, "write_file", path="/app/memo.md", content="M = 75.0 kip-ft")],
    "Fixed: M = 75.0 kip-ft in memo.md.",
]


class FakeModel(BaseHTTPRequestHandler):
  requests = []

  def do_POST(self):
    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
    reply = SCRIPT[len(self.requests)]
    self.requests.append(body)
    message = {"role": "assistant"}
    message.update({"content": reply} if isinstance(reply, str)
                   else {"tool_calls": reply})
    data = json.dumps({
        "id": "x", "object": "chat.completion", "created": 0, "model": "fake",
        "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
    }).encode()
    self.send_response(200)
    self.send_header("Content-Type", "application/json")
    self.send_header("Content-Length", str(len(data)))
    self.end_headers()
    self.wfile.write(data)

  def log_message(self, *args):
    pass


def _free_port():
  with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    return s.getsockname()[1]


async def _evaluate(port):
  """Plays the evaluator: an in-memory task container."""
  import base64
  files = {"note.txt": NOTE.encode()}
  logs = []
  for _ in range(100):
    try:
      ws = await websockets.connect(f"ws://127.0.0.1:{port}")
      break
    except OSError:
      await asyncio.sleep(0.1)
  async with ws:
    await ws.send(json.dumps({
        "type": "task", "instruction": "Write memo.md", "workdir": "/app",
        "limits": {"agent_timeout_sec": 3600}, "mcp_servers": []}))
    async for frame in ws:
      msg = json.loads(frame)
      kind = msg["type"]
      if kind == "done":
        return msg["final_message"], files, logs
      assert kind != "error", msg
      if kind == "log":
        logs.append(msg["text"])
      if "id" not in msg:
        continue
      reply = {"type": "result", "id": msg["id"], "ok": True}
      if kind == "read_file":
        data = files[msg["path"]]
        reply.update(content_b64=base64.b64encode(data).decode(), size=len(data))
      elif kind == "write_file":
        files[msg["path"]] = base64.b64decode(msg["content_b64"])
        reply["size"] = len(files[msg["path"]])
      elif kind == "exec":
        reply.update(exit_code=0, output="")
      await ws.send(json.dumps(reply))


def test_full_task_over_the_protocol():
  model = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
  threading.Thread(target=model.serve_forever, daemon=True).start()
  port = _free_port()
  env = {**os.environ, "PORT": str(port), "MODEL_NAME": "gemini-fake",
         "OPENAI_API_KEY": "not-a-real-key", "NO_PROXY": "127.0.0.1",
         "OPENAI_BASE_URL": f"http://127.0.0.1:{model.server_port}/v1"}
  server = subprocess.Popen([sys.executable, "serve.py"], cwd=ROOT, env=env)
  try:
    final, files, logs = asyncio.run(asyncio.wait_for(_evaluate(port), 60))
  finally:
    server.terminate()
    server.wait(10)
    model.shutdown()
  assert files["/app/memo.md"] == b"M = 75.0 kip-ft"
  assert final == "Fixed: M = 75.0 kip-ft in memo.md."
  assert any("gate round 1" in line for line in logs)
  feedback = FakeModel.requests[2]["messages"][-1]["content"]
  assert "82.5" in feedback


class FakeFiles:
  mcp_servers = []

  def __init__(self):
    self.files = {}

  async def exec(self, command, timeout_sec=120):
    return {"exit_code": 0, "output": ""}

  async def read_file(self, path):
    return self.files.get(path, b"")

  async def write_file(self, path, data):
    self.files[path] = data.encode()
    return len(data)

  async def log(self, text):
    pass


def test_gate_requires_ledger_and_checklist():
  import harness

  async def run():
    agent = harness.Agent(FakeFiles(), None, "gemini-fake")
    agent.session.files["/app/note.txt"] = NOTE.encode()
    agent.session.files["/app/memo.md"] = b"L = 20 ft"
    await agent.dispatch("set_deliverables", {"paths": ["/app/memo.md"]})
    problems = "\n".join(await agent.gate())
    assert "set_requirements" in problems and "No project value" in problems
    await agent.dispatch("set_requirements", {"items": ["state the moment"]})
    assert "1. state the moment" in "\n".join(await agent.gate())
    await agent.dispatch("record_input", {
        "name": "L", "value": 20, "unit": "ft", "path": "/app/note.txt",
        "quote": "L = 20 ft"})
    assert b"L = 20.0  # ft [input]" in agent.session.files[harness.LEDGER_FILE]
    refused = await agent.dispatch("complete_requirement",
                                   {"number": 1, "evidence": "memo line 1"})
    assert "check" in refused and agent.requirements[0][1] is None
    real_exec = agent.session.exec

    async def failing(command, timeout_sec=120):
      return {"exit_code": 1, "output": "moment missing"}
    agent.session.exec = failing
    failed = await agent.dispatch("complete_requirement", {
        "number": 1, "evidence": "memo", "check": "grep moment memo.md"})
    assert "NOT met" in failed and "moment missing" in failed
    assert agent.requirements[0][1] is None
    agent.session.exec = real_exec
    await agent.dispatch("complete_requirement", {
        "number": 1, "evidence": "memo line 1", "check": "grep moment memo.md"})
    assert "check passed" in agent.requirements[0][1]
    assert await agent.gate() == []
    agent.ledger.entries.clear()
    agent.shell_calls = harness.REMIND_AFTER
    assert "record_input" in agent.reminder() and agent.reminder() == ""

  asyncio.run(run())


class FakeMCPSession:
  mcp_servers = [{"name": "apps", "url": "http://127.0.0.1:8000/mcp/"}]

  async def http(self, url, headers, body):
    message = json.loads(body)
    result = {
        "initialize": {"protocolVersion": "2025-06-18"},
        "tools/list": {"tools": [{"name": "read_sheet", "description": "Read"}]},
        "tools/call": {"content": [{"type": "text", "text": "42"}]},
    }.get(message["method"])
    reply = "" if result is None else "data: " + json.dumps(
        {"jsonrpc": "2.0", "id": message.get("id"), "result": result})
    return {"status": 200, "headers": {"mcp-session-id": "s1"},
            "body": reply.encode()}


def test_mcp_search_and_call():
  from agent.mcp import MCPClient

  async def run():
    client = MCPClient(FakeMCPSession())
    assert "apps.read_sheet" in await client.search("read")
    assert await client.call("apps.read_sheet", {}) == "42"

  asyncio.run(run())


def test_rate_limit_waits_as_long_as_the_server_asks(monkeypatch):
  import harness

  class Limited(Exception):
    status_code = 429

  waited = []

  async def fake_sleep(seconds):
    waited.append(seconds)

  async def run():
    session = FakeFiles()
    session.time_left = lambda: None
    agent = harness.Agent(session, None, "gemini-fake")
    monkeypatch.setattr(harness.asyncio, "sleep", fake_sleep)
    waits = iter(harness.RETRY_WAITS)
    assert await agent.recover([], Limited("Please retry in 37.5s."), waits)
    assert await agent.recover([], Limited("'retryDelay': '2s'"), waits)

  asyncio.run(run())
  assert waited == [38.5, 15]


def test_a_long_outage_does_not_end_the_task(monkeypatch):
  import harness

  class Busy(harness.openai.APIError):
    status_code = 503

    def __init__(self):
      Exception.__init__(self, "high demand")

  calls = []

  class Client:
    class chat:
      class completions:
        @staticmethod
        async def create(**kwargs):
          calls.append(1)
          if len(calls) <= 12:
            raise Busy()
          return type("Reply", (), {"usage": None})()

  async def no_sleep(seconds):
    pass

  async def run():
    session = FakeFiles()
    session.time_left = lambda: None
    agent = harness.Agent(session, Client(), "gemini-fake")
    monkeypatch.setattr(harness.asyncio, "sleep", no_sleep)
    await agent.complete([{"role": "user", "content": "hi"}])

  asyncio.run(run())
  assert len(calls) == 13


def test_a_deliverable_without_numbers_needs_no_evidence():
  import harness

  async def run():
    agent = harness.Agent(FakeFiles(), None, "gemini-fake")
    agent.session.files["/app/hello.txt"] = b"HELLO\n"
    await agent.dispatch("set_deliverables", {"paths": ["/app/hello.txt"]})
    assert await agent.gate() == []
    agent.session.files["/app/hello.txt"] = b"MCP-5E84C667"
    assert await agent.gate() == []
    agent.session.files["/app/hello.txt"] = b"M = 75 kip-ft\n"
    assert "No project value" in "\n".join(await agent.gate())

  asyncio.run(run())


@pytest.mark.parametrize("name, value", [("lambda", "1.0"), ("x", "nan")])
def test_a_value_that_would_break_the_exported_module_is_refused(name, value):
  ledger = Ledger()
  with pytest.raises(LedgerError):
    ledger.record_assumption(name, value, "", "code clause")
  compile(ledger.export(), "ledger_values.py", "exec")


def test_a_complex_result_is_refused():
  ledger = ledger_with_inputs()
  with pytest.raises(LedgerError):
    ledger.calculate("r", "sqrt(0 - 4)", "")
  compile(ledger.export(), "ledger_values.py", "exec")


@pytest.mark.parametrize("quote, value", [("L = 2", 2), ("5 kip/ft", 5)])
def test_a_quote_cut_inside_a_number_is_refused(quote, value):
  with pytest.raises(LedgerError, match="not found"):
    Ledger().record_input("x", value, "ft", "note.txt", quote, NOTE)


def test_a_text_file_cannot_be_quoted_as_an_image():
  import harness

  async def run():
    agent = harness.Agent(FakeFiles(), None, "gemini-fake")
    result = await agent.run_tool({"name": "record_input", "arguments": json.dumps({
        "name": "L", "value": 99, "path": "/app/note.txt", "quote": "L = 99",
        "from_image": True})})
    assert result.startswith("error") and not agent.ledger.entries

  asyncio.run(run())


def test_a_deliverable_that_cannot_be_read_still_needs_evidence():
  import harness

  async def run():
    agent = harness.Agent(FakeFiles(), None, "gemini-fake")
    agent.session.files["/app/plan.png"] = b"\x89PNG\x00\x00"
    await agent.dispatch("set_deliverables", {"paths": ["/app/plan.png"]})
    assert "No project value" in "\n".join(await agent.gate())

  asyncio.run(run())


def test_a_model_outage_during_wrap_up_still_ends_the_task(monkeypatch):
  import harness

  async def run():
    session = FakeFiles()
    session.instruction, session.workdir = "task", "/app"
    session.final_message = "draft summary"
    session.time_left = lambda: 10.2
    agent = harness.Agent(session, None, "gemini-fake")

    async def hang(*args, **kwargs):
      await asyncio.sleep(3600)
    monkeypatch.setattr(agent, "complete", hang)
    return await asyncio.wait_for(agent.solve(), 5)

  assert asyncio.run(run()) == "draft summary"


@pytest.mark.parametrize("unit", ["m*9**9**9", "9^9999999", "m**(9**9)", "((m)**9)**9"])
def test_a_unit_that_would_never_finish_is_refused(unit):
  with pytest.raises(LedgerError, match="unsupported unit"):
    Ledger().record_assumption("x", 1, unit, "basis")


@pytest.mark.parametrize("unit", ["kip*ft", "in**4", "ft^-2", "1/s", "m**0.5", "kN·m", "%"])
def test_ordinary_units_are_accepted(unit):
  Ledger().record_assumption("x", 1, unit, "basis")


def test_a_runaway_power_is_refused():
  with pytest.raises(LedgerError):
    Ledger().calculate("y", "((((((10**20)**20)**20)**20)**20)**20)", "")


def test_an_archive_bomb_is_not_unpacked_without_limit():
  import io
  import zipfile
  data = io.BytesIO()
  with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
    for i in range(5):
      archive.writestr(f"{i}.txt", "a" * 19_000_000)
  assert len(documents.extract_text(data.getvalue(), "a.zip")) < 50_001_000
