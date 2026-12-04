# DuCO-Agent architecture

DuCO-Agent takes a household's raw medical paperwork (a scanned invoice, a PDF with a handwritten
page, a phone photo, a free-text question) and produces Coordination-of-Benefits (COB) results,
pre-authorisation letters, an audio briefing and a dashboard. Every number in those outputs can be
traced back to its source.

This document covers the design. For the hand-computed acceptance numbers, see
[`golden_scenario.md`](golden_scenario.md).

## 1. Principles

1. **The LLM only perceives and writes.** Claude reads documents and drafts prose. Decisions such
   as COB order, eligibility, coding and pre-auth need, and all arithmetic, are done by
   deterministic, tested Python.
2. **Nothing reaches an output without support.** Every number, code, date or rule in an output
   traces to an evidence item or to an Assumptions Register entry. An evidence item is a document
   page and quote, a mock API response, a plan clause, a regulation with its URL, or a calculation
   trace. A fact with no support is not emitted, and the output shows "needs confirmation" in its
   place.
3. **Failures degrade gracefully and visibly.** Every fault has a defined fallback, and the
   fallback shows up in `RunResult.degradations`, in the trace and on the dashboard. Nothing is
   silently invented or silently dropped.
4. **Contracts first.** Stages talk only through the Pydantic models in `src/duco/contracts.py`.
   Money is always integer paise (`src/duco/money.py`, half-up rounding to the paisa), never a
   float.

## 2. System overview

```mermaid
flowchart LR
  subgraph IN["Inputs: data/inputs"]
    I1["priya_pt_invoice.png"]
    I2["aarav_mri_report.pdf"]
    I3["surgeon_estimate.jpg"]
    I4["user_query.txt"]
  end

  subgraph PERCEIVE["Perception (LLM)"]
    R["Intake router: per page, text layer or image"]
    X["Extraction: Claude vision + RapidOCR"]
  end

  subgraph DECIDE["Deterministic core (Python)"]
    V["Validation loop"]
    C["Clinical coding"]
    COB["COB engine + scenario optimiser"]
  end

  subgraph INS["Mock insurer APIs (FastAPI)"]
    A1["Insurer1 :8101"]
    A2["Insurer2 :8102"]
  end
  GW["InsurerGateway: retry, breaker, stale cache, idempotency"]

  subgraph OUT["Outputs"]
    L["Pre-auth letters"]
    B["Audio briefing: Sarvam AI, en-IN / hi-IN"]
    S["Sankey cost flow"]
    D["Dashboard"]
  end
  VER["Claim verifier"]

  KB[("data/knowledge: verified codes and regulations")]
  LED[("Evidence ledger + Assumptions Register")]
  TR[("trace.jsonl + SQLite checkpoints")]

  IN --> R --> X --> V
  V -- "re-read region" --> X
  V --> C --> COB
  KB --> C
  A1 <--> GW
  A2 <--> GW
  GW --> COB
  GW --> L
  COB --> L & B & S
  L --> VER
  B --> VER
  VER --> D
  S --> D
  X -.-> LED
  GW -.-> LED
  COB -.-> LED
  LED -.-> VER
  TR -.-> D
```

## 3. Orchestration: LangGraph state graph

The pipeline (`src/duco/pipeline/graph.py`) is a LangGraph `StateGraph` with a SQLite
checkpointer. Every loop has a bound, and every node writes `node_start` and `node_end` trace
events. `export_mermaid()` renders the compiled graph.

```mermaid
flowchart TD
  START(["START"]) --> start_services
  start_services["start_services: boot mock insurers"] --> load_household
  load_household["load_household: coverages + accumulators"] --> intake
  intake["intake: route pages, extract"] -- "documents" --> validate
  intake -- "no documents" --> finalize
  validate{"validate"}
  validate -- "blockers, re-read budget left" --> reextract
  reextract["reextract: crop-and-zoom re-read"] --> validate
  validate -- "blockers that need the user" --> human_review
  human_review["human_review: interrupt, ask the user"] --> build_claims
  validate -- "no blockers" --> build_claims
  build_claims["build_claims: coding from knowledge base"] -- "fan-out per plan" --> fetch_plan
  build_claims -- "no claims" --> finalize
  fetch_plan["fetch_plan: Schedule of Benefits"] --> preauth_check
  preauth_check["preauth_check: requirements per CPT"] --> cob
  cob["cob: adjudicate + scenarios"] -- "COB result" --> outputs
  cob -- "no result" --> finalize
  subgraph outputs["outputs: letters and briefing in parallel"]
    letters["letters: draft, verify, submit"]
    briefing["briefing: script, verify, TTS"]
  end
  outputs --> finalize
  finalize["finalize: run.json, artifacts"] --> DONE(["END"])
```

