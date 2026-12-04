"""Generate DuCO-Agent's four synthetic multi-modal input files plus their ground truth.

    uv run --group mockgen python -m tools.mock_inputs.generate [--seed 2026] [--out data/inputs]

Outputs
    data/inputs/priya_pt_invoice.png    crumpled flatbed scan, handwritten corrections, rubber stamp
    data/inputs/aarav_mri_report.pdf    2 text pages (radiology report) + 1 image-only page (scanned referral)
    data/inputs/surgeon_estimate.jpg    hand-held phone photo of a tri-folded estimate sheet on a desk
    data/inputs/user_query.txt          raw voice-to-text transcript
    data/ground_truth/clean/*.png       the same documents before degradation (for debugging extraction)

The expected extraction for each document lives in data/ground_truth/inputs_ground_truth.json.
"""

from __future__ import annotations

import argparse
import io
from pathlib import Path

import cv2
import numpy as np
import segno
from PIL import Image
from pypdf import PdfReader, PdfWriter

from . import effects, render

ROOT = Path(__file__).resolve().parents[2]
BUILD = render.TEMPLATES / "_build"

USER_QUERY = (
    "Hi DuCO-Agent, I need to get my knee operated on soon, and Priya has some physical therapy bills "
    "lying around. We have Insurer1 (Plan A) and Insurer2 (Plan B). Can you help us figure out which plan "
    "pays first for my surgery and her bills? How much will we actually have to pay out of our own pocket? "
    "Also, we need the pre-auth letters generated for both insurers so we don't end up with a claim "
    "rejection. Please help!\n"
)

PDF_HEADER = """
<div style="width:100%; font:7.5px Arial, sans-serif; color:#666; padding:0 52px; display:flex; justify-content:space-between;">
  <span>ARCADIA IMAGING &amp; DIAGNOSTICS</span>
  <span>AARAV SEN &nbsp;|&nbsp; UHID AID-0076213 &nbsp;|&nbsp; ACC MR26-118294</span>
</div>"""
PDF_FOOTER = """
<div style="width:100%; font:7.5px Arial, sans-serif; color:#666; padding:0 52px; text-align:center;">
  Page <span class="pageNumber"></span> of <span class="totalPages"></span>
  &nbsp;·&nbsp; <span style="color:#999">SYNTHETIC SPECIMEN · generated for the DuCO-Agent assessment · not a real medical record</span>
</div>"""


def to_u8(img: np.ndarray) -> np.ndarray:
    return cv2.cvtColor((np.clip(img, 0, 1) * 255).round().astype(np.uint8), cv2.COLOR_RGB2BGR)


def build_assets() -> None:
    BUILD.mkdir(exist_ok=True)
    payload = "ARCADIA-VERIFY|ACC=MR26-118294|UHID=AID-0076213|SYNTHETIC-SPECIMEN"
    segno.make(payload, error="m").save(str(BUILD / "mri_qr.svg"), scale=4, border=1, dark="#111")


def make_invoice(b, rng, seed: int, out: Path, clean: Path) -> None:
    page = render.render_raster(b, "pt_invoice.html", seed, dpi=200)
    cv2.imwrite(str(clean / "priya_pt_invoice_clean.png"), to_u8(page))
    scan = effects.flatbed_scan(page, rng, out_width=1700)
    cv2.imwrite(str(out / "priya_pt_invoice.png"), to_u8(scan), [cv2.IMWRITE_PNG_COMPRESSION, 9])


def make_estimate(b, rng, seed: int, out: Path, clean: Path) -> None:
    page = render.render_raster(b, "surgeon_estimate.html", seed, dpi=240)
    cv2.imwrite(str(clean / "surgeon_estimate_clean.png"), to_u8(page))
    photo = effects.phone_photo(page, rng, out_size=(2250, 3000))
    cv2.imwrite(str(out / "surgeon_estimate.jpg"), to_u8(photo), [cv2.IMWRITE_JPEG_QUALITY, 84])


def make_mri_pdf(b, rng, seed: int, out: Path, clean: Path) -> None:
    report_pdf = BUILD / "mri_report_text.pdf"
    render.render_pdf(b, "mri_report.html", seed, report_pdf, header=PDF_HEADER, footer=PDF_FOOTER)

    # The patient appended a phone-scanned copy of the referring surgeon's handwritten referral.
    slip = render.render_raster(b, "mri_referral.html", seed, dpi=200)
    cv2.imwrite(str(clean / "mri_referral_clean.png"), to_u8(slip))
    scanned = effects.scanner_app(slip, rng, out_width=1240)
    pil = Image.fromarray(cv2.cvtColor(to_u8(scanned), cv2.COLOR_BGR2RGB))
    dpi = pil.width / (148 / 25.4)                      # A5 width
    buf = io.BytesIO()
    pil.save(buf, format="PDF", resolution=dpi, quality=80)

    writer = PdfWriter()
    for p in PdfReader(report_pdf).pages:
        writer.add_page(p)
    for p in PdfReader(io.BytesIO(buf.getvalue())).pages:
        writer.add_page(p)
    writer.add_metadata({
        "/Title": "MRI Right Knee - AARAV SEN - MR26-118294",
        "/Subject": "Radiology report with referral (synthetic specimen)",
        "/Creator": "duco-agent tools/mock_inputs (synthetic test data)",
    })
    with open(out / "aarav_mri_report.pdf", "wb") as fh:
        writer.write(fh)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "inputs")
    args = ap.parse_args()

    out: Path = args.out
    clean = ROOT / "data" / "ground_truth" / "clean"
    out.mkdir(parents=True, exist_ok=True)
    clean.mkdir(parents=True, exist_ok=True)
    build_assets()

    # Independent streams so changing one document never changes the others.
    seeds = np.random.SeedSequence(args.seed).spawn(3)
    with render.browser() as b:
        make_invoice(b, np.random.default_rng(seeds[0]), args.seed, out, clean)
        print("✓ priya_pt_invoice.png")
        make_mri_pdf(b, np.random.default_rng(seeds[1]), args.seed + 1, out, clean)
        print("✓ aarav_mri_report.pdf")
        make_estimate(b, np.random.default_rng(seeds[2]), args.seed + 2, out, clean)
        print("✓ surgeon_estimate.jpg")
    (out / "user_query.txt").write_text(USER_QUERY, encoding="utf-8")
    print("✓ user_query.txt")


if __name__ == "__main__":
    main()
