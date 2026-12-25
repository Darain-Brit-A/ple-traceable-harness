"""The agent loop: one model, task tools, a provenance ledger and a final gate.

The loop structure (retries, context shortening, cache marks, wrap-up) follows
the official kit's `minimal` sample, Apache-2.0, Copyright 2026 Google LLC.

Feature switches, for ablation runs ("1" on, "0" off):
  ENABLE_LEDGER  record inputs and calculate with units       (default 1)
  ENABLE_GATE    check deliverables before finishing          (default 1)
  ENABLE_CHECKLIST  require a list of task requirements       (default 1)
  ENABLE_REVIEW  one extra fresh-context review model call    (default 0)
"""

import asyncio
import base64
import json
import os
import re
import shlex

import openai
import taskbridge

from agent import documents
from agent.ledger import Ledger, LedgerError
from agent.mcp import MCPClient, MCPError

WRAP_UP_SEC = 240
RESULT_CHARS = 20_000
RETRY_WAITS = (5, 15, 30, 60, 120)
LONG_OUTAGE_RETRIES = 15  # further tries, 120 s apart: rides out about 30 minutes
CONTEXT_FULL = re.compile(
    r"context.?(length|window)|prompt is too long|maximum prompt length"
    r"|exceed[^.]{0,40}(token|context)", re.I)
RETRY_AFTER = re.compile(r"(?:retry in |retryDelay\W+)(\d+(?:\.\d+)?)s", re.I)
CUT_KEEP = 1000
MAX_NUDGES = 3
MAX_GATE_ROUNDS = 2
# Shell calls with nothing recorded before the model is reminded once.
REMIND_AFTER = 5
LEDGER_FILE = "/tmp/ledger_values.py"
KEEP_IMAGES = 3

SYSTEM = """You are an expert engineer working on a task in a Linux container with no internet access. \
Your tools act inside it, and bash starts in {workdir}.

Work in this order:
1. Read the task and every file it points to. For drawings and scans, look with view_page and zoom into callouts.
2. Call set_deliverables with the exact output paths the task asks for.
3. Save a complete first draft of each deliverable early, then improve it.
4. Check your work, then reply without calling a tool: a short summary of each deliverable, where it is, and the key results.

Name the code edition and clause you rely on. Never do arithmetic in your head. Do not invent dates, names or project details."""

LEDGER_RULES = """

Every number you report must be traceable. Use record_input for values from project files (with the exact \
quote), record_assumption for code values and assumptions (with the basis), and calculate for every derived \
value. This applies to engineering values: if a task has none, record nothing and set no requirements, and \
never create a file just to have something to quote. Record the inputs BEFORE writing any script. The ledger is saved to /tmp/ledger_values.py; scripts must \
import their values from it (sys.path.insert(0, "/tmp"); from ledger_values import *) instead of typing numbers in."""

CHECKLIST_RULES = """

After reading the task, call set_requirements with every item it demands: each output file, each required \
check or finding, and each limit that must not be exceeded. Call complete_requirement for each one with a \
`check` command that reads the saved deliverable and fails if the requirement is not met (for example, a \
script that opens the file and asserts the value or the column). The harness runs it; a failing check means \
the requirement is not met and the deliverable must be fixed. Do not write checks that cannot fail."""


def _flag(name, default):
  return os.environ.get(name, default) == "1"


def tool(tool_name, description, required=None, **params):
  """An OpenAI function-tool definition; `params` maps names to JSON schemas."""
  schemas = {k: {"type": v} if isinstance(v, str) else v for k, v in params.items()}
  return {"type": "function", "function": {
      "name": tool_name, "description": description,
      "parameters": {"type": "object", "properties": schemas,
                     "required": list(params) if required is None else required}}}


BASE_TOOLS = [
    tool("bash", "Run a bash command (up to timeout seconds, default 120).",
         required=["command"], command="string", timeout="integer"),
    tool("read_file", "Read a text file.", path="string"),
    tool("write_file", "Create or overwrite a text file.",
         path="string", content="string"),
    tool("read_document", "Get the text of a PDF, DOCX, XLSX or ZIP file.",
         path="string"),
    tool("view_page", "Look at a PDF page or image. box=[left,top,right,bottom] "
         "as fractions 0-1 zooms into an area.", required=["path"],
         path="string", page="integer",
         box={"type": "array", "items": {"type": "number"}}),
    tool("set_deliverables", "Declare the absolute output paths the task requires.",
         paths={"type": "array", "items": {"type": "string"}}),
]

