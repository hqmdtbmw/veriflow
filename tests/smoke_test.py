"""Mock-evaluator smoke test for VeriFlow v3. No network, no real model.

A fake evaluator speaks protocol v1 over a real WebSocket to the real
taskbridge server: it sends the opening task message, then answers the
harness-initiated exec / read_file / write_file / http (MCP) requests
from an in-memory task filesystem, actually running verify.py gates
against that filesystem. A scripted fake model drives the loop:
bash + lookup + MCP tool -> write deliverables WITH a placeholder ->
try to finish (gates must FAIL and force repair) -> fix -> verify ->
finish (gates pass) -> done.

Run:  python3 tests/smoke_test.py     (needs openai + websockets, see
requirements.txt; the fake model means no API key is used)
"""
import asyncio, base64, json, os, sys, tempfile
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
os.environ.setdefault("MODEL_NAME", "gemini-3.8-flash")
os.environ.setdefault("MODEL_BASE_URL", "http://localhost:9/v1")
os.environ.setdefault("MODEL_API_KEY", "test")

import websockets
import taskbridge
from harness import (solve, make_client, required_outputs_from,
                     MAX_MODEL_REQUESTS, MAX_TURNS, MAX_REPAIRS)

# ------------------------------------------------------------ fake model
class Msg:
    def __init__(self, content=None, tool_calls=None):
        self.content, self.tool_calls = content, tool_calls
    def model_dump(self, exclude_none=True):
        d = {"role": "assistant", "content": self.content}
        if self.tool_calls:
            d["tool_calls"] = self.tool_calls
        return {k: v for k, v in d.items() if v is not None}

class Choice:
    def __init__(self, msg): self.message, self.finish_reason = msg, "tool_calls" if msg.tool_calls else "stop"
class Usage:
    prompt_tokens, completion_tokens, prompt_tokens_details = 100, 20, None
class Reply:
    def __init__(self, msg): self.choices, self.usage = [Choice(msg)], Usage()

