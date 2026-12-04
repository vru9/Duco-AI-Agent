"""Print HTML letters to PDF with Playwright (system Chrome first, bundled Chromium as fallback)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def _render(jobs: list[tuple[Path, Path]]) -> list[Path]:
    from playwright.sync_api import sync_playwright

    done: list[Path] = []
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel="chrome")
        except Exception:
            browser = p.chromium.launch()
        try:
            page = browser.new_page()
            for html_path, pdf_path in jobs:
                page.goto(html_path.resolve().as_uri(), wait_until="load")
                page.pdf(path=str(pdf_path), format="A4", print_background=True, prefer_css_page_size=True)
                done.append(pdf_path)
        finally:
            browser.close()
    return done


def html_to_pdf(jobs: list[tuple[Path, Path]], timeout: float = 120.0) -> list[Path]:
    """Render each (html, pdf) pair. Runs in a worker thread so it also works inside an asyncio loop."""
    if not jobs:
        return []
    with ThreadPoolExecutor(max_workers=1) as ex:
        return ex.submit(_render, jobs).result(timeout=timeout)