LEDGER_TOOLS = [
    tool("record_input", "Record a value from a project file. The quote must be "
         "copied from the file and contain the value.",
         required=["name", "value", "path", "quote"], name="string",
         value="number", unit="string", path="string", quote="string",
         from_image="boolean"),
    tool("record_assumption", "Record a code value or assumption with its basis.",
         required=["name", "value", "basis"], name="string", value="number",
         unit="string", basis="string"),
    tool("calculate", "Compute a named value from ledger names with unit "
         "checking, e.g. formula='w * L**2 / 8', unit='kip*ft'.",
         required=["name", "formula"], name="string", formula="string",
         unit="string"),
    tool("show_ledger", "List every recorded value and its source.", required=[]),
]

CHECKLIST_TOOLS = [
    tool("set_requirements", "List everything the task requires, one per item.",
         items={"type": "array", "items": {"type": "string"}}),
    tool("complete_requirement", "Mark a requirement met. `check` is a shell command "
         "the harness runs; it must read the saved deliverable and exit non-zero "
         "if the requirement is not met.", required=["number", "check"],
         number="integer", evidence="string", check="string"),
]

MCP_TOOLS = [
    tool("mcp_search", "Find project application tools by keywords.",
         required=[], query="string"),
    tool("mcp_call", "Call a tool found with mcp_search.",
         name="string", arguments={"type": "object"}),
]


def clip(text):
  if len(text) <= RESULT_CHARS:
    return text
  half = RESULT_CHARS // 2
  return (f"{text[:half]}\n[... {len(text) - RESULT_CHARS} characters cut ...]\n"
          f"{text[-half:]}")


