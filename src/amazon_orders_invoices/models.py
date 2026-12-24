"""Data model for Amazon Business pay-by-invoice records, built from the transactions API."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any


class Kind(StrEnum):
    INVOICE = "INVOICE"
    PAYMENT = "PAYMENTS"
    CREDIT_MEMO = "CREDITS"
    REFUND = "REFUNDS"
    OTHER = "OTHER"


class Stage(StrEnum):
    """Where an entry belongs in the filing lifecycle."""

    NOT_INVOICED = "not_invoiced"  # order placed, invoice not issued yet
    UNPAID = "unpaid"
    PROCESSING = "processing"  # payment sent, not applied yet
    PAID = "paid"
    OTHER = "other"


_STAGES: dict[tuple[Kind, str], Stage] = {
    (Kind.INVOICE, "PENDING"): Stage.NOT_INVOICED,
    (Kind.INVOICE, "CURRENT"): Stage.UNPAID,
    (Kind.INVOICE, "PAST_DUE"): Stage.UNPAID,
    (Kind.INVOICE, "PAYMENT_PROCESSING"): Stage.PROCESSING,
    (Kind.INVOICE, "CLOSED"): Stage.PAID,
    (Kind.PAYMENT, "UNAPPLIED"): Stage.PROCESSING,
    (Kind.PAYMENT, "PROCESSING"): Stage.PROCESSING,
    (Kind.PAYMENT, "REVIEW_ALLOCATION"): Stage.PROCESSING,
    (Kind.PAYMENT, "ALLOCATION_UNDER_REVIEW"): Stage.PROCESSING,
    (Kind.PAYMENT, "APPLIED"): Stage.PAID,
}


def _date(text: str | None) -> date | None:
    if not text:
        return None
    return datetime.strptime(text.strip(), "%b %d, %Y").date()


def _money(text: str | None) -> Decimal | None:
    if not text:
        return None
    return Decimal(text.replace("$", "").replace(",", "").strip())


@dataclass
class LedgerEntry:
    kind: Kind
    reference: str | None  # invoice #, payment #, credit memo #; None while not invoiced
    statement_id: str | None  # Amazon's internal id, used to request PDFs
    status: str  # raw API status, e.g. CLOSED
    stage: Stage
    issued: date | None = None
    due_date: date | None = None
    closed_date: date | None = None
    amount: Decimal | None = None
    balance: Decimal | None = None
    order_ids: list[str] = field(default_factory=list)
    original_invoice: str | None = None  # credit memos: the invoice they reduce
    paid_from: str | None = None  # payments: last digits of the bank account
    detail_url: str | None = None
    pdf_available: bool = False

    @property
    def multiple_orders(self) -> bool:
        return (
            self.kind is Kind.INVOICE
            and not self.order_ids
            and self.stage is not Stage.NOT_INVOICED
        )

    @classmethod
    def from_api(cls, row: dict[str, Any]) -> LedgerEntry:
        try:
            kind = Kind(str(row.get("type")))
        except ValueError:
            kind = Kind.OTHER
        status = str(row.get("status") or "")
        ref = row.get("id")
        return cls(
            kind=kind,
            reference=None if ref in (None, "", "PENDING") else str(ref),
            statement_id=row.get("transactionIdentifier"),
            status=status,
            stage=_STAGES.get((kind, status), Stage.OTHER),
            issued=_date(row.get("issueDate") or row.get("dateRequested")),
            due_date=_date(row.get("dueDate")),
            closed_date=_date(row.get("closedDate")),
            amount=_money(
                row.get("statementAmount")
                or row.get("originalBalance")
                or row.get("orderBalance")
                or row.get("pendingBalance")
            ),
            balance=_money(row.get("balance") or row.get("pendingBalance")),
            order_ids=[row["orderId"]] if row.get("orderId") else [],
            original_invoice=row.get("originalInvoice"),
            paid_from=row.get("paymentFrom"),
            detail_url=row.get("invoiceDetailsLink")
            or row.get("paymentDetailsLink")
            or row.get("creditMemoDetailsLink"),
            pdf_available=bool(row.get("isBulkPdfDownloadEligible")),
        )
