"""A small MCP client over the evaluator's `http` request.

Task catalogs can hold hundreds of tools, so the model searches them by name
and calls them through two tools instead of receiving every schema.
"""

import json


class MCPError(Exception):
  pass


def _parse(response):
  body = response["body"].decode("utf-8", "replace")
  if response["status"] >= 300:
    raise MCPError(f"HTTP {response['status']}: {body[:500]}")
  if not body.strip():
    return {}
  if body.lstrip().startswith("{"):
    return json.loads(body)
  # Server-sent events: take the last data line that answers a request.
  for line in reversed(body.splitlines()):
    if line.startswith("data:"):
      message = json.loads(line[5:])
      if "result" in message or "error" in message:
        return message
  raise MCPError(f"no response in: {body[:300]}")


class MCPClient:

  def __init__(self, session):
    self.session = session
    self.servers = {s["name"]: s["url"] for s in session.mcp_servers}
    self.headers = {}
    self.tools = None
    self._id = 0

  async def _send(self, server, method, params=None, notify=False):
    message = {"jsonrpc": "2.0", "method": method}
    if params is not None:
      message["params"] = params
    if not notify:
      self._id += 1
      message["id"] = self._id
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        **self.headers.get(server, {}),
    }
    response = await self.session.http(
        self.servers[server], headers=headers, body=json.dumps(message).encode())
    if notify:
      return response, {}
    reply = _parse(response)
    if "error" in reply:
      raise MCPError(json.dumps(reply["error"])[:1000])
    return response, reply.get("result", {})

  async def _connect(self, server):
    response, result = await self._send(server, "initialize", {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "ple-traceable-harness", "version": "0.1"},
    })
    headers = {"MCP-Protocol-Version": result.get("protocolVersion", "2025-06-18")}
    for key, value in response["headers"].items():
      if key.lower() == "mcp-session-id":
        headers["Mcp-Session-Id"] = value
    self.headers[server] = headers
    await self._send(server, "notifications/initialized", notify=True)

  async def _load(self):
    if self.tools is not None:
      return
    tools = {}
    for server in self.servers:
      await self._connect(server)
      cursor = None
      while True:
        _, result = await self._send(
            server, "tools/list", {"cursor": cursor} if cursor else {})
        for tool in result.get("tools", []):
          tools[f"{server}.{tool['name']}"] = (server, tool)
        cursor = result.get("nextCursor")
        if not cursor:
          break
    self.tools = tools

  async def search(self, query="", limit=30):
    """Lists tools whose name or description has every word of `query`."""
    await self._load()
    words = query.lower().split()
    hits = [
        (name, tool) for name, (_, tool) in self.tools.items()
        if all(w in f"{name} {tool.get('description', '')}".lower() for w in words)
    ]
    lines = [f"{len(hits)} of {len(self.tools)} tools match"]
    for name, tool in hits[:limit]:
      description = " ".join(tool.get("description", "").split())[:160]
      schema = json.dumps(tool.get("inputSchema", {}).get("properties", {}))
      lines.append(f"- {name}: {description}\n  args: {schema[:600]}")
    return "\n".join(lines)

  async def call(self, name, arguments):
    await self._load()
    if name not in self.tools:
      raise MCPError(f"no tool named {name}; use mcp_search")
    server, tool = self.tools[name]
    _, result = await self._send(
        server, "tools/call", {"name": tool["name"], "arguments": arguments})
    text = "\n".join(
        c.get("text", "") for c in result.get("content", [])
        if c.get("type") == "text")
    if not text:
      text = json.dumps(result)
    return f"error: {text}" if result.get("isError") else text
