# DuCO-Agent

DuCO-Agent is an agentic, multi-modal Coordination-of-Benefits (COB) assistant for a household
covered by two health plans. It reads the household's paperwork: a crumpled, scanned physiotherapy
invoice, an MRI report PDF with a handwritten referral page, a phone photo of a surgeon's
estimate, and a free-text question. From these it works out which plan pays first for each claim
and what the family will pay out of pocket. It then drafts pre-authorisation letters for both
insurers, records an audio briefing in English and Hindi, and shows everything on a dashboard
with a full trace of how each result was reached. Claude perceives and writes; deterministic,
tested Python decides and calculates. Every number, code or date in an output traces to a document
quote, an API response, a plan clause, a regulation or a calculation step. Anything without that
support is shown as "needs confirmation".

## Key result (golden scenario)

| Scenario | Who goes first | Household pays | Plan A floater left |
|---|---|---|---|
| S1: standard COB order | Priya PT: Plan A → B; Aarav ACL: Plan B → A | **₹4,200** | ₹4,20,200 |
| S2: IRDAI policyholder choice (recommended) | Both claims: Plan B → A | **₹0** | ₹4,16,000 |

The IRDAI basis for S2 is the Master Circular on Health Insurance Business (29 May 2024),
Chapter I para 18(a): the policyholder chooses the policy to claim under, and that insurer is
primary. See
[verification status](docs/ARCHITECTURE.md#5-evidence-and-anti-misinformation-design).

The full hand calculation, with every step tied to a plan clause, is in
[docs/golden_scenario.md](docs/golden_scenario.md). The COB engine reproduces it exactly, in
integer paise.

## Dashboard

These views come from a live `duco run` (standard COB mode) over the four inputs.

| Overview | Cost flow |
|---|---|
| ![Overview](docs/screenshots/overview.png) | ![Cost flow](docs/screenshots/flow.png) |
| **Pre-authorisation letters** | **Agent trace** |
| ![Letters](docs/screenshots/letters.png) | ![Agent trace](docs/screenshots/trace.png) |

## Quickstart

Requires Python 3.11 to 3.13 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
cp .env.example .env
uv run duco run
uv run duco serve
```

1. `uv sync` installs the dependencies.
2. Before running, edit `.env` and set `CLAUDE_API` and `SARVAM_API`.
3. `uv run duco run` runs the pipeline on `data/inputs/`. Results go to `out/runs/<run_id>/`.
4. `uv run duco serve` starts the dashboard.

Then open <http://127.0.0.1:8000>.

Without `CLAUDE_API`, extraction falls back to OCR only, so more fields are marked as needing
confirmation. Without `SARVAM_API`, the briefing is text only. Both fallbacks are labelled in the
run.

### Tests

```bash
uv run pytest
```

### Regenerate the synthetic inputs

```bash
uv sync --group mockgen
uv run --group mockgen python -m tools.mock_inputs.generate
```

The generator is seeded (default seed 2026). See
[tools/mock_inputs/README.md](tools/mock_inputs/README.md) for how to make new variants.

## Repository map

| Path | Contents |
|---|---|
| `src/duco/contracts.py` | Data contracts shared by every stage (Pydantic, money in paise) |
| `src/duco/intake/` | Page router, Claude vision + RapidOCR extraction, region re-read |
| `src/duco/validation/` | Validation loop, reconciliation, clinical coding |
| `src/duco/knowledge/` | Loader for the verified code and regulation base |
| `src/duco/insurers/` | Mock Insurer1/Insurer2 APIs and the resilient gateway |
| `src/duco/cob/` | Deterministic COB engine and scenario optimiser |
| `src/duco/letters/`, `src/duco/verify.py` | Pre-auth letters and the claim verifier |
| `src/duco/briefing/` | Sarvam AI audio briefing (en-IN, hi-IN) |
| `src/duco/pipeline/` | LangGraph orchestration with SQLite checkpoints |
| `src/duco/web/` | Dashboard backend and SPA |
| `data/inputs/` | The four synthetic input documents |
| `data/plans/` | Mock Schedules of Benefits and household accumulators |
| `data/knowledge/` | Codes, NCCI pairs and regulations, each with source URL and verified flag |
| `data/ground_truth/` | Expected extraction, used to score the intake agent |
| `tools/mock_inputs/` | Seeded generator for the synthetic inputs |

## Documentation

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): principles, state graph, stages, the evidence
  and anti-misinformation design, the COB method, the degradation matrix, testing, and known
  limitations.
- [docs/golden_scenario.md](docs/golden_scenario.md): hand-computed COB acceptance test and the
  Assumptions Register.
- [tools/mock_inputs/README.md](tools/mock_inputs/README.md): how the synthetic documents are
  made and what makes each one hard to read.

All people, organisations, plans and documents in this repository are fictional.
