# Dashboard UX review

Reviewed at 1440×900 against two real runs: the standard order (family pays ₹4,200) and the IRDAI choice order (family pays ₹0). The visual identity is strong and is kept as is. The problems are in information architecture, language and flow.

The dashboard has two readers. Priya and Aarav need three answers: what do we pay, what do we do next, in what order. The reviewer needs to reach the working (claim math, evidence, agent trace, letters, audio) quickly.

## Problems, ranked by impact

| # | Problem | Evidence | Fix |
|---|---------|----------|-----|
| 1 | **No next action.** The home page states the amount but never says what to do. The four actions the agent worked out (pay the physio bill and keep the receipt, pre-approval before the surgery date, the brace that is not covered, the deductible carried into next year) exist only inside the audio transcript and an issues table. | [Home, standard run](ux-review/before-home-standard.png): "Needs your attention" shows one warning with a `BILL_UNPAID` code chip. | A numbered "What to do next" checklist on the home page, built from the run's issues, pre-auth requirements, letters, non-claimable costs and carryover. |
| 2 | **Eight equal navigation items.** Household outputs (summary, letters, audio) sit at the same level as audit views (claim math, evidence, trace, assumptions). A red "140" beside Agent trace reads as 140 errors. | Sidebar in every screenshot. | Three household items first, then a labelled "How we worked this out" group for the five audit views. Still one click. The trace count is shown in a neutral colour. |
| 3 | **The IRDAI choice is a mode toggle.** To act on the saving, the user has to understand "Standard COB" vs "IRDAI choice", flip a toggle and re-run. In the IRDAI run the callout vanishes, so nothing explains why the order differs or that ₹4,200 was saved. | [Home, IRDAI run](ux-review/before-home-irdai.png): no mention of the choice or the saving. | A two-column comparison on the home page (standard order vs recommended order) from `cob.scenarios`, with one action. When the best order is already in use, say so and show what it saved. The toggle moves out of the main path. |
| 4 | **Insurance and system jargon on household surfaces.** "Household out-of-pocket · Standard COB", "Primary / Secondary", "coinsurance", claim ids, clause ids, raw run ids in the top bar, and the scenario rationale ("ties broken by most family floater remaining"). | Home hero, claim cards, callout, top bar. | Plain labels ("pays first", "pays second", "your share") with a one-line explainer. Codes, ids and rationale stay in the detail views. |
| 5 | **Costs outside the claim are invisible.** The headline says ₹4,200 (or ₹0), but the surgeon's note about a brace of about ₹8,500 is only an info-level issue two views away. | Home hero. | A separate "plus about ₹8,500 not covered" line under the headline, never folded into the claim total. |
| 6 | **Run controls are developer controls.** "Run", "Mode" and "Run analysis" sit in the sidebar with equal weight to navigation. After pressing the button there is only a toast; the home page shows an empty state and the button re-enables at once. | Sidebar; running state. | One "Run a new analysis" button, with earlier results and claim-order option tucked under it. While running: the button stays busy and the home page shows live progress from the event stream. |
| 7 | **Detail views open cold.** Claim math starts with a `CLM-PRIYA-PT` eyebrow and a 12-row formula table per plan with no summary line. | [Claims](ux-review/before-claims.png), [Trace](ux-review/before-trace.png). | Left largely as is for the reviewer; relabelled "pays first / pays second" and reachable from a "How we worked this out" strip on the home page. |

## What changed

Scope of the UX work: `src/duco/web/static/` only (index.html, app.js, styles.css). No palette or font changes and no new dependencies. The branch also contains a merge of `feature/document-viewer` (app.py, tests and the source-document viewer), which is kept intact. Every figure is still derived from the run data.

| Before | After |
|--------|-------|
| ![Home before](ux-review/before-home-standard.png) | ![Home after](ux-review/after-home-standard.png) |
| ![IRDAI run before](ux-review/before-home-irdai.png) | ![IRDAI run after](ux-review/after-home-irdai.png) |

1. **Household-first home ("Your summary").** One answer ("Your family pays ₹X"), a separate line for costs outside the claim, then a numbered "What to do next" list. Steps come from pending questions, the recommended scenario, warning issues, required pre-authorisations with letter status and reference ids, non-claimable costs, and the deductible carryover as a "Good to know" note. Blocks with no data do not render.
2. **Navigation in two tiers.** Your summary, Letters to insurers, Listen to the briefing; then "How we worked this out" with the five audit views. The same five are linked from the bottom of the home page ([lower half](ux-review/after-home-standard-lower.png)), and each claim card links to its calculation.
3. **The claim-order choice is a comparison.** Standard order beside the recommended order, each with what the family pays, built from `cob.scenarios`. One button, labelled by what it does: it opens the existing analysis that uses the other order, or starts one if none exists. The IRDAI run now says "You are using the order that saves ₹4,200".
4. **Plain language.** "Pays first / pays second, towards what is left", "your share of the bill (coinsurance)", "Bill", "pre-approval". Run ids show only on audit views. Claim ids, issue codes and the scenario rationale are off the home page.
5. **Run controls.** One "Run a new analysis" button. Earlier analyses and the claim-order option sit under "Earlier results and options" ([sidebar](ux-review/after-sidebar-options.png)). While a run is in progress the button stays busy and the home page shows five plain-language stages driven by the event stream ([running](ux-review/after-running.png)).
6. **Fix found on the way.** "Download PDF" on the letters view returned 400 for real runs because it passed the absolute `pdf_path`; it now uses the file name, as the audio player does.

Audit views keep their depth ([claims](ux-review/after-claims.png)); only headings and the "Primary / Secondary" labels changed.

## Verified

- Standard run, IRDAI run, the sample fixture and a simulated running state (POST, run stub and event stream mocked in the browser, so no pipeline run was started): no console errors in any view. The run flow was checked with mocks only; a real run was not started.
- Switching between the two orders from the comparison panel loads the right analysis both ways.
- `uv run pytest tests/web -q` passes.

## Still to change

- Step copy for warnings comes straight from `issue.resolution`, which still says "insurer/TPA". The pipeline should emit a household-facing sentence.
- "Outpatient treatment" is the fallback claim title for real runs; the claim should carry a plain name such as "physiotherapy".
- The pre-approval step quotes each plan's rule but does not compute the latest safe date (Plan A needs 7 days' notice). That belongs in the pipeline, not the UI.
- Insurer names are the mock "Insurer1 / Insurer2"; real names would remove the need for "Plan A / Plan B" beside them.
- Steps cannot be ticked off, and nothing is remembered between visits.
- The claim calculation view still opens on two 12-row formula tables; a one-line summary per plan with the table collapsed would help.
- Narrow screens: the sidebar stacks above the content but was not redesigned.

## Update: one default story

Reviewer feedback was that modes and scenarios made the default story hard to follow. The comparison panel in item 3 no longer has a button and the sidebar no longer has a claim-order switch. The standard figure and the recommendation come from the same run, and the one next step is "Tell both insurers to claim Priya's physiotherapy from Plan B first". The full S1 to S4 table lives only under Claim calculations. With no runs, the dashboard shows the bundled golden run from `examples/golden-run/`, labelled as an example. The "Switching between the two orders" check above no longer applies.
