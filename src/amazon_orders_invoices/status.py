"""Where every invoice stands (downloaded, filed, signed), for the checklist window. Read-only."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from amazon_orders_invoices import filing, signing
from amazon_orders_invoices.config import Settings
from amazon_orders_invoices.fetch import (
    detail_pdf_name,
    load_details,
    load_ledger,
    receipt_pdf_name,
)
from amazon_orders_invoices.filing import Action
from amazon_orders_invoices.matching import MatchResult, match_payments
from amazon_orders_invoices.models import Kind, LedgerEntry, Stage

NOT_DOWNLOADED = "Not downloaded yet"
NOT_IN_DRIVE = "On this PC, not in Drive yet"


class PdfStates:
    """Remembers each PDF's signing state, so unchanged files aren't read from Drive again."""

    def __init__(self, path: Path) -> None:
        self._path = path
        try:
            self._known: dict[str, str] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self._known = {}
        self._used: dict[str, str] = {}

    def get(self, pdf: Path) -> str:
        try:
            info = pdf.stat()
            key = f"{pdf.name}|{info.st_size}|{info.st_mtime_ns}"
            found = self._known.get(key) or signing.state(pdf).value
        except Exception:  # locked, half-synced or damaged: show it, and look again next time
            return "unreadable"
        self._used[key] = found
        return found

    def save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(self._used), encoding="utf-8")


@dataclass
class Snapshot:
    data: dict[str, Any]  # sent to the page
    actions: list[Action] = field(default_factory=list)
    plan_id: str = ""
    files: dict[tuple[str, str], Path] = field(default_factory=dict)  # (kind, reference) -> PDF


def plan_id(actions: list[Action]) -> str:
    """Changes whenever any planned change does."""
    text = "\n".join(repr((a.verb, str(a.target), str(a.source), a.text)) for a in actions)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _find(files: list[Path], reference: str, prefix: str = "") -> Path | None:
    return next((f for f in files if reference in f.name and f.name.startswith(prefix)), None)


def _relative(path: Path, root: Path) -> list[str]:
    return list(path.relative_to(root).parts) if path.is_relative_to(root) else [str(path)]


def _payments(
    matched: MatchResult, settings: Settings, filed: list[Path], files: dict[tuple[str, str], Path]
) -> list[dict[str, Any]]:
    root = settings.output_dir
    folders = sorted(d for d in root.rglob("*") if d.is_dir())
    out = []
    for m in matched.matches:
        pid = m.payment.reference
        if not pid:
            continue
        cached = settings.documents_dir / "payments" / pid
        receipt = _find(filed, pid, "Payment") or cached / receipt_pdf_name(pid)
        detail = (
            _find(filed, f"{pid} detail")
            or _find(filed, f"{pid} Invoices")
            or cached / detail_pdf_name(pid)
        )
        for kind, path in (("receipt", receipt), ("detail", detail)):
            if path.is_file():
                files[kind, pid] = path
        folder = next((d for d in folders if pid in d.name), None)
        out.append(
            {
                "id": pid,
                "amount": str(m.payment.amount or ""),
                "invoiced": str(m.invoiced_total),
                "balanced": m.balanced,
                "sent": str(m.payment.issued or ""),
                "applied": str(m.payment.closed_date or ""),
                "folder": _relative(folder, root) if folder else None,
                "receipt": ("receipt", pid) in files,
                "detail": ("detail", pid) in files,
            }
        )
    return out


def take(settings: Settings) -> Snapshot:
    """Compare the last fetch with what's on disk and in the Drive folder."""
    root, documents = settings.output_dir, settings.documents_dir
    fetched = settings.ledger_path.exists()
    data: dict[str, Any] = {
        "drive": {"ok": root.is_dir(), "path": str(root)},
        "fetched": None,
        "rows": [],
        "payments": [],
        "not_invoiced": 0,
        "plan": {"id": "", "changes": 0},
    }
    if fetched:
        when = datetime.fromtimestamp(settings.ledger_path.stat().st_mtime)
        data["fetched"] = when.astimezone().isoformat(timespec="seconds")
    if not fetched or not root.is_dir():
        return Snapshot(data)

    entries = load_ledger(settings)
    matched = match_payments(entries, load_details(documents))
    actions = filing.changes_only(filing.build_plan(root, documents, entries, matched).actions)
    moves = {a.source: a.target for a in actions if a.verb == "move" and a.source}
    copies = [a.target for a in actions if a.verb == "copy"]
    filed = sorted(root.rglob("*.pdf"))
    cache_dir = documents / "invoices"
    cached = sorted(cache_dir.iterdir()) if cache_dir.is_dir() else []
    paid_by: dict[str, str] = {}
    for m in matched.matches:
        for doc in [*m.invoices, *m.credits]:
            if doc.reference and m.payment.reference:
                paid_by[doc.reference] = m.payment.reference

    files: dict[tuple[str, str], Path] = {}
    states = PdfStates(settings.data_dir / "pdf_states.json")

    def row(e: LedgerEntry, ref: str) -> dict[str, Any]:
        in_drive = _find(filed, ref, "AmazonBusiness_")
        path = in_drive or _find(cached, ref)
        target = moves.get(in_drive) if in_drive else _find(copies, ref)
        if in_drive:
            place = _relative(in_drive.parent, root)
            if place[-1:] == [ref]:  # Payments Processing/<invoice>/ holds just this invoice
                place = place[:-1]
        else:
            place = [NOT_IN_DRIVE if path else NOT_DOWNLOADED]
        if path:
            files["invoice", ref] = path
        is_invoice = e.kind is Kind.INVOICE
        return {
            "ref": ref,
            "kind": "invoice" if is_invoice else "credit",
            "orders": e.order_ids,
            "multiple": e.multiple_orders,
            "amount": str(e.amount or ""),
            "issued": str(e.issued or ""),
            "due": str(e.due_date or ""),
            "stage": "paid" if ref in paid_by else e.stage.value,
            "payment": paid_by.get(ref),
            "place": place,
            "downloaded": path is not None,
            "available": e.pdf_available,
            "filed": in_drive is not None and target is None,
            "in_drive": in_drive is not None,
            "target": " / ".join(_relative(target.parent, root)) if target else None,
            "signed": states.get(path) if path and is_invoice else None,
            "version": path.stat().st_mtime_ns if path else 0,
        }

    data["rows"] = [
        row(e, e.reference)
        for e in entries
        if e.reference
        and (
            (e.kind is Kind.INVOICE and e.stage is not Stage.NOT_INVOICED)
            or e.kind is Kind.CREDIT_MEMO
        )
    ]
    data["payments"] = _payments(matched, settings, filed, files)
    data["not_invoiced"] = sum(
        e.kind is Kind.INVOICE and e.stage is Stage.NOT_INVOICED for e in entries
    )
    pid = plan_id(actions)
    data["plan"] = {"id": pid, "changes": len(actions)}
    states.save()
    return Snapshot(data, actions, pid, files)


def describe_plan(snapshot: Snapshot, root: Path) -> dict[str, Any]:
    """Every planned change, for the filing preview."""

    def show(path: Path) -> str:
        return " / ".join(_relative(path, root)) or root.name

    documents, other = [], []
    for a in snapshot.actions:
        if a.verb in ("copy", "move") and a.source:
            origin = show(a.source.parent) if a.verb == "move" else "Downloads on this PC"
            documents.append({"name": a.target.name, "from": origin, "to": show(a.target.parent)})
        elif a.verb == "write":
            other.append(f"{'Update' if a.target.exists() else 'Create'} {show(a.target)}")
        elif a.verb == "rmdir":
            other.append(f"Remove empty folder {show(a.target)}")
    return {"id": snapshot.plan_id, "documents": documents, "other": other}
