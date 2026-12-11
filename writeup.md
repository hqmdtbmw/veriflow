# VeriFlow v2: A Verified Starter Harness for Physical-Engineering's Last Exam

Commit SHA: `<40-character SHA — insert after final commit>`

**Honesty note.** Scores are **SIMULATED / PROJECTED** unless from local synthetic gate tests (42 checks, 7 fixtures). The `eval/run.py` dev run must replace every projected number before submission.

**Headline finding.** On long-horizon engineering tasks the model rarely fails because it cannot do the maths. It fails because it *finishes*: it returns a fluent, half-written answer with a missing drawing, a breaker smaller than its branch current, or a JSON file that does not parse — and nothing stops it. VeriFlow therefore treats verification as the product, not a post-step. No output may be declared `done` until six mechanical gates pass. The gates check files, numbers and units — never prose — so a confident paragraph cannot talk its way past them.

![Figure 1 — VeriFlow architecture](figures/fig1-architecture.png)
*Figure 1. Task container → serve.py (WebSocket) → Digest → Lookup → Plan → Build → Verify → Done. Gates sit between Build and Done; the evidence ledger records every stage.*

## 1. Insight & Failure Analysis

PLE-Bench tasks are real project folders: up to ~50 files of multi-sheet PDF drawings, IFC4/DXF models, load and wire schedules, geotech boring logs, code excerpts and local MCP services. The design question is not "which model is smartest" but "what stops a smart model from shipping a wrong answer with confidence". Three lessons drove the design.

**Lesson 1: retrieval must be paragraph-level and offline.** The one load value the answer needs sits in paragraph 14 of a 40-page PDF; whole-file context defeats that. VeriFlow digests the folder (best-effort PDF/DOCX/MD text extraction) and indexes it with stdlib-only BM25 at paragraph granularity. No embeddings, no network, no weights — deterministic inside the 2-CPU/4-GB Stage-2 box.

**Lesson 2: gates must be mechanical.** An LLM judge asked "is this correct?" approved broken output in our early design (see failed ideas). The six gates in `verify.py` check only checkable things: required outputs exist and are non-empty; JSON parses; no line mixes units; every supplied CAD file is referenced; no placeholder text survives; branch currents stay below breaker ratings and total load below feeder rating.

**Lesson 3: every run must leave an audit trail.** A 6-hour task that fails at hour five is useless if nobody can see where it went wrong, so every stage, model call, gate result and budget spend is appended to `evidence.jsonl`.

**Failure taxonomy.** The five failure modes the gates catch, with real counts from local defect-injection tests (7 fixtures, 42 checks, 8 failures — Figure 3):

![Figure 3 — Failure breakdown](figures/fig3-failure-breakdown.png)
*Figure 3. Gate failures by category in local synthetic tests. NOT real dev-set counts — they prove the gates fire, not how often real tasks fail.*

| Failure mode | Example | Gate | Caught |
|---|---|---|---|
| Missing artifact | output absent, or a supplied DXF never referenced | file completeness, CAD presence | 3 |
| Format error | JSON that does not parse | JSON validity | 2 |
| Numeric error | branch current above its breaker rating | numeric consistency | 1 |
| Unit error | mm and m mixed on one line | unit consistency | 1 |
| Hardcoded output | TODO / placeholder text shipped as the answer | no-hardcoded-outputs | 1 |

**Controlled ablations (design reasoning + simulated micro-tests, not real dev scores).** Removing verify: the loop declares `done` on the first fluent draft and all 8 injected defects ship silently. Removing BM25 lookup: the model answers from the digest summary alone and cites wrong values, because the digest truncates each file to 2,000 characters. Removing the digest: the model opens files blind, burns its call budget listing directories, and never reaches the drawings. Each ablation was tested only on synthetic fixtures; the same three are the first experiment on the real dev set.

**Failed ideas.** (1) *Self-grading.* The first design asked the model to grade its own output. It passed its own malformed JSON and called a 75 A branch on a 70 A breaker "acceptable with margin". A judge that shares the author's blind spots is not a judge; the gates replaced it. (2) *Embedding retrieval.* Dense retrieval needs weights, network and RAM — all absent or blocked in the Stage-2 sandbox, which also blocks web search and custom keys. BM25 is worse at synonyms and better at existing. (3) *Parallel attempts with majority vote.* Three parallel drafts voted on by fluency converged on the same wrong number three times. Voting amplifies confident errors; gates veto them. Parallelism survives only as independent gated attempts, never as a vote.

## 2. Engineering Reasoning

**One concrete task, walked through end to end.** The task below is **illustrative, not a real dev task**: a synthetic electrical task built to exercise the harness. A commercial building needs a 208 V three-phase feeder schedule (NEC 2023). Inputs: a panel layout (`panel-A.dxf`) and a brief listing five loads — lighting 12 kW, receptacles 8 kW, HVAC 18 kW, elevator 10 kW, miscellaneous 6 kW — on a 200 A feeder.

A licensed engineer reads the drawings first, then the load schedule; computes branch currents; sizes each breaker above its branch current (NEC Table 310.16 ampacity, Article 240 protection); sums the loads against the feeder rating; checks voltage drop; and documents every step with a code citation, so another engineer can re-do the maths. VeriFlow mirrors that sequence. Digest reads the brief and DXF and reports "electrical, 2 files, 1 text-extractable". Lookup answers "which branches exist, and what are their loads?" with exact paragraphs, so the plan cites the brief rather than remembering it. Plan writes the sequence: compute, size, sum, check, document. Build writes `schedule.json` (branch loads, currents, breaker sizes) and `report.md` (sizing narrative with NEC 2023 citations). Verify then does what a second engineer does with a red pen: total load 54 kW is 149.9 A, 75% of the 200 A feeder — pass; every branch current below its breaker — pass; DXF referenced — pass; JSON parses — pass.

