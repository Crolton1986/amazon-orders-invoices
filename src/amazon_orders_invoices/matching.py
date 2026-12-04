"""Work out which invoices each payment paid.

Best source: the payment's "Application details" page, which lists the invoices
it paid (saved by fetch as detail.json). Payments without one fall back to dates:
Amazon closes the invoices a payment pays on the day it applies the payment, so
invoices closed that day, net of credit memos, should add up to the payment.
The fallback only accepts a set of invoices whose amounts add up exactly.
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
    """Assign invoices to payments so each payment's invoices sum to its amount.

    Invoices left over (closed the same day by something else) stay unassigned.
    """
    if not payments:
        return []
    first, rest = payments[0], payments[1:]
    target = first.amount or Decimal(0)
    if len(invoices) > _MAX_SUBSET:
        return None
    for size in range(1, len(invoices) + 1):
        for combo in combinations(invoices, size):
            if sum((net_amount(i, credits) for i in combo), Decimal(0)) == target:
                remaining = [i for i in invoices if i not in combo]
                tail = _split(rest, remaining, credits)
                if tail is not None:
                    return [list(combo), *tail]
    return None


def match_payments(
    entries: list[LedgerEntry], details: dict[str, list[str]] | None = None
) -> MatchResult:
    """details: payment id -> references from its application details page."""
    details = details or {}
    credits = [e for e in entries if e.kind is Kind.CREDIT_MEMO]
    by_ref = {e.reference: e for e in entries if e.reference}
    payments = [e for e in entries if e.kind is Kind.PAYMENT and e.stage is Stage.PAID]

    matches: list[PaymentMatch] = []
    claimed: set[str] = set()

    # 1. Authoritative: Amazon's own list of what each payment paid.
    for pay in payments:
        refs = details.get(pay.reference or "")
        if not refs:
            continue
        invs = [by_ref[r] for r in refs if r in by_ref and by_ref[r].kind is Kind.INVOICE]
        inv_refs = {i.reference for i in invs}
        creds = [c for c in credits if c.reference in refs or c.original_invoice in inv_refs]
        matches.append(PaymentMatch(pay, invs, creds))
        claimed.update(r for r in inv_refs if r)

    # 2. Fallback by applied date and amount, for payments without details.
    paid_by_day: dict[date | None, list[LedgerEntry]] = defaultdict(list)
    for e in entries:
        if e.kind is Kind.INVOICE and e.stage is Stage.PAID and e.reference not in claimed:
            paid_by_day[e.closed_date].append(e)
    payments_by_day: dict[date | None, list[LedgerEntry]] = defaultdict(list)
    detailed = {m.payment.reference for m in matches}
    for pay in payments:
        if pay.reference not in detailed:
            payments_by_day[pay.closed_date].append(pay)

    for day, day_payments in payments_by_day.items():
        invoices = list(paid_by_day.get(day, []))
        if len(day_payments) == 1 and sum(
            (net_amount(i, credits) for i in invoices), Decimal(0)
        ) == (day_payments[0].amount or Decimal(0)):
            groups: list[list[LedgerEntry]] | None = [invoices]
        else:
            groups = _split(day_payments, invoices, credits)
        if groups is None:
            groups = [[] for _ in day_payments]  # leave unassigned; flagged as unbalanced
        for pay, group in zip(day_payments, groups, strict=True):
            group_refs = {i.reference for i in group}
            group_credits = [c for c in credits if c.original_invoice in group_refs]
            matches.append(PaymentMatch(pay, list(group), group_credits))
            for inv in group:
                paid_by_day[day].remove(inv)

    unmatched = [i for day_invoices in paid_by_day.values() for i in day_invoices]
    matches.sort(key=lambda m: m.payment.closed_date or date.min, reverse=True)
    return MatchResult(matches, unmatched)
