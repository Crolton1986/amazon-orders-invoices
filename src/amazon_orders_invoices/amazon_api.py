"""Client for the JSON endpoints behind amazon.com/b2b/invoices.

The browser session does the authentication: we load the invoices page once, copy
the headers the site's own JavaScript sends (CSRF token etc., kept in memory only),
and reuse them for direct API calls through the same browser context.
"""

from __future__ import annotations

import io
import json
import re
import time
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from playwright.sync_api import BrowserContext, Page, Request, sync_playwright

from amazon_orders_invoices.config import Settings
from amazon_orders_invoices.site import BASE_URL, INVOICES_URL

TRANSACTIONS_PATH = "/b2b/invoices/transactions/"
_GROUP_ID = re.compile(r"/b2b/invoices/transactions/([A-Z0-9]+)")
_DROP_HEADERS = {"cookie", "content-length", "host", ":authority", ":method", ":path", ":scheme"}
_JOB_RUNNING = {"PENDING", "IN_PROGRESS", "QUEUED", "RUNNING"}
PAGE_SIZE = 100
PDF_BATCH = 25


_APPLIED_ROW = re.compile(
    r"(Invoice|Credit memo)\s+([0-9A-Z]{4}-[0-9A-Z]{4}-[0-9A-Z]{4})\s+\$?(-?[\d,]+\.\d{2})"
)


@dataclass(frozen=True)
class Applied:
    """One row of a payment's application details."""

    kind: str  # "Invoice" or "Credit memo"
    reference: str
    amount: str


def parse_applied_rows(text: str) -> list[Applied]:
    return [Applied(k, ref, amt.replace(",", "")) for k, ref, amt in _APPLIED_ROW.findall(text)]


def detail_application_id(receipt: dict[str, Any]) -> str | None:
    """The receipt event whose detail page lists the invoices paid."""
    for row in receipt.get("invoicePaymentApplicationList") or []:
        if row.get("hasApplicationDetail") and row.get("applicationId"):
            return str(row["applicationId"])
    return None


class NotSignedInError(RuntimeError):
    pass


class ApiError(RuntimeError):
    pass


@dataclass
class Document:
    filename: str
    content: bytes


