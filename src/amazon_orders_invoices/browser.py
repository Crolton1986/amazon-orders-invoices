"""Playwright session handling: interactive login and page recording for discovery."""

from __future__ import annotations

import contextlib
import json
import re
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from playwright.sync_api import BrowserContext, Page, Playwright, Response, sync_playwright

from amazon_orders_invoices.config import Settings
from amazon_orders_invoices.site import INVOICES_URL as B2B_INVOICES
from amazon_orders_invoices.site import ORDER_HISTORY_URL as ORDER_HISTORY


def _launch(pw: Playwright, settings: Settings, *, headless: bool) -> BrowserContext:
    browser = pw.chromium.launch(headless=headless, executable_path=settings.browser_path)
    state = settings.storage_state_path
    return browser.new_context(
        storage_state=str(state) if state.exists() else None,
        accept_downloads=True,
    )


def _wait_for_enter(page: Page) -> None:
    input("Sign in in the browser window, wait for your orders to load, then press Enter here...")


def login(settings: Settings, wait: Callable[[Page], None] = _wait_for_enter) -> Path:
    """Open a visible browser, let the user sign in (2FA included), then save the session.

    wait returns once the user says they're signed in; if it raises, nothing is saved.
    """
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        context = _launch(pw, settings, headless=False)
        page = context.new_page()
        page.goto(ORDER_HISTORY)
        wait(page)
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


_SECRET_KEY = re.compile(r"csrf|token|auth|session|cookie|password|signature", re.I)
_CAPTURE_TYPES = ("application/json", "text/csv", "application/pdf", "application/octet-stream")


def _redact(value: object) -> object:
    """Strip anything that looks like a credential before writing it to disk."""
    if isinstance(value, dict):
        return {
            k: "<redacted>" if _SECRET_KEY.search(str(k)) else _redact(v) for k, v in value.items()
        }
    if isinstance(value, list):
        return [_redact(v) for v in value]
    return value


def _redact_text(text: str) -> str:
    try:
        return json.dumps(_redact(json.loads(text)), indent=2)
    except ValueError:
        return re.sub(r"((?:csrf|token|auth)[^=&\s]*=)[^&\s]+", r"\1<redacted>", text, flags=re.I)


def _capture_response(resp: Response, out_dir: Path, counter: list[int]) -> None:
    """Save background (XHR/fetch) responses and any PDF/CSV the site returns.

    Request and response headers are never saved: they carry the session cookies.
    """
    if "amazon." not in resp.url:
        return
    ctype = resp.headers.get("content-type", "").split(";")[0].strip()
    rtype = resp.request.resource_type
    is_doc = ctype in ("application/pdf", "text/csv", "application/octet-stream")
    if not is_doc and (rtype not in ("xhr", "fetch") or ctype not in _CAPTURE_TYPES):
        return
    try:
        body = resp.body()
    except Exception:
        return
    counter[0] += 1
    net = out_dir / "network"
    net.mkdir(exist_ok=True)
    stem = net / f"{counter[0]:03d}-{_slug(resp.url)[:60]}"
    safe_url = _redact_text(resp.url)
    meta = {
        "method": resp.request.method,
        "url": safe_url,
        "status": resp.status,
        "content_type": ctype,
        "request_body": _redact_text(resp.request.post_data or ""),
    }
    stem.with_suffix(".meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    if ctype == "application/pdf":
        stem.with_suffix(".pdf").write_bytes(body)
    elif ctype == "text/csv":
        stem.with_suffix(".csv").write_bytes(body)
    elif ctype == "application/json":
        stem.with_suffix(".json").write_text(
            _redact_text(body.decode("utf-8", "replace")), encoding="utf-8"
        )
    else:
        stem.with_suffix(".bin").write_bytes(body)
    print(f"  captured {ctype} {resp.request.method} {safe_url[:100]}")


def discover(settings: Settings, start_url: str = B2B_INVOICES) -> Path:
    """Open a visible browser and record what the site does while you click around.

    Saves, per page: HTML, full-page screenshot, URL. Also saves background JSON
    responses, PDFs and CSVs into network/, with credentials stripped.
    """
    out_dir = settings.data_dir / "discovery" / datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    page_counter = [0]
    net_counter = [0]
    pending: list[Page] = []

    with sync_playwright() as pw:
        context = _launch(pw, settings, headless=False)

        def watch(page: Page) -> None:
            page.on("load", lambda p: pending.append(p))
            # Single-page-app navigations (tabs, filters, paging) do not fire "load".
            page.on(
                "framenavigated",
                lambda f: pending.append(f.page) if f == f.page.main_frame else None,
            )
            page.on("response", lambda r: _capture_response(r, out_dir, net_counter))
            page.on(
                "download",
                lambda d: d.save_as(str(out_dir / f"download-{d.suggested_filename}")),
            )

        context.on("page", watch)
        page = context.new_page()
        page.goto(start_url)
        print(f"Recording to {out_dir}")
        print("Browse the pages that matter (invoices, payments, downloads).")
        print("Close the browser window when done.")

        last: dict[int, str] = {}
        while context.pages:
            while pending:
                p = pending.pop(0)
                if p.is_closed() or last.get(id(p)) == p.url:
                    continue
                last[id(p)] = p.url
                _snapshot(p, out_dir, page_counter)
            try:
                context.pages[0].wait_for_timeout(500)
            except Exception:
                time.sleep(0.5)
        context.storage_state(path=str(settings.storage_state_path))
    return out_dir