- **Bounded loops.** The `validate` and `reextract` loop runs at most `max_reextract_attempts = 2`
  rounds. Verifier regeneration runs at most `max_verifier_attempts = 2` times per output. Both
  bounds are set in `src/duco/config.py`.
- **Human review.** In interactive mode the graph is compiled with
  `interrupt_before=["human_review"]`. It pauses there with the exact question from
  `Issue.question`. The user's answer is recorded as `user` evidence, and the issue is marked
  resolved. In non-interactive runs, the questions are recorded as `pending_questions` and the run
  continues with the affected values flagged.
- **Parallel work.** `fetch_plan` fans out one branch per plan with LangGraph `Send`. The
  `outputs` node runs `letters` and `briefing` concurrently, and both join at `finalize`.
- **Empty paths.** If a stage produces nothing (no documents, no claims, no COB result), the
  graph goes straight to `finalize`, so the run still writes a partial, labelled `RunResult`.
- **Checkpointing and resume.** The checkpointer saves state after every node. If the process
  crashes, re-running with the same `run_id` resumes from the last completed node rather than from
  scratch.
- **Artifacts.** Each run writes `out/runs/<run_id>/run.json` (a `RunResult`), `trace.jsonl` and
  its artifacts. `out/runs/latest` points to the most recent run.

## 4. Stages

| Stage (module) | Responsibility | Inputs | Outputs | Failure modes | Fallback |
|---|---|---|---|---|---|
| Intake router (`intake`) | Classify each page: use the text layer if it has one, otherwise treat it as an image | Files in `data/inputs` | `PageInfo` per page | Page has an empty or garbage text layer | Treat the page as an image |
| Extraction (`intake`) | Claude vision reads fields, line items, findings (with negation), handwriting. RapidOCR gives a second opinion | Page text or image | `ExtractedDocument` with per-value `evidence_ids` and `status` | Claude unavailable; the two readers disagree; malformed JSON | OCR-only extraction; crop-and-zoom re-read (at most 2); schema-validated retry |
| Validation loop (`validation.reconcile`) | Checks arithmetic (lines sum to the total, units × rate), cross-document consistency (names, IDs, laterality), chronology (dates of service, estimate validity), negation | `ExtractedDocument`s | Reconciled documents + `Issue`s | Check fails | Targeted re-extraction, then a human question |
| Clinical coding (`validation.build_claims`) | Map descriptions to CPT / ICD-10-CM codes, only from the knowledge base; timed-unit rules; bundling flags | Documents, `Household`, `Knowledge` | `Claim`s with `ServiceLine`s | Code not in the knowledge base or not verified | Line flagged; code shown as "needs confirmation" |
| Insurer tools (`insurers`) | Fetch plans, household and accumulators, pre-auth rules; submit pre-auth | Plan id, claim, CPTs | `PlanSchedule`, `Household`, `PreAuthRequirement`, `PreAuthSubmission` | 429/503, timeouts, outage, duplicate submit | Backoff honouring Retry-After; circuit breaker; stale cache, labelled as stale; idempotency key |
| COB engine (`cob`) | Adjudicate claims in date-of-service order; run the scenario optimiser | Claims, household, plans | `COBResult`, `CostFlow`s | Invariant violation | Recorded per claim in `ClaimCOBResult.invariants`; failing claims are flagged, not presented as final |
| Pre-auth letters (`letters`) | Narrative restricted to whitelisted evidence; facts filled in from `OutputContext`; submit via the gateway | `OutputContext`, gateway | `PreAuthLetter` (HTML/PDF) | Verifier failure; insurer down | Regenerate, then block; `draft_not_submitted` |
| Audio briefing (`briefing`) | Model writes the script structure; code fills every number; Sarvam TTS in en-IN and hi-IN | `OutputContext` | `Briefing` + audio | TTS failure; verifier failure | `text_only`; regenerate, then block |
| Claim verifier (`verify`) | Extract every amount, code, date, percentage and name from output text; check each against the fact set | Output text, `FactSet` | `VerificationReport` | Unsupported claim | Regenerate (at most 2), then drop the claim |
| Dashboard (`web`) | Show run results, evidence drill-down, Sankey, trace, audio | `run.json`, `trace.jsonl` | FastAPI + static SPA | No run yet | Start a run via `POST /api/runs` |