class AmazonBusinessClient:
    def __init__(
        self,
        context: BrowserContext,
        group_id: str,
        headers: dict[str, str],
        list_body: dict[str, Any],
    ) -> None:
        self._ctx = context
        self.group_id = group_id
        self._headers = headers
        self._list_body = list_body

    # ---- low level ---------------------------------------------------------
    def _url(self, path: str) -> str:
        return path if path.startswith("http") else BASE_URL + path

    def _get_json(self, path: str, params: dict[str, str | float | bool] | None = None) -> Any:
        resp = self._ctx.request.get(self._url(path), params=params, headers=self._headers)
        if not resp.ok:
            raise ApiError(f"GET {path} -> HTTP {resp.status}")
        return resp.json()

    def _post_json(self, path: str, body: dict[str, Any]) -> Any:
        resp = self._ctx.request.post(
            self._url(path),
            data=json.dumps(body),
            headers={**self._headers, "content-type": "application/json"},
        )
        if not resp.ok:
            raise ApiError(f"POST {path} -> HTTP {resp.status}")
        return resp.json()

    # ---- ledger ------------------------------------------------------------
    def transactions(self) -> list[dict[str, Any]]:
        """Every invoice, payment, credit memo and refund, newest first."""
        out: list[dict[str, Any]] = []
        offset = 0
        while True:
            body = {**self._list_body, "offset": offset, "limit": PAGE_SIZE}
            data = self._post_json(f"{TRANSACTIONS_PATH}{self.group_id}", body)
            batch = data.get("transactionSummaries") or []
            out.extend(batch)
            total = int(data.get("totalTransactionsCount") or 0)
            offset += len(batch)
            if not batch or offset >= total:
                return out

    def receipt(self, payment_id: str, payment_type: str = "Online") -> dict[str, Any]:
        result: dict[str, Any] = self._get_json(
            "/b2b/invoices/api/receipt",
            {
                "groupId": self.group_id,
                "invoicePaymentId": payment_id,
                "invoicePaymentType": payment_type,
            },
        )
        return result

    # ---- document jobs -----------------------------------------------------
    def _run_job(self, body: dict[str, Any], timeout_s: float = 600) -> list[Document]:
        start = self._post_json(
            f"/b2b/invoices/api/report/downloads/{self.group_id}/initiateReportDownload", body
        )
        job_id = start["jobId"]
        deadline = time.monotonic() + timeout_s
        delay = 2.0
        while True:
            status = self._get_json(
                "/b2b/invoices/api/report/downloads/getReportDownloadStatus", {"jobId": job_id}
            )
            state = str(status.get("status", "")).upper()
            if state not in _JOB_RUNNING:
                break
            if time.monotonic() > deadline:
                raise ApiError(f"download job {job_id} still {state} after {timeout_s:.0f}s")
            time.sleep(delay)
            delay = min(delay * 1.5, 15)
        if "FAIL" in state or "ERROR" in state:
            raise ApiError(f"download job {job_id} ended {state}")
        links = (
            self._get_json(
                "/b2b/invoices/api/report/downloads/getDownloadLinks",
                {"jobId": job_id, "groupId": self.group_id},
            ).get("downloadLinks")
            or []
        )
        docs: list[Document] = []
        for link in links:
            resp = self._ctx.request.get(self._url(link), headers=self._headers)
            if not resp.ok:
                raise ApiError(f"download {link} -> HTTP {resp.status}")
            docs.extend(_unpack(link.rsplit("/", 1)[-1], resp.body()))
        return docs

    def invoice_pdfs(self, statement_ids: list[str], doc_type: str = "INVOICE") -> list[Document]:
        """Invoice or credit memo PDFs by Amazon statement id (transactionIdentifier).

        doc_type is the transaction type: "INVOICE" or "CREDITS".
        """
        docs: list[Document] = []
        for i in range(0, len(statement_ids), PDF_BATCH):
            batch = statement_ids[i : i + PDF_BATCH]
            filters = dict(self._list_body.get("filterValues") or {})
            filters["id"] = [{"type": doc_type, "value": batch}]
            docs.extend(
                self._run_job(
                    {
                        "transactionsSearchRequest": {"filterValues": filters},
                        "downloadJobType": "PDFBulkDownload",
                    }
                )
            )
        return docs

    def page_pdf(
        self, path: str, wait_for_text: re.Pattern[str] | None = None
    ) -> tuple[bytes, str]:
        """Print a page to PDF, like the browser's Print button. Returns (pdf, visible text).

        Needs a headless browser.
        """
        page = self._ctx.new_page()
        try:
            page.goto(self._url(path))
            page.wait_for_load_state("networkidle", timeout=30_000)
            text = page.inner_text("body")
            deadline = time.monotonic() + 20
            while wait_for_text and not wait_for_text.search(text):
                if time.monotonic() > deadline:
                    break
                page.wait_for_timeout(500)
                text = page.inner_text("body")
            return page.pdf(format="Letter", print_background=True), text
        except Exception as exc:
            raise ApiError(f"could not print {path} to PDF: {exc}") from exc
        finally:
            page.close()

    def receipt_pdf(self, payment_id: str, payment_type: str = "Online") -> bytes:
        pdf, _ = self.page_pdf(
            f"/b2b/invoices/payments/{payment_id}/receipt"
            f"?groupId={self.group_id}&invoicePaymentType={payment_type}"
        )
        return pdf

    def application_detail(
        self, payment_id: str, application_id: str, payment_type: str = "Online"
    ) -> tuple[bytes, list[Applied]]:
        """The payment's "Application details" page: which invoices it paid. (pdf, rows)"""
        pdf, text = self.page_pdf(
            f"/b2b/invoices/application/{application_id}/details"
            f"?groupId={self.group_id}&invoicePaymentId={payment_id}"
            f"&invoicePaymentType={payment_type}",
            wait_for_text=_APPLIED_ROW,
        )
        return pdf, parse_applied_rows(text)


def _unpack(name: str, content: bytes) -> list[Document]:
    if name.lower().endswith(".zip") or content[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            return [
                Document(n.rsplit("/", 1)[-1], zf.read(n))
                for n in zf.namelist()
                if not n.endswith("/")
            ]
    return [Document(name, content)]


@contextmanager
def open_client(
    settings: Settings, *, headless: bool | None = None
) -> Iterator[AmazonBusinessClient]:
    """Load the invoices page with the saved session and hand back an API client."""
    if not settings.storage_state_path.exists():
        raise NotSignedInError("No saved session. Run: amazon-invoices login")
    captured: dict[str, Any] = {}

    def on_request(req: Request) -> None:
        if TRANSACTIONS_PATH in req.url and req.method == "POST" and "headers" not in captured:
            captured["headers"] = {
                k: v for k, v in req.all_headers().items() if k.lower() not in _DROP_HEADERS
            }
            captured["url"] = req.url
            captured["body"] = json.loads(req.post_data or "{}")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=settings.headless if headless is None else headless,
            executable_path=settings.browser_path,
        )
        context = browser.new_context(storage_state=str(settings.storage_state_path))
        try:
            page: Page = context.new_page()
            page.on("request", on_request)
            page.goto(INVOICES_URL)
            deadline = time.monotonic() + 45
            while "headers" not in captured:
                if "/ap/signin" in page.url or "signin" in page.url.split("?")[0]:
                    raise NotSignedInError("Amazon session expired. Run: amazon-invoices login")
                if time.monotonic() > deadline:
                    raise ApiError("Invoices page never requested its transaction list")
                page.wait_for_timeout(250)
            m = _GROUP_ID.search(captured["url"])
            if not m:
                raise ApiError(f"Could not find group id in {captured['url']}")
            yield AmazonBusinessClient(context, m.group(1), captured["headers"], captured["body"])
            context.storage_state(path=str(settings.storage_state_path))
        finally:
            browser.close()
