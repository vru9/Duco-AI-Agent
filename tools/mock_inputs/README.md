# Synthetic multi-modal inputs

Generates the four input files DuCO-Agent ingests, deterministically, from HTML templates.

```bash
uv sync --group mockgen
uv run --group mockgen python -m tools.mock_inputs.generate          # default seed 2026
uv run --group mockgen python -m tools.mock_inputs.generate --seed 7 --out /tmp/variant   # a new variant
```

Uses the locally installed Google Chrome; if it is missing, run `uv run playwright install chromium` once.

## Pipeline

```
templates/*.html ──(headless Chromium, bundled fonts, seeded handwriting jitter)──► clean raster / vector PDF
        │
        └──► effects.py ──► flatbed_scan  → priya_pt_invoice.png
                        ├─► phone_photo   → surgeon_estimate.jpg
                        └─► scanner_app   → page 3 of aarav_mri_report.pdf
```

| File | What makes it hard |
|---|---|
| `priya_pt_invoice.png` | Crumpled sheet scanned at a skew, with creases, a coffee ring and JPEG history. The printed total (₹32,700) is struck through and replaced by a handwritten ₹30,000. Session counts are corrected 11→10 and one date is cancelled. There are no CPT/ICD codes, a "PAYMENT PENDING" stamp, and handwritten insurer and member ID. |
| `aarav_mri_report.pdf` | Two pages with a text layer: a full radiology report with many negated findings. A third page has no text layer: a phone-scanned handwritten referral that holds the clinical exam signs (Lachman, drawer, McMurray) the pre-auth letter needs. |
| `surgeon_estimate.jpg` | Hand-held photo of a tri-folded sheet on a desk, with keystone perspective, a warm lamp, a hand shadow and a soft far edge. Amounts use Indian digit grouping (₹3,50,000). A decoy handwritten "brace ₹8,500 extra" is outside the total, and a TPA stamp sits over the header. |
| `user_query.txt` | Verbatim transcript from the brief. |

Expected extraction (fields, inferred codes, negations and traps) is in
`data/ground_truth/inputs_ground_truth.json`, so extraction quality can be scored instead of eyeballed.

All names, organisations, registration numbers and documents are fictional. Every page carries a small
"SYNTHETIC SPECIMEN" footer.
