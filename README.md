# DuCO-Agent

DuCO-Agent is an agentic, multi-modal Coordination-of-Benefits (COB) system for a dual-coverage
household in Mumbai: Priya and Aarav Sen, each insured through their own employer and each a
dependent spouse on the other's plan. It reads the household's raw paperwork: a scanned
physiotherapy invoice with handwritten corrections, an MRI report PDF whose third page is a
scanned handwritten referral, a phone photo of a surgeon's estimate, and a free-text question.
From these it works out which plan pays first, what the family pays in rupees, drafts and submits
pre-authorisation letters to both insurers, records an audio briefing in English and Hindi, and
shows the result on a dashboard with a full trace. Claude perceives and writes. Deterministic,
tested Python decides and calculates. Every number, code and date in an output traces to a
document quote, an API response, a plan clause, a regulation or a calculation step.

**The answer in one line:** under standard rules your family pays ₹4,200. Claim Priya's
physiotherapy from Plan B first and you pay ₹0. The single recommendation is to tell both insurers
that Plan B is the first payer for that claim. Aarav's surgery is Plan B first either way.

| Claim order | Priya's physiotherapy | Aarav's ACL surgery | Household pays | Plan A floater left |
|---|---|---|---|---|
| Standard rules (S1) | Plan A → Plan B | Plan B → Plan A | **₹4,200** | ₹4,20,200 |
| Recommended (S2): Plan B first for the physiotherapy | Plan B → Plan A | Plan B → Plan A | **₹0** | ₹4,16,000 |

