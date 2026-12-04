"""Playwright session handling: interactive login and page recording for discovery."""

from __future__ import annotations

import contextlib
import re
import time
from datetime import datetime
from pathlib import Path

from playwright.sync_api import BrowserContext, Page, Playwright, sync_playwright

from amazon_orders_invoices.config import Settings

AMAZON_HOME = "https://www.amazon.com/"
ORDER_HISTORY = "https://www.amazon.com/gp/css/order-history"
B2B_INVOICES = "https://www.amazon.com/b2b/invoices"


def _launch(pw: Playwright, settings: Settings, *, headless: bool) -> BrowserContext:
    browser = pw.chromium.launch(headless=headless)
    state = settings.storage_state_path
    return browser.new_context(
        storage_state=str(state) if state.exists() else None,
        accept_downloads=True,
    )


def login(settings: Settings) -> Path:
    """Open a visible browser, let the user sign in (2FA included), then save the session."""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        context = _launch(pw, settings, headless=False)
        page = context.new_page()
        page.goto(ORDER_HISTORY)
        input(
            "Sign in in the browser window, wait for your orders to load, then press Enter here..."
        )
        context.storage_state(path=str(settings.storage_state_path))
        if context.browser:
            context.browser.close()
    settings.storage_state_path.chmod(0o600)
    return settings.storage_state_path


def _slug(url: str) -> str:
    path = re.sub(r"^https?://[^/]+", "", url).split("?")[0]
    return re.sub(r"[^A-Za-z0-9]+", "-", path).strip("-")[:80] or "root"


def _snapshot(page: Page, out_dir: Path, counter: list[int]) -> None:
    with contextlib.suppress(Exception):
        page.wait_for_load_state("networkidle", timeout=10_000)
    counter[0] += 1
    stem = out_dir / f"{counter[0]:03d}-{_slug(page.url)}"
    try:
        stem.with_suffix(".html").write_text(page.content(), encoding="utf-8")
        stem.with_suffix(".url.txt").write_text(page.url + "\n", encoding="utf-8")
        page.screenshot(path=str(stem.with_suffix(".png")), full_page=True)
        print(f"  saved {stem.name}  ({page.url})")
    except Exception as exc:  # page navigated away mid-capture
        print(f"  skipped {page.url}: {exc}")


def discover(settings: Settings, start_url: str = B2B_INVOICES) -> Path:
    """Open a visible browser and save HTML + screenshot of every page you navigate to.

    Downloads (invoice PDFs etc.) are saved into the same folder.
    """
    out_dir = settings.data_dir / "discovery" / datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    counter = [0]
    pending: list[Page] = []

    with sync_playwright() as pw:
        context = _launch(pw, settings, headless=False)

        def watch(page: Page) -> None:
            page.on("load", lambda p: pending.append(p))
            page.on(
                "download",
                lambda d: d.save_as(str(out_dir / f"download-{d.suggested_filename}")),
            )

        context.on("page", watch)
        page = context.new_page()
        page.goto(start_url)
        print(f"Recording to {out_dir}")
        print("Browse the pages that matter (orders, order details, invoices, payments).")
        print("Close the browser window when done.")

        while context.pages:
            while pending:
                p = pending.pop(0)
                if not p.is_closed():
                    _snapshot(p, out_dir, counter)
            try:
                context.pages[0].wait_for_timeout(500)
            except Exception:
                time.sleep(0.5)
        context.storage_state(path=str(settings.storage_state_path))
    return out_dir
