# Golden scenario: hand-computed COB acceptance test

All plan parameters are **mock** (see `data/plans/*.yaml` and `data/plans/household.yaml`).
Amounts are in ₹. The engine works in paise and must reproduce every number below exactly.
Claims are processed in **date-of-service order**: Priya's PT (Nov 2026) is processed before
Aarav's surgery (15 Dec 2026), because the PT claim changes Plan A's family-floater usage.

## Definitions (Assumptions Register)

| ID | Definition |
|---|---|
| A-COB-ORDER | The plan covering a person as the employee/policyholder is primary; the plan covering them as a dependent spouse is secondary (`plan_*.sob.10.1`). |
| A-COB-STANDARD | When a plan is secondary, it pays `min(normal liability, remaining allowable balance)`. *Normal liability* is what the plan would pay if it were primary. An *allowable expense* is any expense covered at least in part by either plan (`plan_*.sob.6.1`). |
| A-DED-CREDIT | **Cross-plan deductible**: if the secondary plan has `credits_primary_deductible: true`, the deductible the member paid under the primary for the same expense counts toward the secondary's deductible, up to what the secondary has remaining (`plan_a.sob.6.2`). Plan B gives no credit (`plan_b.sob.6.3`), a deliberate mock-plan choice; see the sensitivity note under S1. |
| A-DED-ROLLOVER | **Deductible rollover** is a Q4 carryover. On a plan with `deductible_carryover_q4: true`, deductible satisfied in Oct–Dec (credited deductible included) also counts toward the next plan year's deductible, capped at that deductible (`plan_a.sob.3.4`). Plan B's year runs April–March, so Nov/Dec is not its Q4. |
| A-OOP | Out-of-pocket maximum: the member's deductible plus coinsurance under a plan is capped at `oop_max − oop_met`. Amounts the plan does not cover don't count toward it. |
| A-LIMITS | Physiotherapy benefit limits cap the **plan payment**. Visit limits count sessions (evaluation + therapy). A family floater is shared across members. |
| A-SECONDARY-ACC | Secondary processing adds the deductible it applied to the secondary plan's deductible accumulator. It does not update the secondary plan's out-of-pocket accumulator. |
| A-PREAUTH | Pre-authorisation for 29888 and 29881 is obtained before the date of service on both plans. |

## Scenario S1: standard COB order (the brief's rules)

### Claim 1: `clm-priya-pt` (Priya, physiotherapy, 03–28 Nov 2026), billed ₹30,000

Lines: 97161 eval ₹3,000 · 97110 therapeutic exercise ₹24,000 (10 sessions, 30 units) · 97010 hot pack ₹3,000 (10).
Order: **Plan A primary** (Priya is the policyholder), **Plan B secondary**.

**Plan A (primary)**

| # | Step | Calculation | ₹ | Rule |
|---|---|---|---|---|
| 1 | Eligible | 30,000 − 3,000 (97010 is bundled, not payable) | 27,000 | plan_a.sob.7.3 |
| 2 | Deductible applied | 10,000 − 4,000 already met | 6,000 | plan_a.sob.3.1 |
| 3 | Coinsurance base | 27,000 − 6,000 | 21,000 | |
| 4 | Plan share 80% | 21,000 × 80% | 16,800 | plan_a.sob.4.1 |
| 5 | Member coinsurance 20% | 21,000 × 20% | 4,200 | |
| 6 | OOP cap check | 4,000 + 6,000 + 4,200 = 14,200 ≤ 60,000, no cap | — | plan_a.sob.4.3 |
| 7 | Physio limit | 16,800 ≤ 25,000 and 11 visits ≤ 20 | — | plan_a.sob.7.2 |
| 8 | Floater | 16,800 ≤ 5,00,000 | — | plan_a.sob.2.1 |
| | **Plan A pays** | | **16,800** | |

Balance after primary: 30,000 − 16,800 = **13,200** (deductible 6,000 + coinsurance 4,200 + not covered 3,000).

**Plan B (secondary, standard COB)**

| # | Step | Calculation | ₹ | Rule |
|---|---|---|---|---|
| 1 | Eligible | all lines (Plan B pays 97010) | 30,000 | |
| 2 | Deductible applied | 20,000 (no credit from Plan A) | 20,000 | plan_b.sob.3.1, 6.3 |
| 3 | Plan share 90% | (30,000 − 20,000) × 90% | 9,000 | plan_b.sob.4.2 |
| 4 | Physio limit | 9,000 ≤ 15,000 and 11 visits ≤ 12 | — | plan_b.sob.7.1 |
| 5 | Normal liability | | 9,000 | |
| 6 | COB payment | min(9,000, 13,200) | **9,000** | plan_b.sob.6.1 |

**Priya pays ₹4,200.** Check: 16,800 + 9,000 + 4,200 = 30,000 ✓

**Deliberate mock-plan choice.** We authored these plans, and Plan B's `credits_primary_deductible: false` (`plan_b.sob.6.3`) is set on purpose. It showcases the cross-plan credit rule: Plan A credits the deductible paid under the primary (`plan_a.sob.6.2`) and Plan B does not. That one setting is why Priya pays ₹4,200 in S1 and why her secondary liability is only ₹9,000.

