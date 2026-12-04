from datetime import date
from decimal import Decimal
from typing import Any

from amazon_orders_invoices.matching import match_payments
from amazon_orders_invoices.models import Kind, LedgerEntry, Stage

# Shapes copied from the live transactions API; ids and amounts are made up.


def invoice(
    ref: str,
    amount: str,
    status: str = "CLOSED",
    closed: str | None = "Nov 18, 2026",
    order: str | None = "112-1111111-2222222",
) -> dict[str, Any]:
    return {
        "type": "INVOICE",
        "status": status,
        "id": ref,
        "transactionIdentifier": f"amzn1.stmt.c.X.{ref}",
        "issueDate": "Oct 20, 2026",
        "dueDate": "Nov 19, 2026",
        "closedDate": closed,
        "statementAmount": amount,
        "balance": "$0.00",
        "orderId": order,
        "invoiceDetailsLink": f"/b2b/invoices/allocation-history?statementId={ref}",
    }


def payment(
    ref: str,
    amount: str,
    applied: str = "Nov 18, 2026",
    status: str = "APPLIED",
    requested: str = "Nov 15, 2026",
) -> dict[str, Any]:
    return {
        "type": "PAYMENTS",
        "status": status,
        "id": ref,
        "transactionIdentifier": ref,
        "closedDate": applied,
        "originalBalance": amount,
        "dateRequested": requested,
        "balance": "$0.00",
        "paymentFrom": "999",
        "paymentDetailsLink": f"/b2b/invoices/payments/{ref}/receipt",
    }


def credit(ref: str, amount: str, original: str) -> dict[str, Any]:
    return {
        "type": "CREDITS",
        "status": "APPLIED",
        "id": ref,
        "transactionIdentifier": f"amzn1.stmt.crow.{ref}",
        "closedDate": "Jun 16, 2026",
        "issueDate": "Jun 16, 2026",
        "originalBalance": amount,
        "originalInvoice": original,
        "balance": "$0.00",
    }


def entries(*rows: dict[str, Any]) -> list[LedgerEntry]:
    return [LedgerEntry.from_api(r) for r in rows]


def test_from_api_invoice() -> None:
    e = LedgerEntry.from_api(invoice("1AAA-BBBB-CCCC", "$1,013.98"))
    assert e.kind is Kind.INVOICE
    assert e.stage is Stage.PAID
    assert e.amount == Decimal("1013.98")
    assert e.closed_date == date(2026, 11, 18)
    assert e.order_ids == ["112-1111111-2222222"]
    assert not e.multiple_orders


def test_from_api_pending_and_stages() -> None:
    pending = LedgerEntry.from_api(
        {
            "type": "INVOICE",
            "status": "PENDING",
            "id": "PENDING",
            "pendingBalance": "$29.99",
            "orderId": "114-1-2",
        }
    )
    assert pending.reference is None
    assert pending.stage is Stage.NOT_INVOICED
    assert pending.amount == Decimal("29.99")
    assert (
        LedgerEntry.from_api(invoice("X", "$1", status="CURRENT", closed=None)).stage
        is Stage.UNPAID
    )
    assert (
        LedgerEntry.from_api(invoice("X", "$1", status="PAYMENT_PROCESSING", closed=None)).stage
        is Stage.PROCESSING
    )
    assert LedgerEntry.from_api(invoice("X", "$1", order=None)).multiple_orders


def test_single_payment_matches_same_day_invoices() -> None:
    result = match_payments(
        entries(
            payment("261115-175357-aaaaaa", "$134.37"),
            invoice("1MMM-0001-AAAA", "$13.98"),
            invoice("1MMM-0002-BBBB", "$120.39"),
            invoice("1MMM-0003-CCCC", "$50.00", closed="Oct 8, 2026"),
        )
    )
    [m] = result.matches
    assert {i.reference for i in m.invoices} == {"1MMM-0001-AAAA", "1MMM-0002-BBBB"}
    assert m.balanced
    assert [i.reference for i in result.unmatched_invoices] == ["1MMM-0003-CCCC"]


def test_credit_memo_reduces_invoice() -> None:
    result = match_payments(
        entries(
            payment("260804-000000-aaaaaa", "$94.99", applied="Aug 6, 2026"),
            invoice("1FFF-0000-AAAA", "$212.91", closed="Aug 6, 2026"),
            credit("11KC-0000-AAAA", "$86.24", "1FFF-0000-AAAA"),
            credit("1Q44-0000-BBBB", "$31.68", "1FFF-0000-AAAA"),
        )
    )
    [m] = result.matches
    assert m.balanced
    assert len(m.credits) == 2


def test_two_payments_same_day_split_by_amount() -> None:
    result = match_payments(
        entries(
            payment("P1", "$30.00"),
            payment("P2", "$15.00"),
            invoice("I1", "$10.00"),
            invoice("I2", "$20.00"),
            invoice("I3", "$15.00"),
        )
    )
    by_ref = {m.payment.reference: {i.reference for i in m.invoices} for m in result.matches}
    assert by_ref["P2"] == {"I3"}
    assert by_ref["P1"] == {"I1", "I2"}
    assert all(m.balanced for m in result.matches)


def test_unbalanced_is_flagged() -> None:
    [m] = match_payments(entries(payment("P1", "$99.00"), invoice("I1", "$10.00"))).matches
    assert not m.balanced


def test_extra_same_day_invoice_not_attached() -> None:
    """Live case: a payment for 3 invoices, and a 4th closed the same day by something else."""
    result = match_payments(
        entries(
            payment("251205-224557-aaaaaa", "$265.09"),
            invoice("1LDW-0000-AAAA", "$39.19"),
            invoice("174V-0000-AAAA", "$70.56"),
            invoice("1YV7-0000-AAAA", "$155.34"),
            invoice("1L4K-0000-AAAA", "$41.00"),
        )
    )
    [m] = result.matches
    assert {i.reference for i in m.invoices} == {
        "1LDW-0000-AAAA",
        "174V-0000-AAAA",
        "1YV7-0000-AAAA",
    }
    assert m.balanced
    assert [i.reference for i in result.unmatched_invoices] == ["1L4K-0000-AAAA"]


def test_application_details_win_over_dates() -> None:
    rows = entries(
        payment("P1", "$30.00", applied="Nov 18, 2026"),
        invoice("I1", "$10.00", closed="Nov 18, 2026"),
        invoice("I2", "$20.00", closed="Nov 20, 2026"),  # applied on a different day
        invoice("I3", "$30.00", closed="Nov 18, 2026"),  # same day and amount, not paid by P1
    )
    result = match_payments(rows, {"P1": ["I1", "I2"]})
    [m] = result.matches
    assert {i.reference for i in m.invoices} == {"I1", "I2"}
    assert m.balanced
    assert [i.reference for i in result.unmatched_invoices] == ["I3"]
