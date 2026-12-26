"""End-to-end fetch against a fake Amazon server. Launches a real (headless) browser."""

from __future__ import annotations

import io
import json
import threading
import time
import zipfile
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

import pytest

from amazon_orders_invoices import amazon_api, fetch
from amazon_orders_invoices.config import Settings

pytestmark = pytest.mark.browser

CSRF = "test-csrf-token"
PAGE = f"""<html><body>invoices<script>
fetch('/b2b/invoices/transactions/GROUP1', {{method: 'POST',
  headers: {{'anti-csrftoken-a2z': '{CSRF}', 'content-type': 'application/json'}},
  body: JSON.stringify({{offset: 0, limit: 25, filterValues: {{date: {{value: 'ALL_DATES'}}}}}})}});
</script></body></html>"""

APPLICATION_PAGE = """<html><body><h1>Application details</h1><table id=t></table><script>
setTimeout(() => { document.getElementById('t').innerHTML =
  '<tr><td>Payment</td><td>261115-000000-aaaaaa</td><td>$14.00</td></tr>' +
  '<tr><td>Invoice</td><td>1AAA-0000-AAAA</td><td>$9.00</td></tr>' +
  '<tr><td>Invoice</td><td>1BBB-0000-BBBB</td><td>$5.00</td></tr>'; }, 700);
</script></body></html>"""

ROWS: list[dict[str, Any]] = [
    {
        "type": "INVOICE",
        "status": "CLOSED",
        "id": "1AAA-0000-AAAA",
        "transactionIdentifier": "stmt-A",
        "closedDate": "Nov 18, 2026",
        "statementAmount": "$10.00",
        "isBulkPdfDownloadEligible": True,
    },
    {
        "type": "INVOICE",
        "status": "CLOSED",
        "id": "1BBB-0000-BBBB",
        "transactionIdentifier": "stmt-B",
        "closedDate": "Nov 18, 2026",
        "statementAmount": "$5.00",
        "isBulkPdfDownloadEligible": True,
    },
    {
        "type": "CREDITS",
        "status": "APPLIED",
        "id": "11KC-0000-AAAA",
        "transactionIdentifier": "stmt-C",
        "closedDate": "Nov 18, 2026",
        "originalBalance": "$1.00",
        "originalInvoice": "1AAA-0000-AAAA",
        "isBulkPdfDownloadEligible": True,
    },
    {
        "type": "PAYMENTS",
        "status": "APPLIED",
        "id": "261115-000000-aaaaaa",
        "closedDate": "Nov 18, 2026",
        "originalBalance": "$15.00",
    },
]


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