def call(i, name, args):
    return {"id": f"c{i}", "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}

SCRIPT = [
    Msg(tool_calls=[call(1, "bash", {"command": "ls -la"}),
                    call(2, "lookup_task", {"query": "feeder breaker NEC schedule"}),
                    call(3, "apps__get_doc", {"id": "brief"})]),
    Msg(tool_calls=[call(4, "write_file", {"path": "report.md",
                        "content": "# Report\nTODO fill in. Drawing panel-A.dxf.\n"}),
                    call(5, "write_file", {"path": "schedule.json", "content": json.dumps(
                        {"branches": [{"id": "B1", "load_kw": 10, "current_a": 30,
                                       "breaker_a": 40}]})})]),
    Msg(content="Done. Wrote report.md and schedule.json."),          # gates must fail
    Msg(tool_calls=[call(6, "write_file", {"path": "report.md",
                        "content": "# Feeder report\nPanel schedule for panel-A.dxf: "
                                   "branch B1, 10 kW, 30 A on a 40 A breaker.\n"})]),
    Msg(tool_calls=[call(7, "verify_deliverables", {})]),
    Msg(content="Final: report.md and schedule.json delivered; gates pass."),
]

class FakeCompletions:
    def __init__(self): self.i = 0; self.seen_tools = []; self.seen_kw = []
    async def create(self, **kw):
        self.seen_kw.append(kw)
        self.seen_tools.append([t["function"]["name"] for t in kw["tools"]])
        assert kw["model"] == "gemini-3.8-flash", kw["model"]
        msg = SCRIPT[self.i]; self.i += 1
        return Reply(msg)
class FakeClient:
    def __init__(self):
        self.chat = type("C", (), {"completions": FakeCompletions()})()

# -------------------------------------------------------- fake evaluator
FS = {
    "brief.md": "# Brief\nFeeder schedule: branch breaker sizing per NEC. "
                "Deliver report.md and schedule.json. Drawing: panel-A.dxf\n\n"
                "Load schedule paragraph with feeder breaker NEC details for lookup.\n",
    "panel-A.dxf": "0\nSECTION\n",
}
SEEN = []          # every harness-initiated request type, in order
MCP_CALLS = []

def run_gates():
    """Materialise FS and really execute the uploaded gate runner."""
    with tempfile.TemporaryDirectory() as tmp:
        for path, content in FS.items():
            full = os.path.join(tmp, path)
            os.makedirs(os.path.dirname(full) or tmp, exist_ok=True)
            open(full, "w").write(content)
        runner = FS["/tmp/veriflow/run_gates.py"].replace("/tmp/veriflow", tmp + "/veriflow")
        os.makedirs(tmp + "/veriflow", exist_ok=True)
        open(tmp + "/veriflow/verify.py", "w").write(FS["/tmp/veriflow/verify.py"])
        open(tmp + "/run.py", "w").write(runner)
        import subprocess
        p = subprocess.run([sys.executable, tmp + "/run.py"], cwd=tmp,
                           capture_output=True, text=True, timeout=30)
        return p.stdout.strip(), p.returncode

async def evaluator(ws):
    await ws.send(json.dumps({
        "type": "task", "protocol": 1, "session": "smoke",
        "instruction": "Write report.md and schedule.json for the feeder. "
                       "Reference drawing panel-A.dxf.",
        "workdir": "/app",
        "limits": {"agent_timeout_sec": 600, "exec_timeout_sec": 600,
                   "max_output_bytes": 100000, "max_write_bytes": 10000000},
        "mcp_servers": [{"name": "apps", "url": "http://127.0.0.1:8000/mcp/",
                         "transport": "streamable-http"}]}))
    async for frame in ws:
        m = json.loads(frame)
        SEEN.append(m["type"])
        if m["type"] in ("log", "usage"):
            continue
        if m["type"] in ("done", "error"):
            return m
        rid, kind = m["id"], m["type"]
        if kind == "exec":
            cmd = m["command"]
            if cmd.startswith("find"):
                out = "".join(f"{len(v)}\t./{k}\n" for k, v in FS.items()
                              if not k.startswith("/tmp"))
                res = {"ok": True, "exit_code": 0, "output": out, "truncated": False, "timed_out": False}
            elif "run_gates" in cmd:
                out, code = run_gates()
                res = {"ok": True, "exit_code": code, "output": out, "truncated": False, "timed_out": False}
            else:
                res = {"ok": True, "exit_code": 0, "output": "\n".join(FS), "truncated": False, "timed_out": False}
        elif kind == "read_file":
            path = m["path"].lstrip("./")
            if path in FS:
                b = FS[path].encode()
                res = {"ok": True, "content_b64": base64.b64encode(b).decode(),
                       "size": len(b), "truncated": False}
            else:
                res = {"ok": False, "error": "no such file"}
        elif kind == "write_file":
            data = base64.b64decode(m["content_b64"]).decode()
            FS[m["path"]] = FS.get(m["path"], "") + data if m.get("append") else data
            res = {"ok": True, "size": len(FS[m["path"]])}
        elif kind == "http":
            body = json.loads(base64.b64decode(m["body_b64"]) or b"{}")
            method = body.get("method", "")
            MCP_CALLS.append(method)
            if method == "initialize":
                result = {"protocolVersion": "2025-06-18", "capabilities": {}}
            elif method == "tools/list":
                result = {"tools": [{"name": "get_doc", "description": "Fetch a task document",
                                     "inputSchema": {"type": "object",
                                                     "properties": {"id": {"type": "string"}},
                                                     "required": ["id"]}}]}
            elif method == "tools/call":
                result = {"content": [{"type": "text", "text": "MCP doc: feeder brief"}]}
            else:
                result = {}
            payload = json.dumps({"jsonrpc": "2.0", "id": body.get("id"),
                                  "result": result}).encode() if "id" in body else b""
            res = {"ok": True, "status": 200,
                   "headers": {"content-type": "application/json",
                               "mcp-session-id": "smoke-session"},
                   "body_b64": base64.b64encode(payload).decode(), "truncated": False}
        else:
            res = {"ok": False, "error": f"unknown {kind}"}
        await ws.send(json.dumps({"type": "result", "id": rid, **res}))

async def main():
    # client construction from proxy env vars (no network call)
    c = make_client()
    assert str(c.base_url).startswith("http://localhost:9"), c.base_url
    assert required_outputs_from("Write report.md and schedule.json") == \
        ["report.md", "schedule.json"]

    fake = FakeClient()
    async def handler(session):
        return await solve(session, client=fake)
    server = asyncio.create_task(taskbridge.serve_forever(handler, port=18765))
    await asyncio.sleep(0.5)
    try:
        async with websockets.connect("ws://127.0.0.1:18765") as ws:
            final = await asyncio.wait_for(evaluator(ws), timeout=60)
    finally:
        server.cancel()
    print("request sequence:", SEEN)
    print("mcp methods:", MCP_CALLS)
    print("tools offered turn1:", fake.chat.completions.seen_tools[0])
    print("final frame:", final)
    assert final["type"] == "done", final
    assert "gates pass" in final["final_message"]
    for kind in ("exec", "read_file", "write_file", "http", "usage", "done"):
        assert kind in SEEN, f"missing {kind} in {SEEN}"
    assert MCP_CALLS[:3] == ["initialize", "notifications/initialized", "tools/list"], MCP_CALLS
    assert "tools/call" in MCP_CALLS
    assert "apps__get_doc" in fake.chat.completions.seen_tools[0]
    assert "TODO" not in FS["report.md"] and "panel-A" in FS["report.md"]
    json.loads(FS["schedule.json"])
    assert fake.chat.completions.i == len(SCRIPT), "repair loop did not run as scripted"
    # request-budget guards: hard cap leaves judge headroom in 15/task,
    # parallel tool batching is requested on every call
    assert MAX_MODEL_REQUESTS <= 12 and MAX_TURNS <= 12 and MAX_REPAIRS <= 1, \
        (MAX_MODEL_REQUESTS, MAX_TURNS, MAX_REPAIRS)
    assert fake.chat.completions.i <= MAX_MODEL_REQUESTS
    assert all(kw.get("parallel_tool_calls") is True
               for kw in fake.chat.completions.seen_kw)
    print("SMOKE TEST PASSED: protocol initiation, digest/read, BM25 lookup, "
          "MCP initialize/list/call, write deliverables, gate-fail repair, "
          "gate-pass done.")

if __name__ == "__main__":
    asyncio.run(main())