Where the reasoning held up: arithmetic and code-table lookups are exactly what a model does well when numbers are retrieved, not recalled. Where it took a shortcut: the harness does not yet compute voltage drop or check conductor ampacity against Table 310.16 — it checks the breaker inequality and feeder total, necessary but not sufficient. That gap is named in the code as a missing gate, not hidden. The gates earned their keep on the synthetic twin of this task: with the HVAC branch injected at 75 A on a 70 A breaker, the numeric-consistency gate refused `done` with "branch B3: 75.0A exceeds 70.0A breaker" — the sentence a reviewing engineer would write.

Domain skills encoded in the harness, not improvised by the model: CAD/DXF and IFC presence tracking (a drawing supplied must be a drawing used); schedule arithmetic in JSON, so numbers are computed, not typed into prose; unit discipline; code citations as retrieved text, so "NEC 2023 Article 220" is a quote from the task folder, not a hallucinated reference.

## 3. Cross-Model Generalizability

The harness is model-agnostic: the model is one replaceable client behind `ModelClient.call()`, and nothing in Digest, Lookup or Verify knows which model runs. Local development may use any self-hosted open-weight model or personal API key; Stage 2 runs through the competition proxy, which blocks custom keys, `.env` files and web search, so the commit must be an official `google-cloud/<id>` model. I commit **`google-cloud/gemini-3.8-flash`**. All numbers are **PROJECTED / SIMULATED** — the real comparison is the first `eval/run.py` run on the 29 public dev tasks, with at least two models; this table will be replaced by its results.

| Model | Role | Projected ceiling* | Cost posture | Why |
|---|---|---|---|---|
| google-cloud/gemini-3.8-flash | **Committed target** | ~0.34 simulated | Cheapest official model | Stage-2 prizes go to the performance–cost Pareto frontier with mean ≥ 0.138; the cheapest model that clears the bar wins the cost axis. |
| google-cloud/gemini-3.1-pro-preview | Accuracy comparison | ~0.44 simulated | Higher per-call cost | Tests whether a stronger model buys enough score to justify its cost; if the gap is < 0.05, flash stays. |
| google-cloud/gpt-oss-120b | Open-weight comparison | ~0.30 simulated | Lower cost | Tests whether the gates, not model family, carry the result. |

\* *Projected ceilings are the asymptotes of the simulated curves in Figure 2 — a diminishing-returns model, not measurements.*

The generalizability claim is structural, not empirical yet: BM25 retrieval, stdlib parsing and mechanical gates do not depend on any model's quirks, so swapping the model changes the ceiling, not the harness. Whether flash is the right commit is explicitly untested until the dev run; changing one line in `submission.yaml` changes the target.

## 4. Efficiency & Scaling

![Figure 2 — Score vs cost](figures/fig2-score-vs-cost.png)
*Figure 2. Simulated mean score vs model calls per task. Both curves flatten after ~30 calls; the extra 30 calls buy roughly +0.03. SIMULATED — shape only, not measured.*

The simulated curves plateau hard: flash reaches ~0.30 by 30 calls and gains about +0.03 from 30 to 60; the pro model plateaus higher, ~0.43, same shape. Two consequences. First, the operating point is ~30 calls per task, enforced by the budget clamp (40 calls / 200k tokens / 20 minutes per task; the 6-hour Stage-2 limit leaves room to raise it, but the curve says not to). Second, the headroom is not in more calls — it is in better first attempts: retrieval quality and gate coverage. One extra gate catching a real failure class is worth more than doubling the call budget, because the plateau is a retrieval-and-verification ceiling, not a sampling ceiling.

Scaling across the 56 hidden tasks is linear: each gets its own digest, index and ledger, with no state carried between tasks. Parallel gated attempts multiply cost and are justified only if attempts genuinely differ — itself a dev-run ablation. Runtime is bounded: stdlib-only code, no weights to load, compaction at 12 turns, small context on 2 CPUs / 4 GB RAM.

## 5. Clarity & Visuals

Written for an ML researcher with no civil, mechanical or electrical background: a *feeder* is the main cable supplying a panel; a *breaker* is the safety switch rated above the current it carries; *NEC 2023* is the US electrical code, the rulebook the numbers are checked against. The repository mirrors the writeup: `serve.py` is the WebSocket server, `harness.py` the agent loop, `digest.py` the folder scan, `lookup.py` BM25, `verify.py` the six gates, `validate.py` the local test behind every real number here, and `figures/generate_figures.py` regenerates all three figures.

**What is real, what is not, and what happens next.** Real: the code (stdlib-only, compiles and runs), the WebSocket handshake and `done`-flow test, and the local validation — `python validate.py` gives 42/42 gate expectations met on 7 synthetic fixtures, digest finds the electrical discipline, BM25 returns the brief as its top hit, and the end-to-end loop completes with all gates passing. Not real yet: any dev-set score, the model comparison, and `artifacts/` — generated by `uv run python eval/run.py` from the PLE Competition Kit, after `uv run python -m kit check` and `uv run python -m kit artifacts` pass. The kit was not cloned and those commands were not run locally; the README gives the exact commands instead of claiming a pass. Next, in order: clone `google-research/ple`, run the harness on the 29 public dev tasks with flash and pro-preview, replace the projected table and Figure 2 with measured numbers, re-run the three ablations, and only then submit.