## 5. Evidence and anti-misinformation design

**Evidence ledger** (`src/duco/evidence.py`). One ledger per run, with append-only ids
(`ev-0001`, and so on). Each `Evidence` item has a `kind` (`document`, `api`, `rule`,
`regulation`, `calculation`, `assumption`, `user`), a `source`, and, where they apply, the `page`,
an exact `quote`, a normalised `bbox`, the extraction `method` (`pdf-text`,
`vision:claude-opus-5-5`, `ocr:rapidocr`), a `confidence` and a `url`.

**Assumptions Register.** Anything the run relies on that no evidence item supports is registered
as an `Assumption` (`mock_data`, `definition`, `coding`, `process`, `regulatory`). The COB
definitions are the register entries in
[`golden_scenario.md`](golden_scenario.md#definitions-assumptions-register), for example
`A-COB-ORDER`, `A-DED-CREDIT` and `A-OOP`. The register is written to `RunResult.assumptions`,
so the dashboard can show it alongside the results.

**Grounding checks at extraction.** Each `ExtractedValue` carries a `status`:

| Status | Meaning | Allowed in outputs? |
|---|---|---|
| `verified` | Two independent readers agree (text layer, Claude vision, RapidOCR), or a re-read confirmed the value | Yes |
| `single_source` | Only one reader produced the value, and validation found no contradiction | Yes, with its evidence shown |
| `conflict` | The readers disagree and the re-reads did not resolve it | No. It becomes a human question |
| `needs_confirmation` | Unreadable, missing, or failed validation | No. Shown as "needs confirmation" |

Hand corrections are first-class: `corrected_by_hand`, `amount_printed_paise` and
`amount_final_paise` keep both values. For example, the struck-out ₹32,700 total on the invoice
was corrected by hand to ₹30,000. Negated findings ("No fracture") keep `negated=True` and are
never coded as diagnoses.

**Knowledge base** (`data/knowledge/`, loaded by `duco.knowledge.load()`). Every CPT and
ICD-10-CM code, NCCI pair, timed-unit rule and regulation has a `url`, a short `excerpt` and a
`verified` flag. The coding stage only emits codes that are in the knowledge base. An entry with
`verified: false` reaches outputs only as "needs confirmation". CPT descriptors are paraphrased,
because AMA descriptor text is copyrighted. The table below shows verification status at the time
of writing. `data/knowledge/` is the source of truth.

| Item | Status | Source |
|---|---|---|
| IRDAI Master Circular on Health Insurance Business, 29 May 2024 (IRDAI/HLT/CIR/PRO/84/5/2024), Chapter I para 18(a)–(b): the policyholder chooses the policy to claim under, and that insurer is primary | Verified | irdai.gov.in |
| ICD-10-CM S83.511A, S83.231A, S83.411A, S80.01XA, M54.50 | Verified (FY2027 code file) | cdc.gov |
| CPT 97161, 97110, 97010, 29881, 29888 | Verified (descriptors paraphrased) | cms.gov |
| CPT 97010 bundled: Medicare status B; "never paid separately" | Verified | cms.gov (MCD A56566, RVU file) |
| 8-minute rule: 97110 at 38–52 minutes is 3 units | Verified | cms.gov, Claims Processing Manual ch. 5 §20.2 |
| NCCI 29888 + 29881 | Verified: no PTP edit in either column order | cms.gov PTP files, 2026 Q4 and 2027 Q1 |
| NAIC Model 120 order-of-benefit rule (non-dependent before dependent) | Verified | naic.org |

26 of the 27 knowledge entries are `verified: true`.

**Claim verifier** (`src/duco/verify.py`). `FactSet.from_context(ctx)` collects every amount,
code, date, percentage and name that the `OutputContext` supports. `verify_text` extracts the
same kinds of facts from generated text and fails on any it cannot match. Amounts are matched in
every written form: ₹, Rs and INR prefixes, Indian digit grouping, and words such as "four lakh
fifty thousand". The verifier runs on every letter and every briefing script. On failure the
output is regenerated with the unsupported items named, at most twice. If it still fails, the
offending claim is dropped, or the output is marked `blocked`.

**Abstention.** When support is missing, the system says so rather than guessing. Examples: an
unverified code is shown as "needs confirmation"; the unpaid physiotherapy bill (an Indian
reimbursement claim normally needs a paid receipt) is raised as an `Issue` with a question; the
handwritten ₹8,500 brace is reported as an expected cost that is not claimable, never added to
the pre-auth amount.

## 6. COB method

The engine (`src/duco/cob`) is pure Python over integer paise, and the rules are data. Plan
parameters and clause texts live in `data/plans/plan_a.yaml` and `data/plans/plan_b.yaml`, and
each adjudication step cites clause ids such as `plan_a.sob.6.2`. The definitions used below are
the Assumptions Register entries in
[`golden_scenario.md`](golden_scenario.md#definitions-assumptions-register).

1. **Chronological accumulators.** Claims are processed in date-of-service order, so Priya's
   physiotherapy (November) runs before Aarav's surgery (15 December). Each plan's deductible,
   out-of-pocket (OOP), visit, physio benefit and floater accumulators are updated before the next
   claim is processed.
2. **Order of benefits** (`A-COB-ORDER`, `plan_*.sob.10.1`). The plan that covers the patient as
   the policyholder is primary; the plan that covers them as a dependent spouse is secondary.
3. **Primary adjudication.** For each line, bundled codes are not eligible (97010 under Plan A).
   Then the engine applies the remaining deductible, splits coinsurance, applies the OOP cap
   (`A-OOP`), applies physio benefit and visit limits (`A-LIMITS`), and caps at the sum insured or
   family floater.
4. **Secondary adjudication** (`A-COB-STANDARD`). The engine computes the secondary plan's normal
   liability, which is what it would pay as primary. If the plan credits the primary's deductible
   (`A-DED-CREDIT`), it applies that credit first. The secondary then pays
   `min(normal liability, remaining allowable balance)`. Accumulators follow `A-SECONDARY-ACC`.
5. **Q4 carryover** (`A-DED-ROLLOVER`). On Plan A, deductible satisfied in October to December
   (credited deductible included) is reported as a `CarryoverNote` for the next plan year.
6. **Trace and invariants.** Every step becomes an `AdjudicationStep` (label, formula, inputs,
   result in paise, `rule_refs`) and a `calculation` evidence item. Invariants are checked on
   every claim: the plans' payments plus the member's share equal the amount billed, the secondary
   never pays more than the remaining balance, and no amount is negative.
7. **Scenario optimiser** (IRDAI mode). Under the IRDAI circular, the policyholder may choose
   which policy to claim under first. The optimiser re-runs the engine for every combination of
   claim orders. With two claims there are four scenarios. It picks the lowest household
   out-of-pocket, and breaks ties by the most remaining sum insured (Plan A floater first).

**Golden result.** These numbers are hand-computed in `golden_scenario.md` and asserted in paise.

| Scenario | Priya PT order | Aarav ACL order | Household pays | Plan A floater left |
|---|---|---|---|---|
| S1 standard COB | A → B | B → A | ₹4,200 | ₹4,20,200 |
| **S2 recommended (IRDAI choice)** | **B → A** | **B → A** | **₹0** | **₹4,16,000** |
| S3 | A → B | A → B | ₹4,200 | ₹93,200 |
| S4 | B → A | A → B | ₹0 | ₹89,000 |

Because the exact IRDAI clause is not yet verified, the S2 recommendation is labelled with that
status wherever it appears.

## 7. Degradation matrix

Each row has a test in the fault-injection suite (see section 9). The mock insurers' faults are
selected with `DUCO_FAULT_PROFILE` (`off`, `demo` or `chaos`).

| Failure | Detection | Fallback | Visible as |
|---|---|---|---|
| Claude API down | `LLMUnavailable` from `src/duco/llm.py` | OCR-only extraction; more fields marked `needs_confirmation` | `degraded` event; `RunResult.degradations` |
| Insurer 429 / 503 | HTTP status | Retry with backoff honouring `Retry-After`; then the circuit breaker opens | `retry`, `circuit_open`, `circuit_close` |
| Insurer down | Circuit open / connect error | Last-known-good cache labelled stale (plans fall back to the local mock SOB file); pre-auth **not** submitted; letter marked "draft — not submitted" | `fallback`; letter status `draft_not_submitted` |
| Malformed JSON | Pydantic validation failure | Rejected and retried | `retry`, `error` |
| Duplicate pre-auth | Same idempotency key | Server returns the original reference | Same `reference_id` in `PreAuthSubmission` |
| Crash mid-run | Process exit | Resume from the SQLite checkpoint | Trace continues from the last completed node |
| TTS failure | Sarvam error / timeout | Text-only briefing | Briefing status `text_only` |
| Verifier failure | `VerificationReport.passed == False` | Regenerate (at most 2), then drop the claim or block the output | `verifier_fail`, `verifier_pass` |

## 8. Agentic behaviours, and where to see them in the trace

Every event in `trace.jsonl` is a `TraceEvent` (`seq`, `ts`, `node`, `kind`, `message`, `data`).
The dashboard shows the same trace.

| Behaviour | What happens | Bound | Trace `kind` |
|---|---|---|---|
| Per-page routing | The router picks the text layer or vision for each page. MRI page 3 has no text layer and is routed to vision | none | `decision` |
| Cross-checking perception | Claude vision and RapidOCR read independently; disagreement on an amount, date or ID triggers a crop-and-zoom re-read of that region | 2 rounds | `tool_call`, `reextract` |
| Self-correction | A failed arithmetic, cross-document, chronology or negation check sends a targeted question back to extraction | 2 rounds | `validation_fail`, `reextract` |
| Human in the loop | Blockers that need the user interrupt the graph with a precise question each | Only after re-reads | `user_question`, `decision` |
| Resilient tool use | Insurer calls retry, trip the breaker, fall back to the stale cache | Retry budget + breaker | `retry`, `circuit_open`, `fallback`, `degraded` |
| Planning | The scenario optimiser compares claim orders and records why it chose one | 2^n scenarios | `decision` |
| Self-verification | Letters and briefings are checked against the fact set and regenerated on failure | 2 regenerations | `verifier_fail`, `verifier_pass` |
| Durability | The run resumes from a checkpoint after a crash | none | `node_start` resumes at the failed node |

Each LLM call is logged as `llm_call`, with the model, request id, stop reason and token usage.

## 9. Testing strategy

| Suite | What it proves | Owner branch |
|---|---|---|
| Golden test | The COB engine reproduces every number in `golden_scenario.md` exactly, in paise: per-step values, payments, member share, accumulators, carryover, scenario ranking | `feature/cob-logic` |
| Hypothesis invariants | Properties over generated claims and accumulators, such as: payments plus member share equal billed, no negative amounts, the secondary never exceeds the balance | `feature/cob-logic` |
| Fault-injection suite | One test per row of the degradation matrix, against the mock insurers (`DUCO_FAULT_PROFILE`) and stubbed Claude/Sarvam failures | `feature/mock-insurer-apis`, `feature/orchestrator` |
| Extraction eval | Field-level scoring against `data/ground_truth/inputs_ground_truth.json`, including the known hard cases: struck-out total, corrected session counts, negated findings, the handwritten page with no text layer, the decoy brace amount, Indian digit grouping | `feature/intake-agent` |
| Verifier tests | Injected unsupported facts (such as an amount in another written form) are caught | `feature/preauth-letters` |
| Validation tests | Checks fire on seeded defects in the extracted documents | `feature/validation-loop` |

The deterministic suites (golden, invariants, verifier, fault injection with stubs) are designed
to run without API keys. Run everything with `uv run pytest`.

## 10. Repository and branch map

```
src/duco/
  contracts.py   stage data contracts (Pydantic)
  money.py       integer-paise arithmetic, Indian formatting
  evidence.py    evidence ledger + assumptions register
  trace.py       trace recorder
  llm.py         Anthropic SDK wrapper (structured outputs)
  verify.py      claim verifier contract
  context.py     OutputContext for output generators
  intake/  validation/  knowledge/  insurers/  cob/  letters/  briefing/  pipeline/  web/
data/
  inputs/        the four synthetic input files
  plans/         mock Schedules of Benefits + household
  knowledge/     verified codes, NCCI pairs, regulations
  ground_truth/  expected extraction
tools/mock_inputs/  seeded generator for the inputs
docs/            this file, golden_scenario.md
```

| Branch | Delivers |
|---|---|
| `feature/mock-inputs` | Seeded generator for the synthetic invoice, MRI PDF and estimate photo, plus extraction ground truth |
| `feature/walking-skeleton` | uv project, contracts, settings, evidence ledger, trace, Claude client, stage stubs, mock plans, golden scenario, SQLite checkpointer |
| `feature/evidence-pack` | `data/knowledge/` with sourced, verified-flagged codes, NCCI pairs, timed-unit rules, regulations |
| `feature/mock-insurer-apis` | FastAPI Insurer1/Insurer2 with fault injection; resilient `InsurerGateway` |
| `feature/intake-agent` | Page router, Claude vision + RapidOCR extraction, region re-read |
| `feature/validation-loop` | Reconciliation checks, targeted re-extraction, clinical coding into `Claim`s |
| `feature/cob-logic` | COB engine, accumulators, scenario optimiser, cost flows |
| `feature/preauth-letters` | Evidence-whitelisted letters, claim verifier, idempotent submission |
| `feature/multi-modal-outputs` | Sarvam AI briefing (en-IN, hi-IN), audio and text-only fallback |
| `feature/dashboard` | FastAPI backend + SPA: results, evidence, trace, audio |
| `feature/orchestrator` | LangGraph graph, checkpoint/resume, human-review interrupt, `duco run` / `duco serve` |
| `docs/architecture` | This document, README, `.env.example` |

All changes land through feature branches and pull requests, with semantic commit messages.
Local hooks block pushes to `main`.

## 11. Known limitations

- **Mock world.** Plans, household, accumulators and insurer APIs are synthetic. Pre-auth
  "submission" goes to the mock servers only and is not a real filing.
- **Refusals.** Calls use server-side refusal fallbacks (`fallbacks: "default"`, beta
  `server-side-fallback-2026-07-01`), so a decline is retried on the recommended fallback model
  within the same request and the trace records it. A response the fallback also declines, or one
  that does not parse, raises `LLMUnavailable`, and the stage degrades to OCR-only.
- **Claude API failure mapping.** The wrapper maps connection, authentication and permission
  errors, final refusals and empty parses to `LLMUnavailable`. The SDK retries 429/5xx itself. A
  persistent 429/5xx after those retries surfaces as a node error, not as a clean degradation.
- **Regulation scope.** IRDAI's multiple-policy clause makes the chosen insurer primary and has it
  coordinate the balance, but it does not define US-style secondary payment of deductible or
  coinsurance. The secondary-payment arithmetic follows the plans' own COB clauses (mock), as
  stated in the Assumptions Register.
- **Coding systems.** Claims use CPT and ICD-10-CM, as the inputs do. Indian insurers commonly
  use WHO ICD-10, and the ground truth records both.
- **Scope of COB rules.** Room-rent caps and proportionate deduction (relevant to the estimate's
  "twin sharing" room) are not modelled. Q4 carryover is reported, not applied to 2027 claims.
  Outpatient physiotherapy coverage is a mock-plan assumption, which real Indian group policies
  often exclude.
- **Verifier coverage.** The verifier checks pattern-extractable facts: amounts, codes, dates,
  percentages and names. Qualitative statements are limited to the evidence-whitelisted
  narrative, not checked semantically.
- **Hindi briefing.** Numbers are filled in by code. The fluency of the Hindi wording is not
  independently evaluated.
- **Extraction accuracy** is measured only on the synthetic inputs. Real-world performance is
  untested.
