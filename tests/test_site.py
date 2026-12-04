from datetime import date
from decimal import Decimal

from amazon_orders_invoices.models import EntryKind, Status
from amazon_orders_invoices.site import parse_ledger_row

# Row text shapes copied from the live page; IDs and amounts are made up.
DUE_INVOICE = """Invoice #

1AAA-BBBB-CCCC

Issue date

Nov 29, 2026

Order #

112-1111111-2222222

Balance

$47.49

Original amount

$47.49

Due Dec 29, 2026
Pay
dropdown
Show more"""

PENDING_INVOICE = """Invoice #

PENDING

Issue date

Nov 30, 2026

Order #

114-3333333-4444444

Pending balance

$29.99

Order balance

$29.99

Pending
dropdown
Show more"""

MULTI_ORDER_CLOSED = """Invoice #

1DDD-EEEE-FFFF

Issue date

Mar 11, 2026

Order #

Info

May contain multiple orders

Balance

$0.00

Original amount

$1,129.50

Closed Mar 25, 2026
Download CSV (Detail)
dropdown
Show more"""

PAYMENT = """Payment #

261115-175357-abc123

Date requested

Nov 15, 2026

Payment type

Online payment from bank account ending 999

Balance

$0.00

Payment amount

$134.37

Applied Nov 18, 2026
dropdown
Show more"""


def test_due_invoice() -> None:
    e = parse_ledger_row(DUE_INVOICE, {"1AAA-BBBB-CCCC": "https://x/detail"})
    assert e is not None
    assert e.kind is EntryKind.INVOICE
    assert e.reference == "1AAA-BBBB-CCCC"
    assert e.status is Status.DUE
    assert e.due_date == date(2026, 12, 29)
    assert e.issued == date(2026, 11, 29)
    assert e.balance == Decimal("47.49")
    assert e.order_ids == ["112-1111111-2222222"]
    assert e.detail_url == "https://x/detail"


def test_pending_invoice_has_no_reference() -> None:
    e = parse_ledger_row(PENDING_INVOICE)
    assert e is not None
    assert e.reference is None
    assert e.status is Status.PENDING
    assert e.balance == Decimal("29.99")


def test_multi_order_closed_invoice() -> None:
    e = parse_ledger_row(MULTI_ORDER_CLOSED)
    assert e is not None
    assert e.multiple_orders
    assert e.order_ids == []
    assert e.status is Status.CLOSED
    assert e.status_date == date(2026, 3, 25)
    assert e.amount == Decimal("1129.50")


def test_payment() -> None:
    e = parse_ledger_row(PAYMENT)
    assert e is not None
    assert e.kind is EntryKind.PAYMENT
    assert e.status is Status.APPLIED
    assert e.amount == Decimal("134.37")
    assert e.payment_method == "Online payment from bank account ending 999"


def test_filter_row_ignored() -> None:
    assert parse_ledger_row("Invoices: Past due\nremove") is None
