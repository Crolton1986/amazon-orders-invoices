"""The whole checklist flow in a real (headless) browser, against a fake Amazon."""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import BrowserContext, Playwright, expect, sync_playwright

from amazon_orders_invoices import browser, signing, web
from amazon_orders_invoices.config import Settings
from tests import test_fetch_e2e as fake
from tests.test_fetch_e2e import server
from tests.test_signing import make_invoice

__all__ = ["server"]
pytestmark = pytest.mark.browser

UNPAID = "1DDD-0000-DDDD"
PAID = "1AAA-0000-AAAA"
PAYMENT = "261115-000000-aaaaaa"


def test_login_fetch_file_sign(
    server: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "Amazon"
    root.mkdir()
    monkeypatch.setenv("AOI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("AOI_OUTPUT_DIR", str(root))
    monkeypatch.setenv("AOI_SIGNATURE", "Sam Q. Example")
    monkeypatch.setattr(fake.FakeAmazon, "pdf", make_invoice(tmp_path / "x.pdf").read_bytes())
    unpaid = {
        "type": "INVOICE", "status": "CURRENT", "id": UNPAID, "transactionIdentifier": "stmt-D",
        "issueDate": "Dec 2, 2026", "dueDate": "Jan 1, 2027", "statementAmount": "$12.00",
        "orderId": "<img src=x onerror=alert(1)>", "isBulkPdfDownloadEligible": True,
    }  # fmt: skip
    monkeypatch.setattr(fake, "ROWS", [*fake.ROWS, unpaid])

    real_launch = browser._launch

    def launch(pw: Playwright, settings: Settings, *, headless: bool) -> BrowserContext:
        return real_launch(pw, settings, headless=True)

    monkeypatch.setattr(browser, "_launch", launch)
    monkeypatch.setattr(browser, "ORDER_HISTORY", f"{server}/ap/signin")

    window = web.Server(web.App(Settings.from_env()))
    threading.Thread(target=window.serve_forever, daemon=True).start()
    shots = os.environ.get("AOI_TEST_SHOTS")
    errors: list[str] = []

    with sync_playwright() as pw:
        chromium = pw.chromium.launch(executable_path=os.environ.get("AOI_BROWSER_PATH") or None)
        page = chromium.new_page(viewport={"width": 1440, "height": 900})
        page.set_default_timeout(20_000)
        expect.set_options(timeout=20_000)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("dialog", lambda d: errors.append("script ran"))

        def shot(name: str) -> None:
            if shots:
                page.screenshot(path=str(Path(shots) / f"{name}.png"))

        def click(name: str, **kw: Any) -> None:
            page.get_by_role("button", name=name, **kw).click()

        page.goto(window.launch_url)
        expect(page.get_by_text("Not logged in")).to_be_visible()
        assert window.secret not in page.url
        expect(page.get_by_role("button", name="Fetch from Amazon")).to_be_disabled()

        click("Log in", exact=True)
        click("I'm signed in")
        expect(page.get_by_text("Amazon still shows its sign-in page")).to_be_visible()
        shot("login")
        page.wait_for_timeout(3500)
        click("I'm signed in")
        expect(page.get_by_text("Logged in to Amazon.")).to_be_visible()

        click("Fetch from Amazon")
        expect(page.get_by_text("Downloaded 6 new PDFs.")).to_be_visible()
        expect(page.get_by_text("On this PC, not in Drive yet")).to_be_visible()
        assert not list(root.iterdir())  # fetching never touches Drive

        click("Preview filing")
        expect(page.get_by_role("dialog").get_by_text(f"{UNPAID}.pdf")).to_be_visible()
        shot("preview")
        assert not list(root.iterdir())
        click("File 6 PDFs")
        expect(page.get_by_text("Filed 6 PDFs into Google Drive.")).to_be_visible()
        expect(page.get_by_role("button", name="Everything is filed")).to_be_disabled()
        shot("filed")

        click(PAID, exact=True)
        panel = page.get_by_role("complementary")
        expect(panel.locator("iframe")).to_have_count(1)
        panel.get_by_role("button", name="Payment receipt").click()
        src = panel.locator("iframe").get_attribute("src") or ""
        assert src.startswith(f"/pdf/receipt/{PAYMENT}")
        panel.get_by_role("button", name="Invoice", exact=True).click()
        panel.get_by_role("button", name="Sign this invoice").click()
        expect(page.get_by_text("Signed 1 invoice.")).to_be_visible()
        shot("panel")
        panel.get_by_role("button", name="Close").click()

        page.get_by_label("Select all to sign").check()
        click("Sign 2 selected")
        expect(page.get_by_role("dialog", name="Sign 2 invoices, $17.00")).to_be_visible()
        shot("sign")
        page.get_by_role("dialog").get_by_role("button", name="Sign 2 invoices").click()
        expect(page.get_by_text("Signed 2 invoices.")).to_be_visible()
        shot("done")
        page.set_viewport_size({"width": 1024, "height": 768})
        shot("narrow")
        assert page.evaluate("document.querySelector('.scroll').scrollWidth <= innerWidth")
        chromium.close()

    window.shutdown()
    window.server_close()
    assert errors == []
    invoices = list(root.rglob("AmazonBusiness_Invoice_*.pdf"))
    assert len(invoices) == 3 and all(signing.is_signed(p) for p in invoices)
    assert len(list((tmp_path / "data" / "originals").iterdir())) == 3