class Agent:
  """State for one task session."""

  def __init__(self, session, client, model):
    self.session = session
    self.client = client
    self.model = model
    self.ledger = Ledger()
    self.mcp = MCPClient(session)
    self.deliverables = []
    self.requirements = []  # [text, evidence or None]
    self.shell_calls = 0
    self.reminded = False
    self.images = []  # image parts waiting to follow the tool results
    self.use_ledger = _flag("ENABLE_LEDGER", "1")
    self.use_gate = _flag("ENABLE_GATE", "1")
    self.use_review = _flag("ENABLE_REVIEW", "0")
    self.use_checklist = _flag("ENABLE_CHECKLIST", "1")
    self.vision = True
    self.effort = os.environ.get("REASONING_EFFORT") or (
        "max" if any(m in model.lower() for m in ("claude", "glm")) else "high")
    self.max_tokens = int(os.environ.get("MAX_OUTPUT_TOKENS", "32000"))

  def tools(self):
    tools = list(BASE_TOOLS)
    if not self.vision:
      tools = [t for t in tools if t["function"]["name"] != "view_page"]
    if self.use_ledger:
      tools += LEDGER_TOOLS
    if self.use_checklist:
      tools += CHECKLIST_TOOLS
    if self.mcp.servers:
      tools += MCP_TOOLS
    return tools

  # --- tools ---------------------------------------------------------------

  async def read_bytes(self, path):
    return await self.session.read_file(path)

  async def document_text(self, path):
    return documents.extract_text(await self.read_bytes(path), path)

  async def save_ledger(self, message):
    """Makes the ledger importable by scripts; returns `message`."""
    try:
      await self.session.write_file(LEDGER_FILE, self.ledger.export())
    except taskbridge.TaskError as exc:
      await self.session.log(f"could not save the ledger: {exc}")
    return message

  def reminder(self):
    """A one-time note when the model computes without recording anything."""
    if (not self.use_ledger or self.reminded or self.ledger.has_inputs()
        or self.shell_calls < REMIND_AFTER):
      return ""
    self.reminded = True
    return ("\n[harness: nothing is in the ledger yet. Record the inputs with "
            "record_input before calculating; unrecorded work will be sent back.]")

  async def dispatch(self, name, args):
    session = self.session
    if name == "bash":
      self.shell_calls += 1
      result = await session.exec(args["command"], args.get("timeout") or 120)
      return f"exit code {result['exit_code']}\n{result['output']}"
    if name == "read_file":
      return (await self.read_bytes(args["path"])).decode("utf-8", "replace")
    if name == "write_file":
      size = await session.write_file(args["path"], args["content"])
      return f"wrote {size} bytes to {args['path']}"
    if name == "read_document":
      return await self.document_text(args["path"]) or (
          "no extractable text; use view_page")
    if name == "view_page" and self.vision:
      png = documents.render(await self.read_bytes(args["path"]), args["path"],
                             args.get("page") or 1, args.get("box"))
      url = "data:image/png;base64," + base64.b64encode(png).decode()
      self.images.append({"type": "image_url", "image_url": {"url": url}})
      return "the image follows"
    if name == "set_deliverables":
      paths = [str(p) for p in args["paths"]]
      # A task folder is often below the working directory, so a relative path
      # from its instructions would point to the wrong place.
      if not all(p.startswith("/") for p in paths):
        return "error: give absolute paths, such as /filesystem/<folder>/out.zip"
      self.deliverables = paths
      return f"recorded {len(self.deliverables)} deliverables"
    if self.use_ledger and name == "record_input":
      text = None
      if not args.get("from_image"):
        text = await self.document_text(args["path"])
      elif not args["path"].lower().endswith(documents.IMAGE_TYPES + (".pdf",)):
        return "error: from_image is only for images and PDF drawings; quote the text"
      return await self.save_ledger(self.ledger.record_input(
          args["name"], args["value"], args.get("unit", ""), args["path"],
          args["quote"], text))
    if self.use_ledger and name == "record_assumption":
      return await self.save_ledger(self.ledger.record_assumption(
          args["name"], args["value"], args.get("unit", ""), args["basis"]))
    if self.use_ledger and name == "calculate":
      return await self.save_ledger(self.ledger.calculate(
          args["name"], args["formula"], args.get("unit", "")))
    if self.use_ledger and name == "show_ledger":
      return self.ledger.describe()
    if self.use_checklist and name == "set_requirements":
      done = dict(self.requirements)  # keep evidence when the list is revised
      self.requirements = [[str(t), done.get(str(t))] for t in args["items"]]
      return "\n".join(f"{i}. {t}" for i, (t, _) in enumerate(self.requirements, 1))
    if self.use_checklist and name == "complete_requirement":
      number = int(args["number"])
      evidence, check = str(args.get("evidence", "")).strip(), str(args.get("check", "")).strip()
      if not 1 <= number <= len(self.requirements) or not check:
        return ("error: give a listed requirement number and a `check` shell "
                "command that exits 0 only if the saved deliverable meets it")
      result = await session.exec(check, 120)
      if result["exit_code"] != 0:
        return (f"requirement {number} NOT met: the check exited with "
                f"{result['exit_code']}\n{str(result['output'])[-1500:]}")
      self.requirements[number - 1][1] = f"{evidence} [check passed: {check[:200]}]"
      left = sum(e is None for _, e in self.requirements)
      return f"requirement {number} marked; {left} still open"
    if name == "mcp_search":
      return await self.mcp.search(args.get("query", ""))
    if name == "mcp_call":
      return await self.mcp.call(args["name"], args.get("arguments") or {})
    return f"error: there is no tool named {name}"

  async def run_tool(self, function):
    """Runs one tool call; every failure goes back to the model as text."""
    try:
      args = json.loads(function["arguments"] or "{}")
      if not isinstance(args, dict):
        raise TypeError("not a JSON object")
      function["arguments"] = json.dumps(args)
    except (TypeError, ValueError) as exc:
      function["arguments"] = "{}"
      return f"error: the arguments are not a JSON object ({exc})"
    try:
      return clip(str(await self.dispatch(function["name"], args)))
    except (taskbridge.TaskError, LedgerError, MCPError, KeyError) as exc:
      return f"error: {type(exc).__name__}: {exc}"
    except taskbridge.Cancelled:
      raise
    except Exception as exc:  # A corrupt project file must not end the task.
      return f"error: {type(exc).__name__}: {exc}"

  # --- final gate ----------------------------------------------------------

  async def gate(self, audit=True):
    """Problems to fix before finishing, or an empty list."""
    problems, texts = [], []
    if not self.deliverables:
      problems.append("Call set_deliverables with the output paths, and check "
                      "that each file exists.")
    opaque = False
    for path in self.deliverables:
      quoted = shlex.quote(path)
      found = await self.session.exec(
          f"if [ -d {quoted} ]; then [ -n \"$(ls -A {quoted})\" ]; "
          f"else [ -s {quoted} ]; fi", 30)
      if found["exit_code"] != 0:
        problems.append(f"Deliverable missing or empty: {path}")
        opaque = True  # not written yet, so assume it needs evidence
        continue
      try:
        text = await self.document_text(path)
        opaque = opaque or not text.strip()  # an image or binary: nothing to read
        texts.append((path, text))
      except taskbridge.Cancelled:
        raise
      except Exception as exc:
        # Directories and files over the read limit cannot be audited.
        opaque = True
        if not path.endswith("/"):
          await self.session.log(f"could not audit {path}: {exc}")
    # A file with no measured values (codes and labels aside) has nothing to trace. Asking for evidence
    # anyway made a model invent a source file to quote.
    numeric = (not self.deliverables or opaque
               or any(Ledger().untraced(text) for _, text in texts))
    if self.use_checklist:
      if not self.requirements:
        if numeric:
          problems.append("Call set_requirements with everything the task "
                          "demands, verify each item, and complete it.")
      else:
        unmet = [f"{i}. {t}" for i, (t, e) in enumerate(self.requirements, 1)
                 if e is None]
        if unmet:
          problems.append("Requirements not verified yet:\n" + "\n".join(unmet))
    if self.use_ledger and numeric and not self.ledger.has_inputs():
      problems.append(
          "No project value is in the ledger. Record the inputs your results "
          "rest on with record_input, then regenerate the deliverables from "
          f"{LEDGER_FILE} and correct anything that differs. Never create a file "
          "just to have something to quote.")
    # The number check runs once: repeating it costs more than it finds.
    if self.use_ledger and audit and self.ledger.has_inputs():
      for path, text in texts:
        if path.lower().endswith((".py", ".ifc", ".json")):
          continue  # code and models are full of coordinates, not claims
        untraced = self.ledger.untraced(text)
        if untraced:
          problems.append(
              f"Numbers in {path} with no source in the ledger. Record or "
              "calculate each real engineering value, and correct any that "
              "differ. Never record labels, dates or formatting numbers in "
              "the ledger; leave them as they are:\n- "
              + "\n- ".join(untraced))
    if self.use_review and texts and not problems:
      review = await self.review(texts)
      if review:
        problems.append("An independent reviewer found:\n" + review)
    return problems

  async def review(self, texts):
    body = "\n\n".join(f"=== {p} ===\n{clip(t)}" for p, t in texts)
    messages = [
        {"role": "system", "content":
         "You check engineering deliverables. You did not write this one. List "
         "concrete defects: missing required items, wrong code clauses, unit "
         "or arithmetic errors, conclusions the numbers do not support. Reply "
         "with exactly OK if you find none."},
        {"role": "user", "content":
         f"TASK:\n{self.session.instruction}\n\nVALUES AND SOURCES:\n"
         f"{clip(self.ledger.describe())}\n\nDELIVERABLES:\n{body}"},
    ]
    reply = await self.complete(messages, tool_choice=None)
    text = (reply.choices[0].message.content or "").strip()
    return "" if text.upper().rstrip(".") == "OK" else text

  # --- model calls ---------------------------------------------------------

  def marked(self, messages):
    """For Claude, marks the system prompt and newest message for caching."""
    if "claude" not in self.model.lower():
      return messages
    out = list(messages)
    for i in {0, len(out) - 1}:
      m, content = out[i], out[i].get("content")
      mark = {"type": "ephemeral"}
      if isinstance(content, str) and content:
        out[i] = {**m, "content": [
            {"type": "text", "text": content, "cache_control": mark}]}
      else:
        out[i] = {**m, "cache_control": mark}
    return out

  async def complete(self, messages, tool_choice="auto"):
    """One model call with long-backoff retries and usage reporting."""
    waits = iter(RETRY_WAITS + (RETRY_WAITS[-1],) * LONG_OUTAGE_RETRIES)
    while True:
      kwargs = {}
      if tool_choice:
        kwargs = {"tools": self.tools(), "tool_choice": tool_choice}
      try:
        reply = await self.client.chat.completions.create(
            model=self.model, messages=self.marked(messages),
            reasoning_effort=self.effort,
            max_completion_tokens=self.max_tokens, **kwargs)
        break
      except openai.APIError as exc:
        if not await self.recover(messages, exc, waits):
          raise
    if reply.usage:
      details = getattr(reply.usage, "prompt_tokens_details", None)
      await self.session.usage(
          self.model, reply.usage.prompt_tokens, reply.usage.completion_tokens,
          getattr(details, "cached_tokens", 0) or 0)
    return reply

  async def recover(self, messages, exc, waits):
    status = getattr(exc, "status_code", None)
    if status == 400:
      if CONTEXT_FULL.search(str(exc)):
        return await self.shorten(messages)
      if self.vision and drop_images(messages, keep=0):
        self.vision = False
        await self.session.log("the model refused images; continuing without")
        return True
    wait = next(waits, None)
    if wait is None or not (
        status is None or status in (408, 409, 429) or status >= 500):
      return False
    # Retrying before the server says it will accept a request only uses up quota.
    asked = RETRY_AFTER.search(str(exc))
    if status == 429 and asked:
      wait = max(wait, min(float(asked.group(1)) + 1, RETRY_WAITS[-1]))
    left = self.session.time_left()
    if left is not None and left > WRAP_UP_SEC:
      wait = min(wait, left - WRAP_UP_SEC)
    await self.session.log(
        f"model call failed ({str(exc)[:200]}); again in {wait:.0f} s")
    await asyncio.sleep(wait)
    return True

  async def shorten(self, messages):
    long = [n for n, m in enumerate(messages)
            if m["role"] == "tool" and len(m["content"]) > 2 * CUT_KEEP]
    if not long:
      return False
    cut = long[:max(1, len(long) // 2)]
    for n in cut:
      messages[n]["content"] = (messages[n]["content"][:CUT_KEEP]
                                + "\n[... cut to save context]")
    await self.session.log(f"context full: cut {len(cut)} old tool results")
    return True

  # --- loop ----------------------------------------------------------------

  async def solve(self):
    session = self.session
    system = SYSTEM.format(workdir=session.workdir)
    if self.use_ledger:
      system += LEDGER_RULES
    if self.use_checklist:
      system += CHECKLIST_RULES
    messages = [{"role": "system", "content": system},
                {"role": "user", "content": session.instruction}]
    nudges, head, gate_rounds, wrapping = 0, "", 0, False
    while True:
      left = session.time_left()
      if left is not None and left < WRAP_UP_SEC and not wrapping:
        wrapping = True
        messages.append({"role": "user", "content":
                         "Time is almost up. Stop and reply with your summary."})
      # The summary call keeps 10 s back, so the task still ends in an outage.
      reserve = 10 if wrapping else WRAP_UP_SEC
      try:
        reply = await asyncio.wait_for(
            self.complete(messages, "none" if wrapping else "auto"),
            None if left is None else left - reserve)
      except asyncio.TimeoutError:
        if wrapping:
          return session.final_message
        continue
      choice = reply.choices[0]
      message, cut = choice.message, choice.finish_reason == "length"
      text = head + (message.content or "")
      if text:
        session.final_message = text
      # Echoed back whole: Gemini needs the thought signature on tool calls.
      turn = message.model_dump(exclude_none=True)
      if wrapping:
        return session.final_message
      if not message.tool_calls:
        if cut or not message.content:
          if nudges == MAX_NUDGES:
            return session.final_message
          nudges, head = nudges + 1, text
          if message.content:
            messages.append(turn)
          messages.append({"role": "user", "content":
                           "Continue the task, and finish with your summary."})
          continue
        if self.use_gate and gate_rounds < MAX_GATE_ROUNDS:
          problems = await self.gate(audit=gate_rounds == 0)
          if problems:
            gate_rounds += 1
            head = ""
            await session.log(f"gate round {gate_rounds}: {len(problems)} issues")
            messages.append(turn)
            messages.append({"role": "user", "content":
                             "Before finishing, fix these:\n\n"
                             + "\n\n".join(problems)})
            continue
        return session.final_message
      nudges, head = 0, ""
      messages.append(turn)
      for call in turn["tool_calls"]:
        await session.log(f"{call['function']['name']} "
                          f"{call['function']['arguments'][:200]}")
        content = await self.run_tool(call["function"])
        messages.append(
            {"role": "tool", "tool_call_id": call["id"], "content": content})
      messages[-1]["content"] += self.reminder()
      if left is not None:
        messages[-1]["content"] += f"\n[{int(session.time_left() // 60)} minutes left]"
      if self.images:
        messages.append({"role": "user", "content": self.images})
        self.images = []
        drop_images(messages, keep=KEEP_IMAGES)


def drop_images(messages, keep):
  """Replaces all but the newest `keep` images with a note; True if any were."""
  found = [(m, i) for m in messages if isinstance(m.get("content"), list)
           for i, part in enumerate(m["content"])
           if part.get("type") == "image_url"]
  old = found[:len(found) - keep] if len(found) > keep else []
  for message, i in old:
    message["content"][i] = {"type": "text", "text": "[image removed]"}
  return bool(old)


async def solve(session):
  # Agent.recover does all the retrying; SDK retries on top of it multiplied requests.
  client = openai.AsyncOpenAI(max_retries=0, timeout=1800)
  return await Agent(session, client, os.environ["MODEL_NAME"]).solve()