Every run computes and ranks all claim orders (S1 to S4), so the dashboard and the CLI show the
standard figure and the recommendation from the same run. The ₹4,200 → ₹0 gap comes from a
deliberate choice in our mock plans, explained under [COB math](#cob-math). The recommendation rests on the IRDAI Master Circular on Health Insurance Business (29 May 2024), Chapter I
para 18(a): the policyholder chooses which policy to claim under, and that insurer is primary.
Plan A is Insurer1 (Priya's employer, family floater). Plan B is Insurer2 (Aarav's employer).

![Dashboard: Your summary](docs/screenshots/overview.png)

## See the outputs without running anything

A complete real run is committed in [`examples/golden-run/`](examples/golden-run/), so every output can be opened without API keys. It is the standard-order run: the family pays ₹4,200.

| Output | Open |
|---|---|
| Pre-authorisation letters (PDF) | [Insurer2 · Plan B, primary](examples/golden-run/letters/pa-clm-aarav-acl-plan_b.pdf), [Insurer1 · Plan A, secondary](examples/golden-run/letters/pa-clm-aarav-acl-plan_a.pdf) |
| Audio briefing, English | [WAV](examples/golden-run/briefing/briefing_en-IN.wav) (4.6 MB), [transcript](examples/golden-run/briefing/briefing_en-IN.txt) |
| Audio briefing, Hindi | [WAV](examples/golden-run/briefing/briefing_hi-IN.wav) (5.7 MB), [transcript](examples/golden-run/briefing/briefing_hi-IN.txt) |
| Household cost flow (Sankey) | [SVG](examples/golden-run/cost-flow.svg), [PNG](examples/golden-run/cost-flow.png) |
| Full result and agent trace | [`run.json`](examples/golden-run/run.json), [`trace.jsonl`](examples/golden-run/trace.jsonl), [`evidence.json`](examples/golden-run/evidence.json) |

The folder is about 10 MB, almost all of it the two WAV files. Paths in it are relative to the folder. Apart from the A-DED-CREDIT entry in the `assumptions` lists of `run.json` and `evidence.json`, refreshed to the current register text, the files are exactly as the run wrote them. The dashboard shows this run, labelled "Bundled example, not a live run", whenever `out/runs/` has no runs, with working audio players, letter previews and the Sankey. Once real runs exist the newest one is the default, and the example stays selectable at the end of the run list. The Docker image includes `examples/`, so a fresh deployment has audio too.

## What it does, in 30 seconds

```mermaid
flowchart LR
  IN["4 inputs: invoice PNG, MRI PDF, estimate JPG, query TXT"] --> X["Intake: Claude vision + RapidOCR cross-check"]
  X --> V{"Validate: arithmetic, cross-document, chronology"}
  V -- "blocker" --> R["Re-extract (max 2)"] --> V
  V --> C["Claims: codes only from verified knowledge base"]
  API["Mock Insurer1 / Insurer2 APIs"] --> P["Plans + pre-auth rules (parallel per plan)"]
  C --> P --> COB["COB engine in integer paise + scenario optimiser"]
  COB --> L["Pre-auth letters: verified, PDF, submitted"]
  COB --> B["Audio briefing: Sarvam bulbul:v3, en-IN + hi-IN"]
  L --> D["Dashboard + trace"]
  B --> D
```

## Quickstart

**Prerequisites:** [uv](https://docs.astral.sh/uv/) (it installs Python 3.12, pinned in
`.python-version`; 3.11 to 3.13 are supported), and Google Chrome or a Playwright Chromium for
the PDF letters (`uv run playwright install chromium` if Chrome is not installed).

```bash
uv sync
cp .env.example .env        # then set CLAUDE_API and SARVAM_API
uv run duco run             # about 2 minutes on the four inputs in data/inputs/
uv run duco serve           # dashboard at http://127.0.0.1:8000
```

`duco run` flags:

| Flag | Values | Default | Effect |
|---|---|---|---|
| `--mode` | `standard_cob`, `irdai_choice` | `standard_cob` | Advanced, optional. `standard_cob` reports the standard order and prints the recommendation beside it. `irdai_choice` makes the recommended order the run's headline result. Both compute and rank all claim orders, and the dashboard has no mode switch |
| `--fault-profile` | `off`, `demo`, `chaos` | `DUCO_FAULT_PROFILE` or `demo` | Fault injection in the mock insurer APIs |
| `--resume` | `RUN_ID` | none | Continue a run from its SQLite checkpoint |
| `--inputs` | `DIR` | `data/inputs` | Read a different set of input documents |

`duco serve` takes `--host` and `--port`. It starts the mock insurers and the dashboard, and the
dashboard's **Run a new analysis** button starts a new run through `POST /api/runs` and shows
stage-by-stage progress over SSE.

Output of `uv run duco run --mode standard_cob` for the committed golden run in `examples/golden-run/` (per-node timing lines omitted; the summary is regenerated from its `run.json` with the CLI's own summary function, without running the pipeline):

```text
duco run  mode=standard_cob  fault_profile=demo
  ...
Run run-20261204-161143-9ad4  status=completed  mode=standard_cob
claim                          primary             secondary      member
clm-priya-pt            plan_a ₹16,800         plan_b ₹9,000      ₹4,200
clm-aarav-acl         plan_b ₹3,87,000        plan_a ₹63,000          ₹0
Household out-of-pocket: ₹4,200
>> Recommendation: claim clm-priya-pt (Priya) from plan_b (Insurer2) first. Household pays ₹0 instead of ₹4,200.
Letters: plan_b:submitted, plan_a:submitted
Briefings: en-IN:ready, hi-IN:ready
Pending questions: 0   Issues: 4   Degradations: 0
Run folder: out/runs/run-20261204-161143-9ad4
```

The `demo` fault profile injected a 503, a 429 and a truncated JSON body during this run. All
three were absorbed by retries, so there are no degradations; the three `retry` events are in
`trace.jsonl` and in the dashboard's Agent activity view.

Each run writes `out/runs/<run_id>/`, and `out/runs/latest` points to the newest one:

| Path | Contents |
|---|---|
| `run.json` | The full `RunResult`: documents, claims, COB result with every adjudication step, scenarios, letters, briefings, issues, evidence, assumptions, trace, degradations |
| `trace.jsonl` | One `TraceEvent` per line (`seq`, `ts`, `node`, `kind`, `message`, `data`) |
| `evidence.json` | The evidence ledger and Assumptions Register, snapshotted after every node |
| `checkpoint.sqlite` | LangGraph checkpoints used by `--resume` |
| `pending_questions.json` | Questions for the user that the run could not resolve itself |
| `letters/` | `pa-<claim>-<plan>.html` and `.pdf` for each pre-auth letter |
| `briefing/` | `briefing_en-IN.txt/.wav` and `briefing_hi-IN.txt/.wav` |

Without `CLAUDE_API`, extraction runs OCR-only, values are marked "needs confirmation" and each
image or PDF document carries an `LLM_DEGRADED` issue. Without `SARVAM_API`, briefings are `text_only`. Both
emit `degraded` trace events.

## How it maps to the rubric

| Area | What to look at | Code | Where to see it |
|---|---|---|---|
| **Agentic (40%)** | LangGraph state graph with conditional routing; bounded validate ⇄ reextract loop; human-review interrupt; parallel fan-out per plan; parallel outputs; resilient tool use (retry, breaker, stale cache); scenario planning over 2^n claim orders; self-verification with regeneration; checkpoint and resume | `pipeline/graph.py`, `insurers/client.py`, `validation/reconcile.py`, `verify.py`, `cob/engine.py` | Default `demo` run: trace kinds `decision`, `tool_call`, `llm_call`, `retry`, `validation_fail`, `verifier_pass`. Under faults or in the tests named below: `circuit_open`, `fallback`, `degraded`, `reextract`, `verifier_fail`, `user_question`. Dashboard **Agent activity** |
| **Multi-modal (20%)** | Per-page routing (PDF text layer or image); OpenCV quad-warp, deskew and CLAHE; Claude vision with RapidOCR as an independent second reader; crop-and-zoom re-reads; handwriting, strike-through corrections and negated findings; outputs as HTML/PDF letters, WAV audio in two languages, and a Sankey cost flow | `intake/media.py`, `intake/extract.py`, `intake/grounding.py`, `letters/pdf.py`, `briefing/` | Dashboard **Documents & evidence** (source viewer with every PDF page, quote and page per value), **Listen to the briefing**, **Where the money goes** |
| **INR math and compliance (20%)** | Integer paise with half-up rounding; rules as data with clause ids; chronological accumulators; cross-plan deductible credit; Q4 carryover; OOP cap; physio limits; family floater; IRDAI para 18(a) and NAIC Model 120; CPT/ICD-10-CM, NCCI and 8-minute rule from a sourced knowledge base | `money.py`, `cob/engine.py`, `data/plans/`, `data/knowledge/`, `validation/claims.py` | Dashboard **Claim calculations** (step tables with clause ids), **Assumptions**; `tests/cob/` |
| **Aesthetics of outputs (20%)** | No-build SPA with a household-first summary and next steps, plus five audit views; Sankey; A4 print-styled letters; Indian digit grouping (₹4,50,000) in every output; spoken amounts in Indian words (lakh, thousand) | `web/static/`, `letters/letter.html.j2`, `briefing/words.py` | [Screenshots](#outputs) |

Module paths in the Code column are relative to `src/duco/`.

## Architecture

The pipeline is a LangGraph `StateGraph` in
[`src/duco/pipeline/graph.py`](src/duco/pipeline/graph.py). The compiled topology is exported to
[`docs/agent_graph.mmd`](docs/agent_graph.mmd) by `export_mermaid()`.

```mermaid
flowchart TD
  S(["START"]) --> start_services["start_services"] --> load_household["load_household"] --> intake["intake"]
  intake -- "documents" --> validate{"validate"}
  intake -- "no documents" --> finalize["finalize"]
  validate -- "blockers, budget left" --> reextract["reextract"] --> validate
  validate -- "blockers that need the user" --> human_review["human_review"] --> build_claims["build_claims"]
  validate -- "no blockers" --> build_claims
  build_claims -- "Send per plan" --> fetch_plans["fetch_plans x2"] --> preauth_check["preauth_check"] --> cob["cob"]
  build_claims -- "no claims" --> finalize
  cob -- "COB result" --> outputs["outputs: letters and briefing in parallel"] --> finalize
  cob -- "no result" --> finalize
  finalize --> E(["END"])
```

| Node | Responsibility |
|---|---|
| `start_services` | Boot (or reuse) the two mock insurer APIs on `:8101` and `:8102` with the chosen fault profile |
| `load_household` | Household, coverages and year-to-date accumulators from the insurer APIs; `household.yaml` fallback |
| `intake` | Route each page, extract with Claude vision, cross-check with the text layer or RapidOCR, re-read disputed regions |
| `validate` | Reconciliation checks; may call a `reread` tool on a specific page region |
| `reextract` | Re-extract whole documents implicated by open blockers (at most `max_reextract_attempts = 2` rounds) |
| `human_review` | Turn blockers into precise questions, or record the user's answers as `user` evidence |
| `build_claims` | Code service lines and diagnoses from the knowledge base into `Claim`s |
| `fetch_plans` | Fanned out with LangGraph `Send`, one branch per plan: Schedule of Benefits from that insurer |
| `preauth_check` | Pre-auth requirements per CPT from each insurer, with plan-schedule fallback |
| `cob` | Adjudicate every claim-order combination, pick the recommendation, build cost flows |
| `outputs` | Letters and briefing run concurrently in a two-thread pool and join before `finalize` |
| `finalize` | Merge gateway issues, compute status, write `run.json` |

- **Bounded loops.** The validate ⇄ reextract loop and the per-value crop re-read in intake each
  stop at 2 rounds; verifier regeneration stops at 2 (`src/duco/config.py`).
- **Human in the loop.** `duco run` is non-interactive: unresolved questions go to
  `pending_questions.json` and the run continues with the affected values flagged. Calling
  `run_pipeline(interactive=True)` compiles the graph with `interrupt_before=["human_review"]`;
  `run_pipeline(resume=run_id, answers={issue_id: answer})` resumes with the answer recorded as
  evidence (`test_interactive_pauses_at_human_review_and_resumes_with_answer`).
- **Checkpoint and resume.** A `SqliteSaver` checkpoints state after every node. After a crash,
  `duco run --resume RUN_ID` continues from the last completed node, restores the evidence ledger,
  and keeps the trace sequence contiguous.
- **Empty paths.** No documents, no claims or no COB result route straight to `finalize`, so every
  run writes a labelled `RunResult`.

Design depth (stages, evidence model, COB method, agentic behaviours) is in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Reliability and fault tolerance

Every node runs inside a wrapper that turns expected failures into a labelled degradation instead
of a crash. Insurer calls go through `InsurerGateway` (`src/duco/insurers/client.py`): Pydantic
validation of every response, tenacity retries (4 attempts, exponential backoff with jitter,
`Retry-After` honoured up to 30 s), a per-insurer circuit breaker, and a last-known-good cache.

| Failure | Fallback | Visible as | Test |
|---|---|---|---|
| Insurer 429 | Retry, waiting `max(Retry-After, backoff)` | `retry` | `test_retry_after_is_honoured` |
| Insurer 503 | Retry with backoff | `retry` | `test_demo_profile_retries_through_all_faults` |
| Malformed or schema-invalid JSON | Rejected, never passed on; retried | `validation_fail`, `retry` | `test_malformed_and_schema_invalid_bodies_are_rejected_then_retried` |
| Timeout (4 s read, 2 s connect) | Retried | `retry` | `test_timeouts_are_retried` |
| 3 consecutive failures | Breaker opens; half-open probe after 2 s | `circuit_open`, `circuit_close` | `test_breaker_opens_after_three_failures_and_half_opens` |
| Insurer down | Last-known-good cache labelled stale plus an `Issue`; with no cache, the node falls back to `data/plans/*.yaml` | `degraded`, `fallback`, `RunResult.degradations` | `test_stale_cache_fallback_and_submit_refuses`, `test_gateway_missing_falls_back_to_local_plan_files` |
| Pre-auth when data is stale | Never submitted on cached data; letter kept as `draft_not_submitted` | `decision`, `fallback`, letter status | `test_submit_preauth_never_uses_cache_when_insurer_down`, `test_insurer_down_keeps_draft` |
| Duplicate submission | `Idempotency-Key` = SHA-256 of plan, member, sorted CPTs and date of service; the server replays the original reference, and returns 409 if the key is reused with a different payload | Same `reference_id` | `test_idempotent_preauth_returns_same_reference` |
| Claude unavailable (no key, connection or auth error) | Intake runs OCR and regex only, values marked `needs_confirmation`; letters use verbatim whitelisted findings; briefing uses the deterministic template | `degraded` | `test_degraded_path_uses_ocr_and_regex`, `test_llm_unavailable_degrades_to_verbatim_findings` |
| Model refusal | Server-side refusal fallback (`fallbacks: "default"`) retries on the fallback model in the same request; a final refusal degrades as above | `llm_call` with `fallback` flag | `src/duco/llm.py` |
| Sarvam TTS failure or no key | Text-only briefing | Briefing status `text_only` | `test_tts_failure_gives_text_only`, `test_no_sarvam_key_text_only` |
| Translation changes or breaks a placeholder | Sarvam translate, then Claude, then the English script | `validation_fail`, `degraded` | `test_translation_losing_placeholders_falls_back` |
| Verifier failure | Letters: regenerate with the unsupported items named (at most 2), then drop failing sentences, else `blocked` and not submitted. Briefing: LLM script falls back to the template, else `blocked` | `verifier_fail` | `test_wrong_amount_regenerates_then_passes`, `test_wrong_amount_persisting_is_dropped`, `test_verifier_failure_blocks` |
| No Chrome or Chromium | HTML letters only | `degraded` | `src/duco/letters/__init__.py` |
| Crash mid-run | Resume from the SQLite checkpoint | Trace continues at the failed node | `test_crash_then_resume_continues_from_checkpoint` |

Fault profiles: `off` injects nothing; `demo` fires each of three faults once (503 on Plan B's
schedule, 429 with `Retry-After: 1` on Insurer1 pre-auth rules, a truncated body on Insurer1
accumulators); `chaos` injects 503, 429, malformed bodies or latency up to 6 s on 30% of requests,
from a seeded RNG (`test_chaos_profile_never_leaks_bad_data`).

## No misinformation by design

- **Evidence ledger and Assumptions Register** (`src/duco/evidence.py`). Every extracted value,
  claim line and adjudication step carries `evidence_ids` pointing at ledger items of kind
  `document`, `api`, `rule`, `regulation`, `calculation`, `assumption` or `user`, with source,
  page, verbatim quote, bounding box, method and confidence. Anything relied on without evidence is an `Assumption` with an id (`A-COB-ORDER`,
  `A-DED-CREDIT`, `A-HH-FALLBACK`, ...) shown on the dashboard's **Assumptions** view.
- **Quote grounding and OCR cross-check** (`src/duco/intake/grounding.py`). Claude must return
  the shortest verbatim quote for each value. On text-layer pages the quote must appear in the
  text layer. On image pages the quote's digit runs must appear among RapidOCR's tokens, and a
  same-length near miss inside the quoted bounding box counts as a conflict. Agreement gives
  `verified`, one reader gives `single_source`, and a conflict triggers a crop-and-zoom re-read.
  A conflict the re-reads cannot settle becomes `needs_confirmation` and a question for the user.
  Hand corrections keep both values (printed ₹32,700, final ₹30,000), and negated findings
  ("No fracture") are never coded.
- **Codes only from a verified knowledge base** (`data/knowledge/`). The coding stage never asks
  the model for a code. All 30 sourced entries (21 CPT / ICD-10-CM / WHO ICD-10 codes, 3 NCCI pair
  findings, the 8-minute timed-unit rule, 5 regulations) are `verified: true`, each with a URL on
  cms.gov, cdc.gov, who.int, irdai.gov.in or naic.org and a short excerpt. An unverified or unmapped
  code would surface as `CODE_UNVERIFIED` or `CODE_UNMAPPED`, never as a guess. CPT descriptors are
  paraphrased because AMA text is copyrighted.
- **Claim verifier on every letter and briefing** (`src/duco/verify.py`). It extracts every amount,
  code, date, percentage, name and member id from the generated text and fails on any that is not
  in the run's fact set. Amounts match in any written form: ₹, Rs, INR, Indian grouping, and words
  such as "four lakh fifty thousand".
- **Briefing numbers are filled by code.** The model writes a script with `{{PLACEHOLDER}}` slots
  only; a guard rejects any digit, number word, month or weekday outside a placeholder. Code fills
  amounts in display form or as spoken Indian words, and translations must keep every placeholder.
- **Abstention.** The unpaid physiotherapy bill is raised as `BILL_UNPAID`, and the handwritten
  "brace ₹8,500 extra" is reported as a non-claimable expected cost, never added to the pre-auth.

## COB math

The engine (`src/duco/cob/engine.py`) is pure Python over integer paise (`src/duco/money.py`,
half-up rounding, Indian formatting). Plan parameters and clause texts are data in
`data/plans/plan_a.yaml` and `plan_b.yaml`; every `AdjudicationStep` records its formula, inputs,
result and clause ids such as `plan_a.sob.6.2`.

- **Chronological accumulators.** Claims run in date-of-service order (Priya's November
  physiotherapy before Aarav's 15 December surgery), updating deductible, OOP, visit, physio and
  floater accumulators in between.
- **Order of benefits.** Policyholder plan first, dependent-spouse plan second (`A-COB-ORDER`,
  NAIC Model 120 §6.D(1)(a)). Secondary pays `min(normal liability, remaining balance)`.
- **Cross-plan deductible credit** on Plan A (`plan_a.sob.6.2`); none on Plan B (`plan_b.sob.6.3`).
  This is a deliberate choice in our mock plans, made to showcase the rule, and it is why the standard
  order costs ₹4,200 and Plan-B-first costs ₹0. Flipping Plan B to credit the deductible gives
  ₹20,000 − ₹6,000 = ₹14,000, normal liability ₹14,400, payment min(14,400, 13,200) = ₹13,200 and
  ₹0 for Priya under every order (`tests/cob/test_deductible_credit_sensitivity.py`).
- **Q4 carryover.** Plan A deductible met in October to December is reported as a `CarryoverNote`.
- **Limits.** OOP cap, physio visit and benefit limits, bundled 97010 under Plan A, family floater.
- **Scenario optimiser.** All 2^n claim orders are simulated; lowest household out-of-pocket wins,
  ties broken by the most family floater remaining. Invariants (payments plus member share equal
  billed, secondary never exceeds the balance, nothing negative) are checked on every claim.

| Step (S1, standard order) | Priya PT, Plan A → Plan B | Aarav ACL, Plan B → Plan A |
|---|---|---|
| Billed | ₹30,000 | ₹4,50,000 |
| Primary eligible | ₹27,000 (97010 bundled, `plan_a.sob.7.3`) | ₹4,50,000 |
| Primary deductible applied | ₹6,000 (₹4,000 already met) | ₹20,000 |
| Primary pays | 80% × ₹21,000 = **₹16,800** | 90% × ₹4,30,000 = **₹3,87,000** |
| Balance after primary | ₹13,200 | ₹63,000 |
| Secondary deductible | ₹20,000, no credit (`plan_b.sob.6.3`) | ₹10,000 credited, ₹0 applied (`plan_a.sob.6.2`) |
| Secondary normal liability | 90% × ₹10,000 = ₹9,000 | ₹3,90,000 (OOP cap ₹60,000, `plan_a.sob.4.3`) |
| Secondary pays | min(9,000, 13,200) = **₹9,000** | min(3,90,000, 63,000) = **₹63,000** |
| **Member pays** | **₹4,200** | **₹0** |

In S2, Priya claims Plan B first: Plan B pays ₹9,000, Plan A credits ₹6,000 of deductible, its
normal liability is ₹21,600, and it pays min(21,600, 21,000) = ₹21,000, so Priya pays ₹0. S4 also
reaches ₹0 but leaves only ₹89,000 of the floater, so S2 wins the tie-break. The full hand
calculation, accumulators and Q4 carryover (Priya ₹6,000, Aarav ₹10,000) are in
[docs/golden_scenario.md](docs/golden_scenario.md), and `tests/cob/test_golden.py` asserts every
number in paise.

## Outputs

**Pre-authorisation letters** (`src/duco/letters/`). One letter per insurer for each claim that
needs pre-auth, so the golden run produces two, both for Aarav's surgery (CPT 29888 and 29881).
Template facts (member ids, codes, amounts, COB role) are filled by code. Claude writes only the
clinical summary, medical necessity and conservative-management narrative, and each sentence must
cite ids from an evidence whitelist; sentences citing anything else are rejected. Letters pass
the verifier, are printed to A4 PDF with Playwright, and are submitted with an idempotency key.

**Audio briefing** (`src/duco/briefing/`). A plain-language summary of who pays what, synthesised
with Sarvam AI `bulbul:v3` in `en-IN` and `hi-IN`, chunked and stitched into WAV files. The Hindi
script is translated with `sarvam-translate:v1`, falling back to Claude if the translation changes
or breaks a placeholder. In the run above Sarvam's output was rejected ("placeholders changed in
translation") and Claude's translation was kept; the audio is Sarvam TTS in both languages.

**Dashboard** (`duco serve`). FastAPI backend with live trace streaming over SSE and a no-build
SPA (plain HTML, CSS and ES modules), organised household-first:

- **Your summary**: what the family pays, a numbered *What to do next* list built from the run
  (claim order, receipts, pre-approval deadlines with letter references, costs outside the claim),
  and a side-by-side comparison of the standard and recommended claim orders from the same run, with
  one next step: tell both insurers which policy to claim first. There is no mode to switch.
- **Letters to insurers** and **Listen to the briefing** (English and Hindi, with transcript).
- **How we worked this out**, one click away for reviewers: Where the money goes (Sankey), Claim
  calculations (step tables with clause ids and the 2^n scenario table), Documents & evidence
  (the source documents with every PDF page, extracted values, confidence and quotes), Agent
  activity (the full trace) and Assumptions.

With no runs yet it shows the bundled golden run from `examples/golden-run/`. The UX review behind this layout, with before and
after screenshots, is in [docs/ux-review.md](docs/ux-review.md).

| Where the money goes | Letters to insurers |
|---|---|
| ![Cost flow](docs/screenshots/flow.png) | ![Letters](docs/screenshots/letters.png) |

| Documents & evidence | Agent activity |
|---|---|
| ![Documents](docs/screenshots/documents.png) | ![Agent activity](docs/screenshots/trace.png) |

The screenshots come from a separate standard-COB run, so run ids and event counts differ from the
CLI output above; the amounts are identical.

## Testing

```bash
uv run pytest            # 217 passed, 6 skipped (the live tests), about 30 s, no API keys needed
uv run pytest -m live    # live extraction against ground truth; calls the Claude API
```

| Suite | What it proves |
|---|---|
| Golden (`tests/cob/test_golden.py`) | Every number in `golden_scenario.md` in paise: steps, payments, accumulators, carryover, the S1 to S4 ranking, IRDAI mode returning S2 |
| Hypothesis invariants (`tests/cob/test_properties.py`) | 150 generated cases (random plans, accumulators, 1 to 3 claims, either mode): payments plus member share equal billed, nothing negative, secondary within its normal liability, 2^n scenarios with exactly one recommended at the minimum OOP, Sankey flows balance |
| COB rules (`tests/cob/test_rules.py`) | Visit proration, physio limit, OOP cap shifting, floater cap, Q4 labels |
| Fault injection (`tests/insurers/`, `tests/pipeline/`, `tests/briefing/`, `tests/letters/`) | The tests named in the degradation matrix above, against in-process mock insurers and stubbed Claude and Sarvam |
| Verifier (`tests/letters/test_verify.py`) | Unsupported amounts, codes and dates are caught in any written form |
| Validation and coding (`tests/validation/`) | Checks fire on seeded defects; coding against the real knowledge base |
| Knowledge (`tests/knowledge/`) | Every entry sourced, excerpts short, every ground-truth code present |
| Live extraction (`tests/intake/test_intake_live.py`) | Field-level comparison with `data/ground_truth/inputs_ground_truth.json`: struck-out total, corrected session counts, cancelled date, negated findings, the handwritten page, the decoy brace amount |

The live tests rewrite the fixtures in `tests/intake/fixtures/` with the fresh extraction.

## Repository layout

```text
src/duco/
  cli.py            duco run / duco serve
  config.py         settings from .env
  contracts.py      Pydantic contracts between stages; money always in paise
  money.py          integer-paise arithmetic and Indian formatting
  evidence.py       evidence ledger and Assumptions Register
  trace.py          trace recorder
  llm.py            Anthropic SDK wrapper: structured outputs, refusal fallback, llm_call events
  verify.py         claim verifier
  context.py        OutputContext shared by letters and briefing
  pipeline/         LangGraph graph, run_pipeline, checkpoint and resume
  intake/           type sniffing, page routing, OpenCV, RapidOCR, Claude vision, grounding, re-read
  validation/       reconciliation checks and clinical coding into claims
  knowledge/        loader and description-to-code mapping for data/knowledge
  insurers/         mock Insurer1/Insurer2 FastAPI servers and the resilient gateway
  cob/              COB engine, scenario optimiser, cost flows
  letters/          pre-auth letter template, narrative, PDF, submission
  briefing/         fact table, placeholder scripts, Indian number words, Sarvam client
  web/              dashboard API and static SPA
data/
  inputs/           the four synthetic input documents
  plans/            mock Schedules of Benefits and household accumulators
  knowledge/        codes, NCCI pairs, timed-unit rule, regulations, each with URL and verified flag
  ground_truth/     expected extraction for scoring intake
tools/mock_inputs/  seeded generator for the synthetic inputs
docs/               ARCHITECTURE.md, golden_scenario.md, agent_graph.mmd, screenshots
tests/              one package per source package
```

The inputs are generated deterministically (seed 2026) by `tools/mock_inputs`; see
[tools/mock_inputs/README.md](tools/mock_inputs/README.md) for what makes each document hard.

```bash
uv sync --group mockgen
uv run --group mockgen python -m tools.mock_inputs.generate
```

## Engineering process

- Built through twelve branches (`feature/*` plus `docs/architecture`) merged as pull requests #1
  to #12: mock inputs, walking skeleton, architecture docs, mock insurer APIs, evidence pack,
  COB logic, pre-auth letters, orchestrator, multi-modal outputs, intake agent, validation loop,
  dashboard.
- The walking skeleton fixed the Pydantic contracts, settings, ledger, trace and stage stubs first.
  The remaining branches were then developed in parallel against those contracts.
- Semantic commit messages throughout (`feat`, `fix`, `test`, `docs`, `refactor`, `build`, `chore`).
- The branch-by-branch map is in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#10-repository-and-branch-map).

## Known limitations

- **Mock world.** Plans, household, accumulators and insurer APIs are synthetic. Pre-auth
  submission goes to the local mock servers only.
- **Hindi wording.** Numbers are always correct because code fills them, but the translated
  grammar around the filled slots can slip, particularly when Sarvam's translation is the one
  kept. Hindi fluency is not independently evaluated.
- **Re-read loop coverage.** The validate ⇄ reextract loop, the human-review interrupt and the
  conflict-driven crop re-read are exercised only by offline tests with stubbed readers; the live
  suite calls `reread_region` directly on two regions. In the recorded live run the readers
  agreed, so none of the loop paths fired.
- **Coding systems.** Claims use CPT and ICD-10-CM, as the inputs do. Indian insurers commonly use
  WHO ICD-10; the knowledge base and ground truth carry both.
- **Regulation scope.** IRDAI para 18(a) makes the chosen insurer primary but does not define
  US-style secondary payment; the secondary arithmetic follows the plans' own (mock) COB clauses.
- **COB scope.** Room-rent caps and proportionate deduction are not modelled; Q4 carryover is
  reported, not applied to 2027 claims.
- **Claude API errors.** The SDK retries 429 and 5xx itself; a persistent one after those retries
  fails the node (resumable) instead of degrading cleanly.
- **Verifier scope.** It checks pattern-extractable facts; qualitative statements are limited to
  the evidence-whitelisted narrative, not checked semantically.

## Deploy (Railway)

The repository ships a `Dockerfile` and `railway.json`. The image installs the locked dependencies
with uv, adds Playwright Chromium for the PDF letters, and starts `duco serve` on the host's `$PORT`.

1. In Railway: **New project → Deploy from GitHub repo**, then pick this repository. Railway reads
   `railway.json` and builds the Dockerfile.
2. Under **Variables**, set `CLAUDE_API`, `SARVAM_API` and `DUCO_PASSWORD`. Without a password the
   dashboard is open to anyone with the link, and every run spends your API credits.
3. Optional: add a volume mounted at `/app/out` so runs survive redeploys.
4. Under **Settings → Networking**, generate a domain.

Only one analysis runs at a time; a second request gets `409` until the first finishes. The health
check uses `/healthz`.

## Configuration reference

Settings live in `src/duco/config.py` and are read from `.env` at the repository root.

| Variable | Default | Purpose |
|---|---|---|
| `CLAUDE_API` (or `ANTHROPIC_API_KEY`) | none | Claude API key. Without it intake runs OCR-only and letters and briefing use deterministic text |
| `SARVAM_API` (or `SARVAM_API_KEY`) | none | Sarvam AI key for TTS and translation. Without it briefings are text only |
| `DUCO_FAULT_PROFILE` | `demo` | Mock insurer fault profile: `off`, `demo`, `chaos` (overridden by `--fault-profile`) |
| `DUCO_INSURER1_URL` | `http://127.0.0.1:8101` | Insurer1 (Plan A) mock API |
| `DUCO_INSURER2_URL` | `http://127.0.0.1:8102` | Insurer2 (Plan B) mock API |
| `DUCO_PASSWORD` | none | When set, the dashboard asks for HTTP Basic auth (any username, this password). `/healthz` stays open |
| `PORT` | `8000` | Default port for `duco serve` (set by Railway and similar hosts) |

Fixed in code: model `claude-opus-5-5`, `max_reextract_attempts = 2`, `max_verifier_attempts = 2`,
runs under `out/runs/`, insurer cache under `out/.cache/insurers/`.

All people, organisations, plans and documents in this repository are fictional.
