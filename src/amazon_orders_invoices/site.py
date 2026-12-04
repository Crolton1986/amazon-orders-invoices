"""Everything that depends on Amazon's page structure lives here.

When Amazon changes the site, this is the only module that should need edits.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal

from playwright.sync_api import Page

from amazon_orders_invoices.models import EntryKind, LedgerEntry, Status

BASE_URL = "https://www.amazon.com"
INVOICES_URL = f"{BASE_URL}/b2b/invoices"
DOWNLOAD_HISTORY_URL = f"{BASE_URL}/b2b/invoices/download/history"

# The invoice list is an ARIA grid; class names are hashed and unstable, roles are not.
LEDGER_ROW_SELECTOR = "[role=grid] [role=row]"

_KIND_LABELS = {
    "Invoice #": EntryKind.INVOICE,
    "Payment #": EntryKind.PAYMENT,
    "Credit memo #": EntryKind.CREDIT_MEMO,
}
_ORDER_ID = re.compile(r"\b\d{3}-\d{7}-\d{7}\b")
_DATE = r"[A-Z][a-z]{2} \d{1,2}, \d{4}"
_STATUS = re.compile(
    rf"^(?P<label>Due|Closed|Applied|Pending|Payment processing|Processing|Failed)"
    rf"(?: (?P<date>{_DATE}))?$"
)
_STATUS_MAP = {
    "Due": Status.DUE,
    "Closed": Status.CLOSED,
    "Applied": Status.APPLIED,
    "Pending": Status.PENDING,
    "Payment processing": Status.PROCESSING,
    "Processing": Status.PROCESSING,
    "Failed": Status.FAILED,
}
_VALUE_LABELS = {
    "Issue date",
    "Date requested",
    "Order #",
    "Balance",
    "Pending balance",
    "Original amount",
    "Order balance",
    "Payment amount",
    "Payment type",
}


def parse_date(text: str) -> date:
    return datetime.strptime(text.strip(), "%b %d, %Y").date()


def parse_money(text: str) -> Decimal:
    return Decimal(text.replace("$", "").replace(",", "").strip())


def parse_ledger_row(text: str, links: dict[str, str] | None = None) -> LedgerEntry | None:
    """Parse the visible text of one ledger row. Returns None for non-entry rows (filters)."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines or lines[0] not in _KIND_LABELS:
        return None
    kind = _KIND_LABELS[lines[0]]
    reference: str | None = lines[1] if len(lines) > 1 else None
    if reference == "PENDING":
        reference = None

    values: dict[str, str] = {}
    multiple_orders = False
    status_text = ""
    i = 2
    while i < len(lines):
        line = lines[i]
        if line == "Order #" and i + 1 < len(lines) and lines[i + 1] == "Info":
            multiple_orders = True
            i += 3  # "Order #", "Info", "May contain multiple orders"
            continue
        if line in _VALUE_LABELS and i + 1 < len(lines):
            values[line] = lines[i + 1]
            i += 2
            continue
        if not status_text and _STATUS.match(line):
            status_text = line
        i += 1

    status = Status.UNKNOWN
    status_date: date | None = None
    if m := _STATUS.match(status_text):
        status = _STATUS_MAP[m["label"]]
        if m["date"]:
            status_date = parse_date(m["date"])

    issued_raw = values.get("Issue date") or values.get("Date requested")
    balance_raw = values.get("Balance") or values.get("Pending balance")
    amount_raw = (
        values.get("Original amount") or values.get("Payment amount") or values.get("Order balance")
    )
    order_ids = _ORDER_ID.findall(values.get("Order #", ""))
    links = links or {}

    return LedgerEntry(
        kind=kind,
        reference=reference,
        issued=parse_date(issued_raw) if issued_raw else None,
        status=status,
        status_text=status_text,
        status_date=status_date,
        due_date=status_date if status is Status.DUE else None,
        balance=parse_money(balance_raw) if balance_raw else None,
        amount=parse_money(amount_raw) if amount_raw else None,
        order_ids=order_ids,
        multiple_orders=multiple_orders,
        payment_method=values.get("Payment type"),
        detail_url=links.get(reference) if reference else None,
    )


def read_ledger_page(page: Page) -> list[LedgerEntry]:
    """Parse every entry row currently shown in the invoice list."""
    entries: list[LedgerEntry] = []
    rows = page.locator(LEDGER_ROW_SELECTOR)
    for i in range(rows.count()):
        row = rows.nth(i)
        pairs: list[list[str]] = row.locator("a").evaluate_all(
            "els => els.map(e => [e.innerText.trim(), e.href])"
        )
        entry = parse_ledger_row(row.inner_text(), {text: href for text, href in pairs})
        if entry:
            entries.append(entry)
    return entries
