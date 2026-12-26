"""The checklist window's server: who may talk to it, and what its buttons do."""

from __future__ import annotations

import http.client
import json
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from amazon_orders_invoices import browser, signing, status, web
from amazon_orders_invoices.amazon_api import NotSignedInError
from amazon_orders_invoices.config import Settings
from tests.test_signing import NEW, PAID, UNPAID, make_invoice, name, setup, snapshot

__all__ = ["setup"]


class Client:
    def __init__(self, server: web.Server) -> None:
        self.server = server
        self.headers = {
            "Host": server.address,
            "Cookie": f"{server.cookie}={server.secret}",
            "Origin": f"http://{server.address}",
            "Content-Type": "application/json",
        }

    def raw(
        self, method: str, path: str, body: object = None, **changes: str | None
    ) -> tuple[int, bytes, http.client.HTTPMessage]:
        headers = dict(self.headers)
        for key, value in changes.items():
            headers.pop(key.replace("_", "-"), None)
            if value is not None:
                headers[key.replace("_", "-")] = value
        conn = http.client.HTTPConnection(web.HOST, self.server.server_port, timeout=10)
        conn.putrequest(method, path, skip_host=True)
        data = json.dumps(body).encode() if body is not None else b""
        for key, value in headers.items():
            conn.putheader(key, value)
        conn.putheader("Content-Length", str(len(data)))
        conn.endheaders(data)
        reply = conn.getresponse()
        result = reply.status, reply.read(), reply.headers
        conn.close()
        return result

    def get(self, path: str) -> Any:
        code, body, _ = self.raw("GET", path)
        assert code == 200, body
        return json.loads(body)

    def do(self, path: str, body: object) -> dict[str, Any]:
        """Press a button and wait for the job to finish."""
        code, reply, _ = self.raw("POST", path, body)
        assert code == 200, reply
        return self.finish()

    def finish(self) -> dict[str, Any]:
        end = time.monotonic() + 20
        while time.monotonic() < end:
            job: dict[str, Any] = self.get("/api/job")["job"]
            if not job["running"]:
                return job
            time.sleep(0.02)
        raise AssertionError("job never finished")

    def row(self, ref: str) -> dict[str, Any]:
        rows = self.get("/api/state?refresh=1")["rows"]
        found: dict[str, Any] = next(r for r in rows if r["ref"] == ref)
        return found


@pytest.fixture
def client(setup: tuple[Path, Path]) -> Iterator[Client]:
    server = web.Server(web.App(Settings.from_env()))
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    yield Client(server)
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize(
    "changes",
    [
        {"Cookie": None},
        {"Cookie": "aoi_1=guess"},
        {"Host": "evil.example"},
        {"Sec_Fetch_Site": "cross-site"},
        {"Sec_Fetch_Site": "same-site"},
    ],
)
def test_strangers_get_nothing(client: Client, changes: dict[str, str | None]) -> None:
    for path in ("/", "/api/state", f"/pdf/invoice/{PAID}"):
        code, body, _ = client.raw("GET", path, **changes)
        assert code == 403 and PAID.encode() not in body
    assert client.raw("POST", "/api/sign", {"refs": [PAID]}, **changes)[0] == 403


@pytest.mark.parametrize(
    "changes",
    [{"Origin": "http://evil.example"}, {"Origin": None}, {"Content_Type": "text/plain"}],
)
def test_buttons_only_work_from_the_page(client: Client, changes: dict[str, str | None]) -> None:
    assert client.raw("POST", "/api/sign", {"refs": [PAID]}, **changes)[0] == 403
    assert client.get("/api/job")["job"] is None


def test_launch_link_sets_a_strict_cookie(client: Client) -> None:
    path = client.server.launch_url.split(client.server.address)[1]
    code, _, headers = client.raw("GET", path, Cookie=None)
    assert code == 303 and headers["Location"] == "/"
    assert "HttpOnly" in headers["Set-Cookie"] and "SameSite=Strict" in headers["Set-Cookie"]
    assert client.raw("GET", "/?key=wrong", Cookie=None)[0] == 403


def test_page_and_pdfs(client: Client, setup: tuple[Path, Path]) -> None:
    for path in ("/", "/app.js", "/app.css"):
        assert client.raw("GET", path)[0] == 200
    client.get("/api/state")
    code, body, headers = client.raw("GET", f"/pdf/invoice/{NEW}")
    assert code == 200 and body.startswith(b"%PDF")
    assert headers["Content-Type"] == "application/pdf"
    for path in ("/pdf/invoice/..%2F..%2Fledger.json", "/pdf/invoice/", "/pdf/x/y", "/ledger.json"):
        assert client.raw("GET", path)[0] == 404


def test_rows_show_where_each_invoice_stands(client: Client) -> None:
    paid, unpaid, new = client.row(PAID), client.row(UNPAID), client.row(NEW)
    assert paid["filed"] and paid["payment"] == "P1" and paid["place"][-1] == "Payment - P1"
    assert unpaid["filed"] and unpaid["place"] == ["Unpaid invoices"]
    assert new["downloaded"] and not new["filed"] and new["target"] == "Unpaid invoices"
    assert {r["signed"] for r in (paid, unpaid, new)} == {"unsigned"}


