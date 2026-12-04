"""Data model for Amazon Business pay-by-invoice records."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import StrEnum


class EntryKind(StrEnum):
    INVOICE = "invoice"
    PAYMENT = "payment"
    CREDIT_MEMO = "credit_memo"


class Status(StrEnum):
    """Normalized status. Maps onto the filing folders."""

    PENDING = "pending"  # ordered, no invoice issued yet
    DUE = "due"  # invoice issued, unpaid
    PROCESSING = "processing"  # payment sent, not yet applied
    CLOSED = "closed"  # invoice paid
    APPLIED = "applied"  # payment / credit memo applied
    FAILED = "failed"
    UNKNOWN = "unknown"


@dataclass
class LedgerEntry:
    """One row of the /b2b/invoices list."""

    kind: EntryKind
    reference: str | None  # invoice #, payment #, or credit memo #; None while pending
    issued: date | None
    status: Status
    status_text: str  # raw status label, e.g. "Closed Nov 18, 2026"
    status_date: date | None = None
    due_date: date | None = None
    balance: Decimal | None = None
    amount: Decimal | None = None
    order_ids: list[str] = field(default_factory=list)
    multiple_orders: bool = False
    payment_method: str | None = None
    detail_url: str | None = None
