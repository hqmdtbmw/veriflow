"""VeriFlow v3 — a real PLE harness.

Architecture (see README.md):
  taskbridge.Session  evaluator protocol: harness INITIATES exec /
                      read_file / write_file / http after the opening
                      task message, then sends done/error (protocol v1).
  model client        OpenAI-compatible Chat Completions via the proxy
                      env vars the evaluator injects (MODEL_BASE_URL /
                      MODEL_API_KEY / MODEL_NAME, mirrored to OPENAI_*).
                      Declared model: google-cloud/gemini-3.8-flash.
  digest + BM25       VeriFlow: the task folder is inventoried through
                      exec/read_file, text is extracted in this process,
                      and instruction-relevant paragraphs are retrieved
                      with lookup.py before the first model call.
  MCP                 task MCP servers are discovered with
                      taskbridge.MCPClient (initialize -> tools/list ->
                      tools/call over Session.http). Small catalogs are
                      exposed as function tools; large ones via
                      mcp_find / mcp_call.
  verification gates  verify.py's six mechanical gates run INSIDE the
                      task container (uploaded to /tmp) before done is
                      allowed; a failure is fed back to the model for
                      repair (bounded), it is never silently ignored.

Loop, retry, context-trim and wrap-up behaviour follow the maintained
sample_submissions/minimal harness in google-research/ple (Apache-2.0);
taskbridge.py is copied verbatim from that repo. No EchoClient, no
stub: if no model endpoint is configured the harness raises a clear
error instead of pretending to work.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import time

import taskbridge
from digest import TaskDigest, TaskFile, _discipline_hint, _kind_for
from lookup import build_index
from verify import VerifyReport, GateResult

WRAP_UP_SEC = 240
RESULT_CHARS = 20_000
# --- model-request budget (quota control) ---------------------------------
# Every HTTP attempt counts against provider quota: first tries, harness
# retries, context-full retries and timed-out calls alike. The hard cap
# below therefore counts attempts, not successful turns, and the OpenAI
# SDK's own retries are disabled in make_client() so no invisible retry
# can spend quota outside this budget. Default 12 harness requests/task
# leaves headroom inside a 15-request/task ceiling for the eval judge
# (typically 1 call; up to 3 regrade passes at 1 call/pass = 15 total).
# NOTE: a LiteLLM proxy in front of the model must also run with
# num_retries: 0, or each counted request can fan out upstream.
RETRY_WAITS = (30, 90)
MAX_NUDGES = 1
MAX_REPAIRS = int(os.environ.get("VERIFLOW_MAX_REPAIRS", "1"))
MAX_MODEL_REQUESTS = int(os.environ.get("VERIFLOW_MAX_MODEL_REQUESTS", "12"))
MAX_TURNS = int(os.environ.get("VERIFLOW_MAX_TURNS", str(MAX_MODEL_REQUESTS)))
CONTEXT_FULL = re.compile(
    r"context.?(length|window)|prompt is too long|maximum prompt length"
    r"|exceed[^.]{0,40}(token|context)", re.I)
CUT_KEEP = 1000
DIRECT_MCP_CHARS = 40_000
MAX_TOOLS = 128


def model_name() -> str:
    return os.environ.get("MODEL_NAME") or "gemini-3.8-flash"


def make_client():
    """Real model client from evaluator proxy env vars. Never a key in code."""
    import openai  # installed by submission.yaml install step

    base = os.environ.get("MODEL_BASE_URL") or os.environ.get("OPENAI_BASE_URL")
    key = os.environ.get("MODEL_API_KEY") or os.environ.get("OPENAI_API_KEY")
    if not base or not key:
        raise RuntimeError(
            "No model endpoint configured: MODEL_BASE_URL/MODEL_API_KEY "
            "(or OPENAI_BASE_URL/OPENAI_API_KEY) are not set. In evaluation "
            "the evaluator injects them; locally start kit/model_proxy and "
            "export MODEL_PROXY_URL/MODEL_PROXY_KEY for kit check / eval.")
    # max_retries=0: the harness owns retries so every attempt is counted
    # against MAX_MODEL_REQUESTS; SDK retries would spend quota invisibly.
    return openai.AsyncOpenAI(base_url=base, api_key=key,
                              max_retries=0, timeout=1800)


def effort() -> str:
    m = model_name().lower()
    return os.environ.get("REASONING_EFFORT") or (
        "max" if any(x in m for x in ("claude", "glm", "gpt-6", "deepseek-v4"))
        else "high")  # Gemini refuses "max"


SYSTEM = """You are VeriFlow, an expert engineer completing a task in a Linux container with no internet access. Your tools act inside the task container; bash starts in {workdir}.

