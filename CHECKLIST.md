# VeriFlow v3 — exact steps to a qualifying entry (deadline 5 Jan 2027)

Harness code is real and smoke-tested (README.md). Everything below
needs a machine with Docker + `uv` and Daniel's accounts. Work
backwards: artifacts + measured writeup done by ~2 Jan 2027.

## Access Daniel must provide (secure entry only — never in chat/repo)

1. **Hugging Face**: account signed in, accept terms at
   https://huggingface.co/datasets/google/physical-engineerings-last-exam
   then a **read token** (`HF_TOKEN`) via secure entry / env file
   outside the repo. Without gated-dataset acceptance, `eval/run.py`
   cannot download the 29 dev tasks.
2. **Model access, one of**:
   - GCP project for the local proxy (billed to Daniel):
     `gcloud auth application-default login`, `VERTEXAI_PROJECT`,
     `MODEL_PROXY_KEY` (self-generated), `kit/model_proxy/start.sh`.
     This is the only route that generates artifacts with the exact
     submitted `google-cloud/gemini-3.8-flash` model — preferred.
   - Or a personal API key (Gemini/OpenAI/Anthropic) for local runs
     only, documented in the writeup; final `model_api` must still be
     `google-cloud/<id>`. Kit guidance: generate artifacts with the
     exact submitted model — follow the stricter rule if possible.
3. **Judge**: defaults to Claude Opus 5.5 via the model proxy
   (`MODEL_PROXY_URL`/`MODEL_PROXY_KEY`), or `JUDGE_BASE_URL` +
   `JUDGE_API_KEY` (+ optional `JUDGE_MODEL`). Organisers re-score
   artifacts with the official judge; local judge numbers are for the
   writeup comparison only.
4. **GitHub** `hqmdtbmw`: create `veriflow` repo (public, or private
   + install the ple-submission GitHub App and make public at close).
   Push is a parent/browser step — not done here.
5. **Machine**: Docker daemon (local, not remote `DOCKER_HOST`),
   `uv`, ~10 GB free for base images + room for ~17 GB MCP world
   images; full dev set slot = 6 CPUs / 16.25 GB RAM. Windows: WSL2,
   entry inside Linux filesystem.

## Commands

```bash
git clone https://github.com/google-research/ple.git
cd ple
uv tool install harbor==0.20.0 --with websockets
# env file OUTSIDE the entry repo, e.g. ple/local.env:
#   HF_TOKEN=<read token>
#   MODEL_PROXY_URL=http://localhost:4000
#   MODEL_PROXY_KEY=<key given to start.sh>

# local proxy (google-cloud models, billed to Daniel's GCP project)
# QUOTA: set num_retries: 0 in the proxy config (LiteLLM default fan-out
# would multiply every harness request). Harness is hard-capped at
# VERIFLOW_MAX_MODEL_REQUESTS=12/task; judge alias on the same key adds
# ~1 (up to 3 regrades). See README "Model-request budget".
gcloud auth application-default login
export VERTEXAI_PROJECT=<gcp-project> MODEL_PROXY_KEY=$(openssl rand -hex 24)
kit/model_proxy/start.sh &

# 1) readiness stages: yaml, files/secrets scan, build, model, listen,
#    smoke (/app/hello.txt + done), MCP task, artifacts review
uv run python -m kit check ../agent-harness-v3 --env-file local.env
#    also once:  uv run python -m kit check ../agent-harness-v3 --cancel-test
#    (will NOT print "ready to submit" until artifacts/ exists+committed)

# 2) dev set -> artifacts/  (29 tasks; up to 6 h/task, most far sooner)
uv run python eval/run.py ../agent-harness-v3 --env-file local.env
uv run python -m kit artifacts ../agent-harness-v3
#    limits: artifacts/ <=512 MiB, <=10,000 files, no LFS/symlinks;
#    per task <=256 MiB/2,000 files; one file <=95 MiB

# 3) second model for the rubric table (>=2 models, 29 dev tasks):
#    copy entry, set model_api: google-cloud/gemini-3.1-pro-preview
#    (or claude-opus-5-5 / gpt-oss-120b), rerun eval with --no-export
#    or a separate copy so final artifacts stay from the submitted
#    model+harness. Record score, calls, tokens, runtime, cost each.
#    Ablations if time: VERIFLOW_MAX_REPAIRS=0 (gates off) vs on.

# 4) replace simulated writeup numbers with measured ones:
#    real failures+taxonomy, one concrete dev task, >=2-model table,
#    score-vs-cost fig2 + failure fig3 regenerated, local model/judge
#    setup documented. wc -w writeup.md  (<=2,000; now 1,895)

# 5) commit everything together, push, get SHA
cd ../agent-harness-v3
git init -q   # if needed; entry must be root of its own repo
git add -A && git commit -m "VeriFlow harness and dev artifacts"
git rev-parse HEAD    # 40-char SHA -> top of writeup + Project Links
git remote add origin https://github.com/hqmdtbmw/veriflow.git
git push -u origin main

# 6) final gate — must end exactly: ready to submit
cd ../ple
uv run python -m kit check ../agent-harness-v3 --env-file local.env
uv run python -m kit artifacts ../agent-harness-v3
# optional offline regrade: uv run python eval/run.py --artifacts ../agent-harness-v3
```

Any code/model change after step 2 invalidates artifacts (manifest
digest is checked): regenerate artifacts, re-commit, new SHA.

## Kaggle writeup (parent/browser step, before 5 Jan 2027)

1. Check Daniel's already-submitted v1 writeup for retract/edit
   (⋯ menu). Do not un-submit until v3+repo+artifacts are ready.
   Preferred: edit that writeup in place; duplicate writeups risk
   disqualification — clarify in forum/support if edit is unavailable.
2. Paste final `writeup.md` (SHA at top), upload fig1/fig2/fig3,
   add https://github.com/hqmdtbmw/veriflow under Project Links.
3. Submit; verify status = Submitted (not Draft); record timestamp
   (tie-break). Re-submit improvements before the deadline with
   matching regenerated artifacts + new SHA each time.
