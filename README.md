# VeriFlow v3 — Agent Harness on Physical-Engineering's Last Exam

Daniel Innocent (Kaggle `mdtbmw`) · $400,000 · final submission
**5 Jan 2027** (closes 6 Jan 2027) ·
https://www.kaggle.com/competitions/physical-engineerings-last-exam

> ## Status: REAL HARNESS, NOT YET A QUALIFYING ENTRY
> The v2 stub defects are fixed and locally smoke-tested (below).
> What still blocks qualification is **not code**: there is no
> `artifacts/` yet (mandatory, generated only by `eval/run.py` on the
> 29 gated dev tasks), the writeup numbers are still simulated except
> local gates, and `kit check` has not run (needs Docker + `uv` +
> model proxy). Do not submit this as final until CHECKLIST.md is
> complete and `kit check` ends with `ready to submit`.

## What is now real (was stub in v2)

| v2 defect | v3 fix |
|---|---|
| `EchoClient`, no model called | Real OpenAI-compatible client (`harness.make_client`) reading `MODEL_BASE_URL`/`MODEL_API_KEY`/`MODEL_NAME` (mirrored `OPENAI_*`), declared model `google-cloud/gemini-3.8-flash`, reasoning effort `high` (Gemini refuses `max`), `MAX_OUTPUT_TOKENS` respected, retry/backoff on 408/409/429/5xx, context-full trimming, usage reported per call. No key in code; missing env = clear `RuntimeError`, never a fake answer. |
| Protocol inverted (waited for evaluator frames) | Maintained `taskbridge.py` copied verbatim from `google-research/ple` @ `5cf736f8b6e6f28eea71cae52de0c3bedaa88fa2` (2026-11-23, Apache-2.0 header retained). Harness receives the opening `task` message, then **initiates** `exec`/`read_file`/`write_file`/`http` with IDs, and finishes with `done`/`error`. `serve.py` binds `0.0.0.0:$PORT` via `taskbridge.run(solve)`. |
| MCP/http unwired | `taskbridge.MCPClient`: `initialize` → `notifications/initialized` → `tools/list` → `tools/call` over `Session.http` (only URLs in the task's `mcp_servers`). Small catalogs (≤128 tools, ≤40k schema chars) exposed directly as function tools; large catalogs via `mcp_find`/`mcp_call` (pattern from `custom-openai`). |
| Build wrote only plan.md + digest.md | Model tool loop (`bash`, `read_file`, `write_file` with append, MCP tools) produces the task's actual deliverables. VeriFlow stages are in the system prompt: Digest → Plan → Build → Verify → Done. |
| Digest/BM25/gates not in loop | Remote digest: `find` inventory + bounded `read_file` extraction in the harness process, BM25 (`lookup.py`) over task text, top hits in the first prompt + `lookup_task` tool. Gates: `verify.py` uploaded to `/tmp/veriflow/` in the task container and executed there — as a `verify_deliverables` tool **and** automatically before `done`; failure is fed back for repair (max `VERIFLOW_MAX_REPAIRS`, default 2), then the summary is sent anyway so a task never ends without `done`. Evidence ledger kept in-process and logged. |

Loop/retry/wrap-up behaviour follows `sample_submissions/minimal`
(Apache-2.0); MCP discovery follows `sample_submissions/custom-openai`.
`submission.yaml` is official format (`name: veriflow`,
`model_api: google-cloud/gemini-3.8-flash`, `install:`/`serve:` strings,
quoted env). Dependencies pinned exactly as the sample:
`openai==3.26.1`, `websockets==15.0.1`.

## Model-request budget (≤15/task incl. judge)

Why a task could exceed 20 Gemini requests before: `MAX_TURNS=300`
(one request per turn, and nothing told the model to batch tools, so
plan/explore/write/verify/re-open each cost turns), OpenAI SDK
`max_retries=5` stacked invisibly on 5 harness retry waits (up to
~36 HTTP attempts per logical turn in the worst case), 3 nudges and
2 gate repairs. The verify gates themselves cost **zero** model
requests (mechanical, in-container); the judge is separate — eval
verifiers (`rubric`/`checks-judge`) call it, typically once per task,
with up to 3 regrade passes if grading fails, and a judge alias on
the same Gemini key spends the same quota.

Now (`harness.py`, `submission.yaml`): hard cap
`VERIFLOW_MAX_MODEL_REQUESTS=12` counting **every attempt** (first
tries, retries, context-full and timed-out calls), SDK retries off
(`max_retries=0`), harness retries cut to 2 waits, nudges 1, repairs
1 (only started with ≥2 requests left: fix + final), last request
reserved tool-free for the final summary, `parallel_tool_calls=True`
with concurrent execution of batched calls, and a system prompt that
requires plan-in-first-reply, batched parallel reads/writes, one
combined bash script, and one verify pass. Each tool result reports
requests used/12.

Estimate after change: typical task 6–9 harness requests + 1 judge =
**7–10 total**; worst case 12 harness + 1 judge = 13, or 12 + 3
judge regrades = **15**, assuming one judge call per grading pass.
If a verifier makes multiple judge calls per pass, no harness cap can
guarantee the total — give the judge its own key/quota
(`JUDGE_BASE_URL`/`JUDGE_API_KEY`) or lower
`VERIFLOW_MAX_MODEL_REQUESTS`. A LiteLLM proxy in front must run
`num_retries: 0`, or each counted request fans out upstream. Kit
check's model probe and smoke/MCP tasks, and any second-model run,
are extra beyond the per-dev-task budget.

## Local test results (2026-12-11, this machine)

- `python3 validate.py` → **gate expectations met: 42/42** (synthetic
  defect-injection fixtures; digest discipline hint electrical;
  BM25 top hit brief.md). Synthetic only — not a dev score.
- `python3 tests/smoke_test.py` (venv with pinned deps) → **PASSED**.
  Mock evaluator over a real WebSocket to the real `taskbridge`
  server; scripted fake model (no API key used). Verified in order:
  digest `exec`+`read_file`, MCP `initialize`/`notifications/initialized`/
  `tools/list`/`tools/call` via `http`, tools offered include direct
  MCP tool `apps__get_doc`, `bash`+`lookup_task`+MCP execution,
  `write_file` deliverables, **gate failure (placeholder) blocks
  finish and forces repair**, fixed deliverable, `verify_deliverables`,
  gate pass, `done` with final message, `usage` frames sent.
  Request sequence included exec/read_file/write_file/http/usage/done.
- Official kit validator (ple clone @ above SHA, deps in venv, no
  Docker): `python -m kit validate <this dir>` →
  `ok: veriflow, google-cloud/gemini-3.8-flash (Gemini 3.8 Flash); egress none`
- All Python files compile; no stub markers remain.

## What could NOT be tested locally (and why)

- **`kit check` smoke/MCP/model stages** — needs a local Docker daemon
  and `uv` (neither present here: `which uv docker` empty) plus a
  model proxy (`MODEL_PROXY_URL`/`MODEL_PROXY_KEY`, GCP project) or
  own-model key. The mock-evaluator smoke test is a substitute for
  protocol correctness, not for kit check.
- **Real model call** — no proxy/key available here; client
  construction from env vars is tested, a live completion is not.
- **`eval/run.py` / `artifacts/`** — needs Docker, `uv`, Harbor
  0.20.0, gated HF dataset access + `HF_TOKEN`, ~10 GB+ disk for
  images (MCP world images ~17 GB), and model+judge access. None
  available here. **No artifacts were hand-made.**
- **Dev scores / model comparison / ablations** — therefore still
  simulated in `writeup.md` (1,895 words, copied from v2) except the
  42/42 local gates. Replace with measured numbers per CHECKLIST.md.
- Cancel/timeout path is inherited from taskbridge (wrap-up at
  240 s, final_message always maintained) but not exercised locally;
  run `kit check --cancel-test` when Docker is available.

## Files

`serve.py` entry point · `harness.py` agent loop · `taskbridge.py`
protocol (verbatim upstream) · `digest.py`/`lookup.py`/`verify.py`
VeriFlow stages · `submission.yaml` · `requirements.txt` · `LICENSE`
(MIT; upstream files retain Apache-2.0 headers) · `validate.py` ·
`tests/smoke_test.py` + fixtures · `writeup.md` + `figures/`
(simulated numbers labelled) · `CHECKLIST.md` exact remaining steps.
No `artifacts/` — see checklist. Never commit `.env`/keys/tokens.
