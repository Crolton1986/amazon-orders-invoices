"""Work out which invoices each payment paid.

Amazon applies a payment to invoices on one day, and closes those invoices that
same day. So: invoices closed on a payment's applied date, net of any credit memos
against them, should sum to the payment amount. When several payments land on the
same day, the invoices are split between them by amount.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from itertools import combinations

from amazon_orders_invoices.models import Kind, LedgerEntry, Stage

_MAX_SUBSET = 18  # brute-force limit for splitting invoices between same-day payments


@dataclass
class PaymentMatch:
    payment: LedgerEntry
    invoices: list[LedgerEntry] = field(default_factory=list)
    credits: list[LedgerEntry] = field(default_factory=list)

    @property
    def invoiced_total(self) -> Decimal:
        return sum((net_amount(i, self.credits) for i in self.invoices), Decimal(0))

    @property
    def balanced(self) -> bool:
        return self.payment.amount is not None and self.invoiced_total == self.payment.amount


@dataclass
class MatchResult:
    matches: list[PaymentMatch]
    unmatched_invoices: list[LedgerEntry]  # paid (closed) but no payment found


def net_amount(invoice: LedgerEntry, credits: list[LedgerEntry]) -> Decimal:
    applied = sum(
        (c.amount or Decimal(0) for c in credits if c.original_invoice == invoice.reference),
        Decimal(0),
    )
    return (invoice.amount or Decimal(0)) - applied


def _split(
    payments: list[LedgerEntry], invoices: list[LedgerEntry], credits: list[LedgerEntry]
) -> list[list[LedgerEntry]] | None:
    """Assign invoices to payments so each payment's invoices sum to its amount."""
    if len(payments) == 1:
        return [invoices]
    if len(invoices) > _MAX_SUBSET:
        return None
    first, rest = payments[0], payments[1:]
    target = first.amount or Decimal(0)
    for size in range(1, len(invoices) + 1):
        for combo in combinations(invoices, size):
            if sum((net_amount(i, credits) for i in combo), Decimal(0)) == target:
                remaining = [i for i in invoices if i not in combo]
                tail = _split(rest, remaining, credits)
                if tail is not None:
                    return [list(combo), *tail]
    return None


def match_payments(entries: list[LedgerEntry]) -> MatchResult:
    credits = [e for e in entries if e.kind is Kind.CREDIT_MEMO]
    paid_by_day: dict[date | None, list[LedgerEntry]] = defaultdict(list)
    for e in entries:
        if e.kind is Kind.INVOICE and e.stage is Stage.PAID:
            paid_by_day[e.closed_date].append(e)
    payments_by_day: dict[date | None, list[LedgerEntry]] = defaultdict(list)
    for e in entries:
        if e.kind is Kind.PAYMENT and e.stage is Stage.PAID:
            payments_by_day[e.closed_date].append(e)

    matches: list[PaymentMatch] = []
    unmatched: list[LedgerEntry] = []
    for day, payments in payments_by_day.items():
        invoices = paid_by_day.pop(day, [])
        groups = _split(payments, invoices, credits)
        if groups is None:
            # Could not split by amount: attach all to each, flagged as unbalanced.
            groups = [invoices] + [[] for _ in payments[1:]]
        for payment, group in zip(payments, groups, strict=True):
            refs = {i.reference for i in group}
            matches.append(
                PaymentMatch(payment, group, [c for c in credits if c.original_invoice in refs])
            )
    for leftover in paid_by_day.values():
        unmatched.extend(leftover)
    matches.sort(key=lambda m: m.payment.closed_date or date.min, reverse=True)
    return MatchResult(matches, unmatched)
