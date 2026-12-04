"""Render HTML templates to raster images or vector PDFs with headless Chromium."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import cv2
import numpy as np
from playwright.sync_api import Browser, sync_playwright

TEMPLATES = Path(__file__).parent / "templates"


@contextmanager
def browser() -> Iterator[Browser]:
    """Prefer the locally installed Chrome; fall back to Playwright's bundled Chromium."""
    with sync_playwright() as p:
        try:
            b = p.chromium.launch(channel="chrome")
        except Exception:
            b = p.chromium.launch()
        try:
            yield b
        finally:
            b.close()


def _url(template: str, seed: int) -> str:
    return (TEMPLATES / template).resolve().as_uri() + f"?seed={seed}"


def render_raster(b: Browser, template: str, seed: int, dpi: int = 200) -> np.ndarray:
    """Screenshot the template's #sheet element at the given DPI. Returns an RGB float32 image in [0, 1]."""
    scale = dpi / 96.0
    page = b.new_page(viewport={"width": 900, "height": 1300}, device_scale_factor=scale)
    page.goto(_url(template, seed))
    page.wait_for_function("window.__READY === true", timeout=20_000)
    png = page.locator("#sheet").screenshot(type="png", animations="disabled")
    page.close()
    bgr = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
    return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0


def render_pdf(b: Browser, template: str, seed: int, out: Path, header: str = "", footer: str = "") -> None:
    """Print a multi-page template to a text-searchable PDF (A4)."""
    page = b.new_page()
    page.goto(_url(template, seed))
    page.wait_for_function("window.__READY === true", timeout=20_000)
    page.emulate_media(media="print")
    page.pdf(
        path=str(out),
        format="A4",
        print_background=True,
        display_header_footer=bool(header or footer),
        header_template=header or "<span></span>",
        footer_template=footer or "<span></span>",
        margin={"top": "16mm", "bottom": "16mm", "left": "0mm", "right": "0mm"},
    )
    page.close()