class FakeAmazon(BaseHTTPRequestHandler):
    jobs: ClassVar[dict[str, dict[str, Any]]] = {}
    seen_csrf: ClassVar[list[str | None]] = []
    pdf: ClassVar[bytes] = b"%PDF fake"

    def log_message(self, *args: object) -> None:
        pass

    def _send(self, body: bytes, ctype: str = "application/json", status: int = 200) -> None:
        self.send_response(status)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj: object) -> None:
        self._send(json.dumps(obj).encode())

    def do_GET(self) -> None:
        path = self.path.split("?")[0]
        if path == "/b2b/invoices":
            self._send(PAGE.encode(), "text/html")
        elif path == "/ap/signin":  # the user finishes signing in a moment later
            wait = "setTimeout(() => location.href = '/b2b/invoices', 3000)"
            self._send(f"<html><script>{wait}</script>Sign in</html>".encode(), "text/html")
        elif path.startswith("/b2b/invoices/payments/") and path.endswith("/receipt"):
            self._send(b"<html><body><h1>Payment receipt</h1></body></html>", "text/html")
        elif path == "/b2b/invoices/api/receipt":
            self._json({
                "invoicePaymentSummary": {"invoicePaymentStatus": "Succeeded"},
                "invoicePaymentApplicationList": [
                    {"applicationType": "Deposit requested", "hasApplicationDetail": True,
                     "applicationId": "amzn1.caba.requested-261115-000000-aaaaaa-Post"},
                    {"applicationType": "Application", "hasApplicationDetail": False,
                     "applicationId": "x"},
                ],
            })  # fmt: skip
        elif (
            path
            == "/b2b/invoices/application/amzn1.caba.requested-261115-000000-aaaaaa-Post/details"
        ):
            # Rows render late, like the real page.
            self._send(APPLICATION_PAGE.encode(), "text/html")
        elif path.endswith("getReportDownloadStatus"):
            job = self.jobs[self.path.split("jobId=")[1].split("&")[0]]
            job["polls"] += 1
            self._json({"status": "COMPLETED" if job["polls"] > 1 else "IN_PROGRESS"})
        elif path.endswith("getDownloadLinks"):
            job_id = self.path.split("jobId=")[1].split("&")[0]
            self._json({"downloadLinks": [f"/documents/download/{job_id}/docs.zip"]})
        elif path.startswith("/documents/download/"):
            self._send(self.jobs[path.split("/")[3]]["zip"], "application/zip")
        else:
            self._send(b"{}", status=404)

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["content-length"])) or b"{}")
        self.seen_csrf.append(self.headers.get("anti-csrftoken-a2z"))
        if self.path.startswith("/b2b/invoices/transactions/GROUP1"):
            offset, limit = body.get("offset", 0), body.get("limit", 25)
            self._json(
                {
                    "totalTransactionsCount": len(ROWS),
                    "transactionSummaries": ROWS[offset : offset + limit],
                }
            )
        elif self.path.endswith("/GROUP1/initiateReportDownload"):
            job_id = f"job{len(self.jobs)}"
            assert body["downloadJobType"] == "PDFBulkDownload"
            [id_filter] = body["transactionsSearchRequest"]["filterValues"]["id"]
            ref = {
                "stmt-A": "1AAA-0000-AAAA",
                "stmt-B": "1BBB-0000-BBBB",
                "stmt-C": "11KC-0000-AAAA",
                "stmt-D": "1DDD-0000-DDDD",
            }
            prefix = {"INVOICE": "AmazonBusiness_Invoice_", "CREDITS": "AmazonBusiness_CreditMemo_"}
            for i in id_filter["value"]:  # the type must match what the id is
                assert (id_filter["type"] == "CREDITS") == (i == "stmt-C")
            files = {
                f"{prefix[id_filter['type']]}{ref[i]}.pdf": self.pdf for i in id_filter["value"]
            }
            self.jobs[job_id] = {"polls": 0, "zip": _zip(files)}
            self._json({"jobId": job_id, "status": "PENDING"})
        else:
            self._send(b"{}", status=404)


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeAmazon)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    monkeypatch.setattr(amazon_api, "BASE_URL", base)
    monkeypatch.setattr(amazon_api, "INVOICES_URL", f"{base}/b2b/invoices")
    monkeypatch.setattr(time, "sleep", lambda s: None)
    yield base
    srv.shutdown()


def test_fetch_end_to_end(server: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AOI_DATA_DIR", str(tmp_path))
    settings = Settings.from_env()
    settings.storage_state_path.write_text('{"cookies": [], "origins": []}')

    result = fetch.fetch(settings, log=lambda _: None)

    assert not result.errors
    assert len(result.entries) == 4
    assert json.loads(settings.ledger_path.read_text())[0]["id"] == "1AAA-0000-AAAA"
    names = sorted(p.name for p in result.new_files)
    assert names == sorted(
        [
            "AmazonBusiness_CreditMemo_11KC-0000-AAAA.pdf",
            "AmazonBusiness_Invoice_1AAA-0000-AAAA.pdf",
            "AmazonBusiness_Invoice_1BBB-0000-BBBB.pdf",
            "Payment 261115-000000-aaaaaa receipt.pdf",
            "261115-000000-aaaaaa detail.pdf",
        ]
    )
    folder = settings.documents_dir / "payments" / "261115-000000-aaaaaa"
    assert (folder / "receipt.json").exists()
    assert (folder / "Payment 261115-000000-aaaaaa receipt.pdf").read_bytes().startswith(b"%PDF")
    assert fetch.load_details(settings.documents_dir) == {
        "261115-000000-aaaaaa": ["1AAA-0000-AAAA", "1BBB-0000-BBBB"]
    }
    assert (folder / "261115-000000-aaaaaa detail.pdf").read_bytes().startswith(b"%PDF")
    # every direct API call reused the page's CSRF header
    assert FakeAmazon.seen_csrf and all(h == CSRF for h in FakeAmazon.seen_csrf)

    # second run downloads nothing new
    again = fetch.fetch(settings, log=lambda _: None)
    assert again.new_files == []
