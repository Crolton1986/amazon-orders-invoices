"""The checklist window: a page served only to this PC, with buttons for each step.

Every run makes a new secret. The launcher opens the page with it, the page keeps it as a
strict cookie, and nothing is served without it. Requests must also name this exact address
and come from this page, so other websites can't read invoices or press buttons.
"""

from __future__ import annotations

import contextlib
import hmac
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from playwright.sync_api import Page

from amazon_orders_invoices import browser, filing, signing, status
from amazon_orders_invoices.amazon_api import NotSignedInError
from amazon_orders_invoices.config import Settings
from amazon_orders_invoices.fetch import fetch
from amazon_orders_invoices.site import is_signin_url

HOST = "127.0.0.1"
MAX_BODY = 1_000_000
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
}


class JobError(RuntimeError):
    """A problem to show the user as is."""


class BusyError(RuntimeError):
    pass


@dataclass
class Job:
    name: str
    id: int
    running: bool = True
    message: str = ""
    error: str = ""
    problems: list[str] = field(default_factory=list)
    changed: bool = False  # the filing plan no longer matches the preview


class App:
    """What the buttons do. One job runs at a time, each on its own thread."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.login = "saved" if settings.storage_state_path.exists() else "none"
        self.job: Job | None = None
        self._start = threading.Lock()
        self._disk = threading.Lock()  # held while reading or changing invoice files
        self._snapshot: status.Snapshot | None = None
        self._answered = threading.Event()
        self._cancelled = False

    # ---- reading -----------------------------------------------------------
    def snapshot(self, *, refresh: bool = False) -> status.Snapshot:
        busy = self.job is not None and self.job.running
        if self._snapshot is not None and (busy or not refresh):
            return self._snapshot
        with self._disk:
            self._snapshot = status.take(self.settings)
            return self._snapshot

    def signature_problem(self) -> str:
        if not self.settings.signature:
            return "No signature set. Add AOI_SIGNATURE to .env, then reopen this window."
        try:
            signing.Signature(self.settings.signature, self.settings.signature_style)
        except signing.SigningError as exc:
            return f"Can't use the signature settings in .env: {exc}"
        return ""

    def job_state(self) -> dict[str, Any]:
        return {"login": self.login, "job": asdict(self.job) if self.job else None}

    def state(self, *, refresh: bool = False) -> dict[str, Any]:
        data = self.snapshot(refresh=refresh).data
        return {**data, "signature_problem": self.signature_problem(), **self.job_state()}

    def plan(self) -> dict[str, Any]:
        return status.describe_plan(self.snapshot(refresh=True), self.settings.output_dir)

    # ---- jobs --------------------------------------------------------------
    def start(self, name: str, work: Callable[[Job], None]) -> None:
        with self._start:
            if self.job and self.job.running:
                raise BusyError("Something is already running. Wait for it to finish.")
            job = self.job = Job(name, (self.job.id if self.job else 0) + 1)
        threading.Thread(target=self._run, args=(job, work), daemon=True).start()

    def _run(self, job: Job, work: Callable[[Job], None]) -> None:
        try:
            work(job)
        except JobError as exc:
            job.error = str(exc)
        except Exception as exc:
            first_line = (str(exc).strip().splitlines() or [""])[0]
            job.error = f"{type(exc).__name__}: {first_line}"
        if job.name != "login":
            try:
                with self._disk:
                    self._snapshot = status.take(self.settings)
            except Exception as exc:
                job.problems.append(f"Couldn't refresh the list: {exc}")
        job.running = False

    def start_login(self) -> None:
        def wait(page: Page) -> None:
            while True:
                if self._cancelled:
                    raise JobError("Login cancelled.")
                if page.is_closed():
                    raise JobError("The Amazon window was closed before the login was saved.")
                if self._answered.is_set():
                    if not is_signin_url(page.url):
                        return
                    self._answered.clear()
                    job_message(
                        "Amazon still shows its sign-in page. Finish there, then try again."
                    )
                with contextlib.suppress(Exception):  # closed mid-wait: caught on the next pass
                    page.wait_for_timeout(250)

        def job_message(text: str) -> None:
            if self.job:
                self.job.message = text

        def work(job: Job) -> None:
            browser.login(self.settings, wait)
            self.login = "saved"
            job.message = "Logged in to Amazon."

        # Reset inside the job, so a refused second login can't disturb the first.
        def fresh(job: Job) -> None:
            self._answered.clear()
            self._cancelled = False
            try:
                work(job)
            except JobError:
                if not self._cancelled:
                    raise
                job.message = "Login cancelled."

        self.start("login", fresh)

    def finish_login(self, *, cancel: bool) -> None:
        self._cancelled = cancel
        self._answered.set()

    def start_fetch(self) -> None:
        def work(job: Job) -> None:
            def log(text: str) -> None:
                job.message = text.strip()

            try:
                with self._disk:  # printing receipts to PDF needs a hidden browser
                    result = fetch(replace(self.settings, headless=True), log=log)
            except NotSignedInError as exc:
                self.login = "expired"
                raise JobError("Your Amazon login expired. Log in, then fetch again.") from exc
            self.login = "ok"
            n = len(result.new_files)
            job.problems = result.errors
            job.message = f"Downloaded {n} new PDF{'' if n == 1 else 's'}." if n else "No new PDFs."

        self.start("fetch", work)

    def start_file(self, plan_id: str) -> None:
        def work(job: Job) -> None:
            job.message = "Filing into Google Drive..."
            with self._disk:
                now = status.take(self.settings)
                if not now.data["drive"]["ok"]:
                    raise JobError(f"Folder not found: {self.settings.output_dir}")
                if now.plan_id != plan_id:
                    job.changed = True
                    raise JobError("Something changed since the preview. Nothing was filed.")
                try:
                    filing.apply(now.actions)
                except OSError as exc:
                    raise JobError(
                        f"Filing stopped partway: {exc}. Fix that, then preview again to finish."
                    ) from exc
            n = sum(a.verb in ("copy", "move") for a in now.actions)
            job.message = f"Filed {n} PDF{'' if n == 1 else 's'} into Google Drive."

        self.start("file", work)

    def start_sign(self, refs: list[str]) -> None:
        def work(job: Job) -> None:
            problem = self.signature_problem()
            if problem or not self.settings.signature:
                raise JobError(problem)
            signature = signing.Signature(self.settings.signature, self.settings.signature_style)
            root = self.settings.output_dir
            with self._disk:
                now = status.take(self.settings)
                filed = {
                    r["ref"] for r in now.data["rows"] if r["kind"] == "invoice" and r["in_drive"]
                }
                wanted = list(dict.fromkeys(refs))
                problems = [f"{r}: not filed in Drive yet" for r in wanted if r not in filed]
                targets = signing.find_targets(
                    root, self.settings.documents_dir, [r for r in wanted if r in filed]
                )
                report = signing.Report()
                for i, paths in enumerate(targets.values(), 1):
                    job.message = f"Signing {i} of {len(targets)}..."
                    one = signing.sign_all(paths, signature, self.settings.originals_dir)
                    report.done += one.done
                    report.already += one.already
                    report.marked += one.marked
                    problems += one.problems
            n = len(report.done)
            job.message = f"Signed {n} invoice{'' if n == 1 else 's'}."
            if report.already:
                job.message += f" {report.already} already signed."
            if report.marked:
                job.message += f" {len(report.marked)} skipped, initialed by hand."
            job.problems = problems

        self.start("sign", work)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, app: App) -> None:
        super().__init__((HOST, 0), Handler)
        self.app = app
        self.secret = secrets.token_urlsafe(32)
        self.address = f"{HOST}:{self.server_port}"
        self.cookie = f"aoi_{self.server_port}"

    @property
    def launch_url(self) -> str:
        return f"http://{self.address}/?key={self.secret}"


class Handler(BaseHTTPRequestHandler):
    server: Server

    def log_message(self, format: str, *args: object) -> None:
        pass  # addresses hold the launch secret and invoice numbers

    # ---- replies -----------------------------------------------------------
    def _send(
        self, body: bytes, ctype: str, code: int = 200, extra: dict[str, str] | None = None
    ) -> None:
        self.send_response(code)
        headers = {
            "Content-Type": ctype,
            "Content-Length": str(len(body)),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Cross-Origin-Resource-Policy": "same-origin",
            "Content-Security-Policy": "default-src 'self'; frame-ancestors 'self'; "
            "base-uri 'none'; form-action 'none'",
            **(extra or {}),
        }
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        with contextlib.suppress(ConnectionError):  # the page was closed or reloaded
            self.wfile.write(body)

    def _json(self, data: object, code: int = 200) -> None:
        self._send(json.dumps(data).encode("utf-8"), "application/json", code)

    def _text(self, text: str, code: int) -> None:
        self._send(text.encode("utf-8"), "text/plain; charset=utf-8", code)

    # ---- who is asking -----------------------------------------------------
    def _allowed(self) -> bool:
        if self.headers.get("Host") != self.server.address:
            return False
        if self.headers.get("Sec-Fetch-Site", "none") not in ("same-origin", "none"):
            return False
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", "")).get(self.server.cookie)
        except CookieError:
            return False
        return cookie is not None and hmac.compare_digest(
            cookie.value.encode(), self.server.secret.encode()
        )

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        key = query.get("key", [""])[0]
        if (
            url.path == "/"
            and key
            and self.headers.get("Host") == self.server.address
            and hmac.compare_digest(key.encode(), self.server.secret.encode())
        ):
            cookie = f"{self.server.cookie}={self.server.secret}; Path=/; HttpOnly; SameSite=Strict"
            self._send(b"", "text/plain", 303, {"Location": "/", "Set-Cookie": cookie})
            return
        if not self._allowed():
            self._text("Open this window with 'Amazon invoices.cmd'.", 403)
            return
        app = self.server.app
        try:
            if url.path in ASSETS:
                name, ctype = ASSETS[url.path]
                self._send((files("amazon_orders_invoices") / "ui" / name).read_bytes(), ctype)
            elif url.path == "/api/state":
                self._json(app.state(refresh="refresh" in query))
            elif url.path == "/api/job":
                self._json(app.job_state())
            elif url.path == "/api/plan":
                self._json(app.plan())
            elif url.path.startswith("/pdf/"):
                self._pdf(url.path)
            else:
                self._text("Not found", 404)
        except Exception as exc:
            self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)

    def _pdf(self, path: str) -> None:
        """Only files the last look at the disk listed, looked up by number, never by path."""
        parts = [unquote(p) for p in path.split("/")[2:]]
        found = (
            self.server.app.snapshot().files.get((parts[0], parts[1])) if len(parts) == 2 else None
        )
        if found is None:
            self._text("No such PDF.", 404)
            return
        try:
            body = found.read_bytes()
        except OSError:
            self._text("This PDF was moved or can't be read. Refresh the list and try again.", 404)
            return
        name = "".join(
            c if c.isascii() and c.isprintable() and c not in '"\\' else "_" for c in found.name
        )
        self._send(body, "application/pdf", 200, {
            "Content-Disposition": f'inline; filename="{name}"',
            "Content-Security-Policy": "frame-ancestors 'self'",
        })  # fmt: skip

    def do_POST(self) -> None:
        if (
            not self._allowed()
            or self.headers.get("Origin") != f"http://{self.server.address}"
            or self.headers.get_content_type() != "application/json"
        ):
            self._json({"error": "Not allowed."}, 403)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= MAX_BODY:
                raise ValueError("bad size")
            body = json.loads(self.rfile.read(size))
            self._act(urlsplit(self.path).path, body)
        except BusyError as exc:
            self._json({"error": str(exc)}, 409)
        except (ValueError, KeyError, TypeError):
            self._json({"error": "Bad request."}, 400)

    def _act(self, path: str, body: dict[str, Any]) -> None:
        app = self.server.app
        if path == "/api/login":
            app.start_login()
        elif path == "/api/login/done":
            app.finish_login(cancel=False)
        elif path == "/api/login/cancel":
            app.finish_login(cancel=True)
        elif path == "/api/fetch":
            app.start_fetch()
        elif path == "/api/file":
            app.start_file(str(body["plan"]))
        elif path == "/api/sign":
            refs = body["refs"]
            if not isinstance(refs, list) or not all(isinstance(r, str) for r in refs):
                raise ValueError("refs")
            app.start_sign(refs)
        else:
            self._json({"error": "Not found"}, 404)
            return
        self._json(app.job_state())


# ---- launching -------------------------------------------------------------
def _chrome() -> str | None:
    folders = [os.environ.get(v) for v in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    for folder in folders:
        if folder:
            exe = Path(folder) / "Google" / "Chrome" / "Application" / "chrome.exe"
            if exe.is_file():
                return str(exe)
    return shutil.which("google-chrome") or shutil.which("chrome")


def open_page(url: str) -> None:
    """Open url in its own Chrome window, or the default browser if Chrome isn't there."""
    chrome = _chrome()
    if chrome:
        with contextlib.suppress(OSError):
            subprocess.Popen(
                [chrome, f"--app={url}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            return
    webbrowser.open(url)


def _already_open(record: Path) -> str | None:
    """The launch address of a window that is still running, so two never work at once."""
    try:
        url = str(json.loads(record.read_text(encoding="utf-8"))["url"])
        parts = urlsplit(url)
        if parts.hostname != HOST or parts.port is None:
            return None
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor()
        )
        with opener.open(url, timeout=3) as reply:
            return url if reply.status == 200 else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def serve(
    settings: Settings, *, open_window: bool = True, log: Callable[[str], None] = print
) -> None:
    record = settings.data_dir / "window.json"
    running = _already_open(record)
    if running:
        log("The window is already running. Opening it again.")
        if open_window:
            open_page(running)
        return
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    server = Server(App(settings))
    record.touch(mode=0o600)
    record.write_text(json.dumps({"url": server.launch_url}), encoding="utf-8")
    log("Amazon invoices is running. Keep this window open while you use it.")
    log(f"If nothing opened, paste this into Chrome: {server.launch_url}")
    if sys.stdout:
        sys.stdout.flush()
    if open_window:
        open_page(server.launch_url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log("Stopped.")
    finally:
        server.server_close()
        record.unlink(missing_ok=True)