def test_paid_invoice_needs_to_move(client: Client, setup: tuple[Path, Path]) -> None:
    _, data = setup
    rows = json.loads((data / "ledger.json").read_text())
    for r in rows:
        if r["id"] == UNPAID:
            r["status"] = "PAYMENT_PROCESSING"
    (data / "ledger.json").write_text(json.dumps(rows))
    row = client.row(UNPAID)
    assert row["in_drive"] and not row["filed"]
    assert row["target"] == f"Payments Processing / {UNPAID}"


def test_file_then_sign(client: Client, setup: tuple[Path, Path]) -> None:
    root, data = setup
    before = snapshot(root)
    plan = client.get("/api/plan")
    assert [d["name"] for d in plan["documents"]] == [name(NEW)]
    assert snapshot(root) == before  # a preview changes nothing

    job = client.do("/api/sign", {"refs": [NEW]})  # not in Drive yet
    assert "not filed" in job["problems"][0]

    assert client.do("/api/file", {"plan": plan["id"]})["message"].startswith("Filed 1 PDF")
    assert client.row(NEW)["filed"]
    assert client.get("/api/state")["plan"]["changes"] == 0

    job = client.do("/api/sign", {"refs": [NEW, "9ZZZ-0000-ZZZZ"]})
    assert job["message"].startswith("Signed 1 invoice") and len(job["problems"]) == 1
    assert client.row(NEW)["signed"] == "signed"
    assert client.row(UNPAID)["signed"] == "unsigned"
    assert not signing.is_signed(data / "originals" / name(NEW))


def test_changed_plan_is_not_filed(client: Client, setup: tuple[Path, Path]) -> None:
    root, _ = setup
    plan = client.get("/api/plan")
    (root / "Unpaid invoices" / name(UNPAID)).unlink()
    before = snapshot(root)
    job = client.do("/api/file", {"plan": plan["id"]})
    assert job["changed"] and "Nothing was filed" in job["error"]
    assert snapshot(root) == before


def test_locked_pdf_is_reported(
    client: Client, setup: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = setup
    real = Path.replace

    def replace(self: Path, target: Path) -> Path:
        if UNPAID in str(target):
            raise PermissionError("in use by another program")
        return real(self, target)

    monkeypatch.setattr(Path, "replace", replace)
    job = client.do("/api/sign", {"refs": [UNPAID, PAID]})
    assert job["message"].startswith("Signed 1 invoice")
    assert "in use" in job["problems"][0]
    assert not list(root.rglob("*.tmp"))


def test_missing_drive_folder(client: Client, setup: tuple[Path, Path]) -> None:
    root, _ = setup
    root.rename(root.with_name("gone"))
    state = client.get("/api/state?refresh=1")
    assert not state["drive"]["ok"] and state["rows"] == []
    assert "Folder not found" in client.do("/api/file", {"plan": ""})["error"]
    assert not root.exists()


def test_no_signature(client: Client) -> None:
    client.server.app.settings = Settings(
        client.server.app.settings.data_dir, client.server.app.settings.output_dir, True
    )
    assert "AOI_SIGNATURE" in client.get("/api/state")["signature_problem"]
    assert "AOI_SIGNATURE" in client.do("/api/sign", {"refs": [PAID]})["error"]


def test_expired_login(client: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    def fetch(*args: object, **kwargs: object) -> None:
        raise NotSignedInError("expired")

    monkeypatch.setattr(web, "fetch", fetch)
    assert "expired" in client.do("/api/fetch", {})["error"]
    assert client.get("/api/job")["login"] == "expired"


class FakePage:
    url = "https://www.amazon.com/ap/signin"

    def is_closed(self) -> bool:
        return False

    def wait_for_timeout(self, ms: float) -> None:
        time.sleep(0.01)


def test_login_waits_for_the_button_and_blocks_other_jobs(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = FakePage()

    def login(settings: Settings, wait: Callable[[Any], None]) -> Path:
        wait(page)
        return settings.storage_state_path

    monkeypatch.setattr(browser, "login", login)
    assert client.raw("POST", "/api/login", {})[0] == 200
    assert client.raw("POST", "/api/fetch", {})[0] == 409
    client.raw("POST", "/api/login/done", {})
    end = time.monotonic() + 5
    while "still shows" not in client.get("/api/job")["job"]["message"]:
        assert time.monotonic() < end
    page.url = "https://www.amazon.com/gp/css/order-history"
    assert client.do("/api/login/done", {})["message"] == "Logged in to Amazon."
    assert client.get("/api/job")["login"] == "saved"

    assert client.raw("POST", "/api/login", {})[0] == 200
    assert client.do("/api/login/cancel", {})["message"] == "Login cancelled."


def test_unchanged_pdfs_are_not_read_again(
    setup: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = setup
    settings = Settings.from_env()
    first = status.take(settings).data["rows"]
    read: list[str] = []
    real = signing.state

    def spy(pdf: Path) -> signing.State:
        read.append(pdf.name)
        return real(pdf)

    monkeypatch.setattr(signing, "state", spy)
    assert status.take(settings).data["rows"] == first and read == []
    make_invoice(root / "Unpaid invoices" / name(UNPAID), initials=True)
    rows = {r["ref"]: r["signed"] for r in status.take(settings).data["rows"]}
    assert read == [name(UNPAID)] and rows[UNPAID] == "marked"


def test_second_launch_reuses_the_first(
    client: Client, setup: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, data = setup
    (data / "window.json").write_text(json.dumps({"url": client.server.launch_url}))
    opened: list[str] = []
    monkeypatch.setattr(web, "open_page", opened.append)
    web.serve(Settings.from_env(), log=lambda _: None)
    assert opened == [client.server.launch_url]
