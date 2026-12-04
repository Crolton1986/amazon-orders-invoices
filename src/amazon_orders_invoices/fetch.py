"""Pull the ledger and download any documents not already on disk."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from amazon_orders_invoices.amazon_api import (
    AmazonBusinessClient,
    ApiError,
    detail_application_id,
    open_client,
)
from amazon_orders_invoices.config import Settings
from amazon_orders_invoices.models import Kind, LedgerEntry, Stage


@dataclass
class FetchResult:
    entries: list[LedgerEntry]
    new_files: list[Path] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def load_ledger(settings: Settings) -> list[LedgerEntry]:
    rows = json.loads(settings.ledger_path.read_text(encoding="utf-8"))
    return [LedgerEntry.from_api(r) for r in rows]


def receipt_pdf_name(payment_id: str) -> str:
    return f"Payment {payment_id} receipt.pdf"


DETAIL_JSON = "detail.json"


def detail_pdf_name(payment_id: str) -> str:
    return f"{payment_id} detail.pdf"


def load_details(documents_dir: Path) -> dict[str, list[str]]:
    """payment id -> invoice / credit memo references, from saved application details."""
    out: dict[str, list[str]] = {}
    payments = documents_dir / "payments"
    if payments.is_dir():
        for f in payments.glob(f"*/{DETAIL_JSON}"):
            rows = json.loads(f.read_text(encoding="utf-8"))
            out[f.parent.name] = [r["reference"] for r in rows]
    return out


def has_document(folder: Path, reference: str) -> bool:
    return folder.is_dir() and any(reference in p.name for p in folder.iterdir())


def _save(folder: Path, filename: str, content: bytes) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / Path(filename).name  # never trust a path from a zip
    path.write_bytes(content)
    return path


def download_missing(
    client: AmazonBusinessClient,
    entries: list[LedgerEntry],
    documents_dir: Path,
    log: Callable[[str], None] = print,
) -> tuple[list[Path], list[str]]:
    invoices_dir = documents_dir / "invoices"
    payments_dir = documents_dir / "payments"
    new_files: list[Path] = []
    errors: list[str] = []

    wanted = [
        e
        for e in entries
        if e.kind in (Kind.INVOICE, Kind.CREDIT_MEMO)
        and e.reference
        and e.statement_id
        and e.pdf_available
        and not has_document(invoices_dir, e.reference)
    ]
    if wanted:
        log(f"Downloading {len(wanted)} invoice/credit memo PDFs...")
        for kind in (Kind.INVOICE, Kind.CREDIT_MEMO):
            ids = [e.statement_id for e in wanted if e.kind is kind and e.statement_id]
            if not ids:
                continue
            try:
                for doc in client.invoice_pdfs(ids, kind.value):
                    new_files.append(_save(invoices_dir, doc.filename, doc.content))
            except ApiError as exc:
                errors.append(f"{kind.name.lower()} PDFs: {exc}")
        missing = [
            e.reference
            for e in wanted
            if e.reference and not has_document(invoices_dir, e.reference)
        ]
        if missing:
            errors.append(f"no PDF returned for: {', '.join(missing)}")

    for p in entries:
        if p.kind is not Kind.PAYMENT or p.stage is not Stage.PAID or not p.reference:
            continue
        folder = payments_dir / p.reference
        receipt_pdf = folder / receipt_pdf_name(p.reference)
        detail_pdf = folder / detail_pdf_name(p.reference)
        if receipt_pdf.exists() and (folder / DETAIL_JSON).exists():
            continue
        need = [
            n
            for n, f in (("receipt", receipt_pdf), ("detail", folder / DETAIL_JSON))
            if not f.exists()
        ]
        log(f"Payment {p.reference}: getting {' and '.join(need)}...")
        try:
            receipt_json = folder / "receipt.json"
            if receipt_json.exists():
                receipt = json.loads(receipt_json.read_text(encoding="utf-8"))
            else:
                receipt = client.receipt(p.reference)
                _save(folder, receipt_json.name, json.dumps(receipt, indent=2).encode())
            if not receipt_pdf.exists():
                new_files.append(_save(folder, receipt_pdf.name, client.receipt_pdf(p.reference)))
            app_id = detail_application_id(receipt)
            if app_id:
                pdf, rows = client.application_detail(p.reference, app_id)
                new_files.append(_save(folder, detail_pdf.name, pdf))
                if rows:
                    detail = [
                        {"kind": r.kind, "reference": r.reference, "amount": r.amount} for r in rows
                    ]
                    _save(folder, DETAIL_JSON, json.dumps(detail, indent=2).encode())
                else:
                    errors.append(f"payment {p.reference}: no invoices found on its detail page")
        except ApiError as exc:
            errors.append(f"payment {p.reference}: {exc}")
    return new_files, errors


def fetch(
    settings: Settings, *, download: bool = True, log: Callable[[str], None] = print
) -> FetchResult:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    with open_client(settings) as client:
        log("Reading transactions...")
        rows = client.transactions()
        settings.ledger_path.write_text(json.dumps(rows, indent=2), encoding="utf-8")
        entries = [LedgerEntry.from_api(r) for r in rows]
        log(f"  {len(entries)} transactions")
        result = FetchResult(entries)
        if download:
            result.new_files, result.errors = download_missing(
                client, entries, settings.documents_dir, log
            )
    return result