**Sensitivity check** (`tests/cob/test_deductible_credit_sensitivity.py`, computed by the real engine). With Plan B set to `credits_primary_deductible: true`, Priya's claim becomes:

| # | Plan B (secondary), crediting variant | Calculation | ₹ |
|---|---|---|---|
| 2 | Deductible credit | min(6,000 paid under Plan A, 20,000 remaining) | 6,000 |
| 3 | Deductible applied | 20,000 − 6,000 | 14,000 |
| 4 | Normal liability | (30,000 − 14,000) × 90% | 14,400 |
| 5 | COB payment | min(14,400, 13,200) | 13,200 |

Priya pays ₹0 and the household pays ₹0 under every claim order, so S1 itself is the recommendation. The ₹4,200 → ₹0 gap between the standard order and Plan-B-first is therefore driven entirely by this credit setting. In the shipped plans it is a mock-data choice, not a finding about real insurers.

### Claim 2: `clm-aarav-acl` (Aarav, ACL reconstruction + meniscectomy, 15 Dec 2026), billed ₹4,50,000

Lines: 29888 ₹3,50,000 · 29881 ₹1,00,000. Order: **Plan B primary** (Aarav is the policyholder), **Plan A secondary**.

**Plan B (primary)**

| # | Step | Calculation | ₹ | Rule |
|---|---|---|---|---|
| 1 | Eligible | | 4,50,000 | |
| 2 | Deductible applied | | 20,000 | plan_b.sob.3.1 |
| 3 | Plan share 90% | 4,30,000 × 90% | 3,87,000 | plan_b.sob.4.2 |
| 4 | Member coinsurance | 4,30,000 × 10% | 43,000 | |
| 5 | OOP cap | 20,000 + 43,000 = 63,000 ≤ 75,000, no cap | — | plan_b.sob.4.4 |
| 6 | Sum insured | 3,87,000 ≤ 4,00,000 | — | plan_b.sob.2.1 |
| | **Plan B pays** | | **3,87,000** | |

Balance after primary: **63,000**.

**Plan A (secondary)**

| # | Step | Calculation | ₹ | Rule |
|---|---|---|---|---|
| 1 | Eligible | | 4,50,000 | |
| 2 | Deductible credit | min(20,000 paid under Plan B, 10,000 remaining) | 10,000 credited → 0 applied | plan_a.sob.6.2 |
| 3 | Plan share 80% | 4,50,000 × 80% = 3,60,000; member share would be 90,000 | | plan_a.sob.4.1 |
| 4 | OOP cap | member share capped at 60,000 − 0 → plan share 4,50,000 − 60,000 | 3,90,000 | plan_a.sob.4.3 |
| 5 | Floater | 3,90,000 ≤ 5,00,000 − 16,800 = 4,83,200 | — | plan_a.sob.2.1 |
| 6 | Normal liability | | 3,90,000 | |
| 7 | COB payment | min(3,90,000, 63,000) | **63,000** | plan_a.sob.6.1 |

**Aarav pays ₹0 on the claim.** Check: 3,87,000 + 63,000 + 0 = 4,50,000 ✓
Outside the claim: the hinged knee brace (~₹8,500) is excluded from the hospital package, so it is **not claimable**. It is reported as an expected extra cost, not as COB output.

### S1 totals

| | Plan A | Plan B | Member |
|---|---|---|---|
| Priya PT | 16,800 | 9,000 | 4,200 |
| Aarav ACL | 63,000 | 3,87,000 | 0 |
| **Household** | 79,800 | 3,96,000 | **4,200** |

Accumulators after S1:
- Plan A floater used ₹79,800, so ₹4,20,200 remains.
- Priya Plan A deductible met ₹10,000 (₹6,000 of it in Q4).
- Aarav Plan A deductible met ₹10,000 (credited, all in Q4).
- Aarav Plan B: deductible ₹20,000, OOP ₹63,000, sum insured used ₹3,87,000.
- Priya Plan B: deductible ₹20,000, physio visits 11.

**Q4 carryover (Plan A, next plan year 2027):** Priya ₹6,000, Aarav ₹10,000.

## Scenario comparison (IRDAI mode: the policyholder chooses which policy to claim first)

| Scenario | Priya PT order | Aarav ACL order | Household member pays | Plan A floater left |
|---|---|---|---|---|
| S1 (standard COB) | A → B | B → A | ₹4,200 | ₹4,20,200 |
| **S2 (recommended)** | **B → A** | **B → A** | **₹0** | **₹4,16,000** |
| S3 | A → B | A → B | ₹4,200 | ₹93,200 |
| S4 | B → A | A → B | ₹0 | ₹89,000 |

S2 detail for Priya:
- Plan B is primary and pays (30,000 − 20,000) × 90% = 9,000, leaving a balance of 21,000.
- Plan A is secondary. It credits ₹6,000 of deductible (min(20,000, 6,000)), so its normal liability is 27,000 × 80% = 21,600.
- Plan A pays min(21,600, 21,000) = 21,000, so Priya pays ₹0.

Aarav's claim is processed the same way as in S1. Plan A's normal liability is still 3,90,000, and it pays 63,000.

**Selection rule:** choose the lowest household out-of-pocket. Break ties by the most remaining sum insured (Plan A floater first). S2 beats S4 because it leaves ₹4,16,000 of the family floater instead of ₹89,000.