Method — follow it in order:
1. DIGEST: read the task and the inventoried files below before acting. Use lookup_task to retrieve exact source paragraphs instead of guessing values, codes, or dimensions.
2. PLAN: state a short plan with the deliverable files, formats, governing codes/standards, and the calculations you will run — in the same reply as your first tool calls, never as a separate turn.
3. BUILD: compute with code, not by hand. Write each deliverable exactly where and in the format the task asks. Use MCP tools when the task provides them (documents, spreadsheets, email, CAD) — they are the task's own applications.
4. VERIFY: call verify_deliverables once after writing, and fix every gate failure in one batched repair turn. Check units, totals, references to input drawings, and that no placeholder text remains. Do not re-open deliverables one by one; one combined bash check (ls + head/tail of each) is enough.
5. DONE: only then reply without calling a tool: a short summary of each deliverable, where it is, and the key results.

REQUEST BUDGET — hard limit, plan around it: you have at most {budget} model requests for this task, retries included, and the last one is reserved for your final summary. Every reply you send costs one request no matter how many tool calls it carries, so BATCH aggressively:
- Emit every independent tool call in ONE reply: parallel lookup_task/read_file/MCP reads together; all write_file deliverables together; never one file or one lookup per turn.
- Prefer ONE bash call running a single script that computes, writes outputs and prints checks, over many small commands; chain shell steps with && and print everything you need in that one output.
- Only split turns when a later step truly depends on an earlier result. A good task shape is: explore (1) → build/write (1-2) → verify (1) → repair if needed (1) → final summary (1).

Never invent a source value. If a needed input is missing, say so in the deliverable and state the assumption you used."""


def _tool(name, description, properties, required):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties,
                       "required": required}}}


def base_tools():
    s = {"type": "string"}
    return [
        _tool("bash", "Run a bash command in the task container (120 s default) and return exit code and output.",
              {"command": s, "timeout_sec": {"type": "integer"}}, ["command"]),
        _tool("read_file", "Read a text file from the task container.", {"path": s}, ["path"]),
        _tool("write_file", "Create or overwrite a file in the task container; parent folders are created.",
              {"path": s, "content": s, "append": {"type": "boolean"}}, ["path", "content"]),
        _tool("lookup_task", "BM25 search over the task files' extracted text. Use for exact values, clauses, and dimensions.",
              {"query": s, "k": {"type": "integer"}}, ["query"]),
        _tool("verify_deliverables",
              "Run VeriFlow's mechanical gates in the task container: required-file completeness, JSON validity, unit consistency, CAD-input references, placeholder/hardcoded-output scan, and feeder numeric consistency when a schedule JSON is named. Call before finishing.",
              {"required_outputs": {"type": "array", "items": s},
               "schedule_json": s, "feeder_rating_a": {"type": "number"},
               "voltage_v": {"type": "number"}}, []),
    ]


MCP_TOOLS = [
    _tool("mcp_find", "Search the task's MCP tool catalog by keywords; returns matching tool names and parameter schemas.",
          {"query": {"type": "string"}}, ["query"]),
    _tool("mcp_call", "Call a task MCP tool by the name returned by mcp_find, with a JSON arguments object.",
          {"name": {"type": "string"}, "arguments": {"type": "object"}}, ["name", "arguments"]),
]


def clip(text: str) -> str:
    if len(text) <= RESULT_CHARS:
        return text
    half = RESULT_CHARS // 2
    return f"{text[:half]}\n[... {len(text)-RESULT_CHARS} characters cut ...]\n{text[-half:]}"


# ---------------------------------------------------------------- digest
async def remote_digest(session, max_files=60, max_total=1_200_000):
    """Inventory the task folder via exec + read_file; extract text here."""
    dig = TaskDigest(root=session.workdir)
    try:
        r = await session.exec(
            "find . -type f -not -path './.git/*' -printf '%s\\t%p\\n' "
            "2>/dev/null | sort -k2 | head -500", timeout_sec=60)
        lines = [l for l in r.get("output", "").splitlines() if "\t" in l]
    except Exception as exc:  # digest is best-effort, never fatal
        await session.log(f"veriflow digest: listing failed: {exc}")
        lines = []
    total = 0
    for line in lines:
        size_s, _, path = line.partition("\t")
        path = path[2:] if path.startswith("./") else path
        try:
            size = int(size_s)
        except ValueError:
            size = 0
        kind = _kind_for(path)
        text, extractable = "", False
        if kind == "text" and size <= 300_000 and total < max_total \
                and len(dig.files) < max_files:
            try:
                raw = await session.read_file(path)
                text = raw.decode("utf-8", "replace")[:200_000]
                extractable = bool(text.strip())
                total += len(text)
            except Exception:
                pass
        dig.files.append(TaskFile(path=path, kind=kind, size=size,
                                  text=text, extractable=extractable))
    for f in dig.files:
        dig.counts[f.kind] = dig.counts.get(f.kind, 0) + 1
    dig.counts["total"] = len(dig.files)
    dig.discipline_hint = _discipline_hint(dig.files)
    ext = sum(1 for f in dig.files if f.extractable)
    dig.summary = (f"{len(dig.files)} files; {ext} text-extractable in digest; "
                   f"discipline hint: {dig.discipline_hint}.")
    return dig


def digest_prompt(dig, instruction, index, max_chars=9000):
    lines = [f"Task folder inventory ({dig.summary})"]
    for f in dig.files[:200]:
        lines.append(f"- [{f.kind}] {f.path} ({f.size} bytes)"
                     + (" [text in lookup]" if f.extractable else ""))
    hits = index.search(instruction, k=6) if index else []
    if hits:
        lines.append("\nMost relevant source paragraphs (BM25 vs instruction):")
        for h in hits:
            lines.append(f"[{h.path} ¶{h.para_idx} score {h.score}] {h.text}")
    return "\n".join(lines)[:max_chars]


# ---------------------------------------------------------------- verify
_PATH_RE = re.compile(
    r"(?<![\w/.-])((?:[\w.-]+/)*[\w.-]+\.(?:md|txt|csv|json|ya?ml|pdf|docx|xlsx|pptx|html|py))\b",
    re.I)


def required_outputs_from(instruction: str) -> list[str]:
    """Deliverable paths explicitly named in the instruction (best-effort)."""
    seen, out = set(), []
    for m in _PATH_RE.finditer(instruction or ""):
        p = m.group(1).strip("`'\".,:;)")
        # skip obvious inputs / URLs / code refs that are not deliverables
        if p.lower() in seen or "://" in p:
            continue
        seen.add(p.lower())
        out.append(p)
    return out[:30]


async def remote_verify(session, instruction, required=None,
                        schedule_json=None, feeder_rating_a=None,
                        voltage_v=None) -> VerifyReport:
    """Run verify.py gates inside the task container; parse JSON verdict.

    verify.py is uploaded to /tmp (not a deliverable path) and executed
    with a spec built from the instruction + explicit arguments. If the
    container has no python3 or the run fails, that is reported as a
    failed gate — never as a pass.
    """
    required = list(required or []) or required_outputs_from(instruction)
    spec = {
        "required_outputs": required,
        "json_files": [p for p in required if p.lower().endswith(".json")],
        "text_files": [p for p in required
                       if p.lower().rsplit(".", 1)[-1] in
                       ("md", "txt", "csv", "json", "yaml", "yml", "html", "py")],
        "cad_kinds": [".dxf", ".ifc"],
    }
    if schedule_json:
        spec["schedule_json"] = schedule_json
        spec["feeder_rating_a"] = float(feeder_rating_a or 200.0)
        spec["voltage_v"] = float(voltage_v or 208.0)
    here = os.path.dirname(os.path.abspath(__file__))
    try:
        with open(os.path.join(here, "verify.py"), encoding="utf-8") as fh:
            verify_src = fh.read()
    except OSError:
        import verify as _v, inspect
        verify_src = inspect.getsource(_v)
    runner = (
        "import json,sys\nsys.path.insert(0,'/tmp/veriflow')\n"
        "from verify import verify_all\n"
        f"spec=json.loads({json.dumps(json.dumps(spec))})\n"
        "r=verify_all('.', '.', spec)\n"
        "print(json.dumps({'passed': r.passed, 'results': "
        "[{'name':x.name,'passed':x.passed,'detail':x.detail} for x in r.results]}))\n")
    try:
        await session.exec("mkdir -p /tmp/veriflow", timeout_sec=30)
        await session.write_file("/tmp/veriflow/verify.py", verify_src)
        await session.write_file("/tmp/veriflow/run_gates.py", runner)
        r = await session.exec("python3 /tmp/veriflow/run_gates.py",
                               timeout_sec=120)
        out = (r.get("output") or "").strip().splitlines()
        data = json.loads(out[-1]) if out else {}
        results = [GateResult(x["name"], bool(x["passed"]), str(x["detail"]))
                   for x in data.get("results", [])]
        if not results:
            raise ValueError(f"no gate results; exit={r.get('exit_code')} out={out}")
        return VerifyReport(results)
    except Exception as exc:
        return VerifyReport([GateResult(
            "verify_runner", False,
            f"could not run gates in task container: {type(exc).__name__}: {exc}",
            "missing_artifact")])


# ---------------------------------------------------------------- MCP
class MCPServer(taskbridge.MCPClient):
    def __init__(self, session, spec):
        super().__init__(session, spec["url"], client="veriflow")
        self.name = str(spec.get("name") or "mcp")
        self.tools = []

    async def start(self):
        await self.initialize()
        self.tools = await self.list_tools()

    async def call(self, name, arguments) -> str:
        result = await self.call_tool(name, arguments)
        parts = []
        for item in result.get("content") or []:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
            elif isinstance(item, dict):
                parts.append(json.dumps(item)[:4000])
        if not parts and result.get("structuredContent") is not None:
            parts.append(json.dumps(result["structuredContent"]))
        text = "\n".join(parts) or "(no content)"
        return f"error: {text}" if result.get("isError") else text


# ---------------------------------------------------------------- agent
class VeriFlowAgent:
    def __init__(self, session, client=None):
        self.session = session
        self.client = client  # injectable for smoke tests; else make_client()
        self.tools = base_tools()
        self.mcp = {}          # exposed name -> (server, tool dict)
        self.digest = None
        self.index = None
        self.ledger = []       # evidence: tool, ok, detail, t
        self.repairs = 0
        self.model_requests = 0  # every HTTP attempt, retries included
        self.started = time.monotonic()

    def _client(self):
        if self.client is None:
            self.client = make_client()
        return self.client

    async def connect_mcp(self) -> str:
        for spec in self.session.mcp_servers:
            server = MCPServer(self.session, spec)
            try:
                await server.start()
            except Exception as exc:
                await self.session.log(f"MCP {server.name} unavailable: {exc}")
                continue
            for t in server.tools:
                name = re.sub(r"[^A-Za-z0-9_-]", "_", f"{server.name}__{t['name']}")
                base, i = name, 2
                while name in self.mcp:
                    name = f"{base}_{i}"; i += 1
                self.mcp[name] = (server, t)
            await self.session.log(f"MCP {server.name}: {len(server.tools)} tools")
        if not self.mcp:
            return ""
        functions = [_tool(name, (t.get("description") or t["name"])[:1024],
                           (t.get("inputSchema") or {}).get("properties", {}),
                           (t.get("inputSchema") or {}).get("required", []))
                     for name, (_, t) in self.mcp.items()]
        # preserve full schemas for direct exposure
        for fn, (_, t) in zip(functions, self.mcp.values()):
            schema = {k: v for k, v in (t.get("inputSchema") or {}).items()
                      if k != "$schema"}
            if schema:
                fn["function"]["parameters"] = schema
        if len(json.dumps(functions)) <= DIRECT_MCP_CHARS \
                and len(self.tools) + len(functions) <= MAX_TOOLS:
            self.tools += functions
            return "\nTask MCP tools are exposed directly as function tools."
        self.tools += MCP_TOOLS
        names = ", ".join(sorted(self.mcp)[:200])
        return (f"\nTask MCP catalog is large ({len(self.mcp)} tools). "
                f"Use mcp_find then mcp_call. Tools include: {names}")

    async def run_tool(self, name, args) -> str:
        s = self.session
        try:
            if name == "bash":
                r = await s.exec(str(args["command"]),
                                 int(args.get("timeout_sec") or 120))
                out = clip(f"exit code {r['exit_code']}\n{r.get('output','')}")
            elif name == "read_file":
                out = clip((await s.read_file(str(args["path"])))
                           .decode("utf-8", "replace"))
            elif name == "write_file":
                n = await s.write_file(str(args["path"]), str(args["content"]),
                                       append=bool(args.get("append")))
                out = f"wrote {n} bytes to {args['path']}"
            elif name == "lookup_task":
                hits = self.index.search(str(args["query"]),
                                         k=int(args.get("k") or 5)) if self.index else []
                out = "\n\n".join(f"[{h.path} ¶{h.para_idx} {h.score}] {h.text}"
                                  for h in hits) or "no matching paragraphs in task text"
            elif name == "verify_deliverables":
                report = await remote_verify(
                    s, s.instruction,
                    required=args.get("required_outputs"),
                    schedule_json=args.get("schedule_json"),
                    feeder_rating_a=args.get("feeder_rating_a"),
                    voltage_v=args.get("voltage_v"))
                out = report.summary()
            elif name == "mcp_find":
                q = set(re.findall(r"[a-z0-9]+", str(args["query"]).lower()))
                scored = []
                for exposed, (_, t) in self.mcp.items():
                    hay = f"{exposed} {t.get('description','')}".lower()
                    scored.append((sum(w in hay for w in q), exposed, t))
                scored.sort(key=lambda x: -x[0])
                out = json.dumps([{"name": n, "description": t.get("description", ""),
                                   "inputSchema": t.get("inputSchema", {})}
                                  for _, n, t in scored[:8]], indent=1)[:12000]
            elif name == "mcp_call":
                server, t = self.mcp[str(args["name"])]
                out = clip(await server.call(t["name"], args.get("arguments") or {}))
            elif name in self.mcp:
                server, t = self.mcp[name]
                out = clip(await server.call(t["name"], args))
            else:
                out = f"error: there is no tool named {name}"
        except Exception as exc:
            out = f"error: {type(exc).__name__}: {exc}"
        self.ledger.append({"tool": name, "ok": not out.startswith("error:"),
                            "detail": out[:200],
                            "elapsed_sec": round(time.monotonic() - self.started, 1)})
        return out

    async def _model_call(self, messages, wrap_up):
        self.model_requests += 1  # count the attempt before it is sent
        return await self._client().chat.completions.create(
            model=model_name(), messages=messages, tools=self.tools,
            tool_choice="none" if wrap_up else "auto",
            parallel_tool_calls=True,  # batch independent tools per request
            reasoning_effort=effort(),
            max_completion_tokens=int(os.environ.get("MAX_OUTPUT_TOKENS", "32000")))

    async def run(self) -> str:
        s = self.session
        self.digest = await remote_digest(s)
        self.index = build_index(self.digest)
        mcp_note = await self.connect_mcp()
        await s.log(f"veriflow digest: {self.digest.summary} "
                    f"bm25 paragraphs={self.index.n_docs} mcp_tools={len(self.mcp)}")
        messages = [
            {"role": "system", "content": SYSTEM.format(
                workdir=s.workdir, budget=MAX_MODEL_REQUESTS) + mcp_note},
            {"role": "user", "content": s.instruction + "\n\n" +
             digest_prompt(self.digest, s.instruction, self.index)},
        ]
        nudges, head, waits, turns = 0, "", iter(RETRY_WAITS), 0
        while turns < MAX_TURNS and self.model_requests < MAX_MODEL_REQUESTS:
            turns += 1
            left = s.time_left()
            # Last budgeted request is reserved for the final summary.
            budget_last = self.model_requests >= MAX_MODEL_REQUESTS - 1
            wrap_up = budget_last or (left is not None and left < WRAP_UP_SEC)
            if wrap_up and messages[-1].get("role") != "tool" and \
                    "Stop and reply with your summary" not in \
                    str(messages[-1].get("content", "")):
                messages.append({"role": "user", "content":
                                 "Time/request budget is almost up. "
                                 "Stop and reply with your summary."})
            try:
                reply = await asyncio.wait_for(
                    self._model_call(messages, wrap_up),
                    None if left is None or wrap_up else max(1, left - WRAP_UP_SEC))
            except asyncio.TimeoutError:
                continue
            except Exception as exc:  # openai.APIError and friends
                status = getattr(exc, "status_code", None)
                if self.model_requests >= MAX_MODEL_REQUESTS:
                    await s.log("veriflow request budget exhausted after "
                                f"failed call ({str(exc)[:200]}); finishing")
                    break
                if status == 400 and CONTEXT_FULL.search(str(exc)):
                    if self._shorten(messages):
                        continue
                    raise
                wait = next(waits, None)
                if wait is None or not (status is None or status in (408, 409, 429)
                                        or (isinstance(status, int) and status >= 500)):
                    raise
                await s.log(f"model call failed ({str(exc)[:200]}); retry in {wait}s")
                await asyncio.sleep(wait)
                continue
            waits = iter(RETRY_WAITS)
            usage = getattr(reply, "usage", None)
            if usage:
                details = getattr(usage, "prompt_tokens_details", None)
                await s.usage(model_name(), usage.prompt_tokens,
                              usage.completion_tokens,
                              getattr(details, "cached_tokens", 0) or 0)
            message = reply.choices[0].message
            cut = reply.choices[0].finish_reason == "length"
            text = head + (message.content or "")
            if text:
                s.final_message = text
            turn = message.model_dump(exclude_none=True) \
                if hasattr(message, "model_dump") else dict(message)
            tool_calls = turn.get("tool_calls") or []
            if wrap_up or not tool_calls:
                if not wrap_up and (not message.content or cut) \
                        and nudges < MAX_NUDGES \
                        and self.model_requests <= MAX_MODEL_REQUESTS - 2:
                    nudges, head = nudges + 1, text
                    if message.content:
                        messages.append(turn)
                    messages.append({"role": "user", "content":
                                     "Continue the task, and finish with your summary."})
                    continue
                # ---- pre-done gates: repair loop, bounded ----
                # Gates themselves cost no model requests. A repair needs
                # 2 requests left (one tool turn to fix, one final), so
                # only start it when the budget can pay for both.
                if not wrap_up and self.repairs < MAX_REPAIRS \
                        and self.model_requests <= MAX_MODEL_REQUESTS - 2:
                    report = await remote_verify(s, s.instruction)
                    await s.log("veriflow gates: " + report.summary().replace("\n", " | "))
                    self.ledger.append({"tool": "pre_done_gates",
                                        "ok": report.passed,
                                        "detail": report.summary()[:500],
                                        "elapsed_sec": round(time.monotonic()-self.started, 1)})
                    if not report.passed:
                        self.repairs += 1
                        messages.append(turn)
                        messages.append({"role": "user", "content":
                            "VeriFlow verification gates FAILED. Fix every failure, "
                            "then finish again:\n" + report.summary()})
                        continue
                return s.final_message or text or "Task finished."
            nudges, head = 0, ""
            messages.append(turn)

            async def _run_one(call):
                fn = call["function"]
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                    if not isinstance(args, dict):
                        raise TypeError("not a JSON object")
                    fn["arguments"] = json.dumps(args, allow_nan=False)
                except (TypeError, ValueError) as exc:
                    fn["arguments"] = "{}"
                    return (f"error: arguments are not a JSON object "
                            f"({exc}); send again")
                await s.log(f"{fn['name']} {fn['arguments'][:200]}")
                return await self.run_tool(fn["name"], args)

            # Batched calls are independent by instruction; run them
            # concurrently (Session supports concurrent requests) and
            # keep results in call order.
            contents = await asyncio.gather(
                *(_run_one(call) for call in tool_calls))
            for call, content in zip(tool_calls, contents):
                messages.append({"role": "tool", "tool_call_id": call["id"],
                                 "content": content})
            left = s.time_left()
            note = (f"\n[model requests used {self.model_requests}/"
                    f"{MAX_MODEL_REQUESTS}; last is reserved for the "
                    f"final summary — batch all remaining tool calls]")
            if left is not None:
                note += f" [{int(left // 60)} minutes left]"
            if messages:
                messages[-1]["content"] += note
        await s.log(f"veriflow model requests used: {self.model_requests}/"
                    f"{MAX_MODEL_REQUESTS}")
        return s.final_message or "Stopped at VeriFlow request budget."

    @staticmethod
    def _shorten(messages) -> bool:
        long = [n for n, m in enumerate(messages)
                if m.get("role") == "tool" and len(m.get("content", "")) > 2 * CUT_KEEP]
        if not long:
            return False
        for n in long[:max(1, len(long) // 2)]:
            messages[n]["content"] = (messages[n]["content"][:CUT_KEEP] +
                                      "\n[... cut to save context ...]")
        return True


async def solve(session, client=None) -> str:
    return await VeriFlowAgent(session, client=client).run()
