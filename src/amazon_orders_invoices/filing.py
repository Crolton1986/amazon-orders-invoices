"""File downloaded documents into the Drive folder layout.

Layout (folder names match the existing hand-filed Drive folder):

    <root>/
      Unpaid invoices/                       AmazonBusiness_Invoice_<inv>.pdf
      Payments Processing/
        Payment - <payment-id>/              invoices in a payment not yet applied
        <invoice#>/                          processing invoice with no known payment
      Payments & Invoices/
        Payment - <payment-id>/              receipt, invoices, credit memos, summary
        No payment found/                    paid invoices that matched no payment
      Amazon index.csv                       one row per invoice

Planning is separate from doing: build_plan() returns actions, apply() runs them.
Nothing is ever deleted except folders the plan has just emptied.
"""

from __future__ import annotations

import csv
import io
import shutil
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from amazon_orders_invoices.matching import MatchResult, PaymentMatch, net_amount
from amazon_orders_invoices.models import Kind, LedgerEntry, Stage

UNPAID = "Unpaid invoices"
PROCESSING = "Payments Processing"
PAID = "Payments & Invoices"
NO_PAYMENT = "No payment found"
INDEX = "Amazon index.csv"
# Files Windows / Drive create on their own. Never moved; removed with a folder we emptied.
SYSTEM_FILES = {"desktop.ini", "thumbs.db", ".ds_store"}


def _is_system(path: Path) -> bool:
    return path.name.lower() in SYSTEM_FILES


@dataclass(frozen=True)
class Action:
    verb: str  # copy | move | write | rmdir
    target: Path
    source: Path | None = None
    text: str | None = None

    def describe(self, root: Path) -> str:
        t = self.target.relative_to(root) if self.target.is_relative_to(root) else self.target
        if self.verb == "move" and self.source:
            s = self.source.relative_to(root) if self.source.is_relative_to(root) else self.source
            return f"move   {s}  ->  {t}"
        return f"{self.verb:<6} {t}"


def payment_folder_name(payment_id: str) -> str:
    return f"Payment - {payment_id}"


def _find_dir(root: Path, key: str) -> Path | None:
    """An existing folder (two levels deep) whose name contains key, e.g. a payment id."""
    for top in (root / PROCESSING, root / PAID):
        if top.is_dir():
            for d in top.iterdir():
                if d.is_dir() and key in d.name:
                    return d
    return None


def _cached_doc(documents_dir: Path, reference: str) -> Path | None:
    folder = documents_dir / "invoices"
    if folder.is_dir():
        for p in folder.iterdir():
            if reference in p.name:
                return p
    return None


class Planner:
    def __init__(self, root: Path, documents_dir: Path) -> None:
        self.root = root
        self.documents_dir = documents_dir
        self.actions: list[Action] = []
        self.missing: list[str] = []
        self._emptied: set[Path] = set()
        self._files = sorted(root.rglob("*.pdf")) if root.is_dir() else []
        self._moved: dict[Path, Path] = {}  # planned src -> dst

    def find_file(self, reference: str, prefix: str = "") -> Path | None:
        """Where a filed PDF will be once the planned moves so far have run."""
        for f in self._files:
            if reference in f.name and f.name.startswith(prefix):
                return self._moved.get(f, f)
        return None

    def _origin(self, current: Path) -> Path:
        """The file on disk that will end up at current (inverse of planned moves)."""
        for src, dst in self._moved.items():
            if dst == current:
                return src
        return current

    def move(self, source: Path, target: Path) -> None:
        if self._moved.get(source) == target:
            return
        self.actions.append(Action("move", target, source))
        self._moved[source] = target

    def _move_dir_contents(self, old_dir: Path, new_dir: Path) -> None:
        for f in sorted(old_dir.iterdir()):
            if f.is_file() and not _is_system(f):
                self.move(f, new_dir / f.name)
        self._emptied.add(old_dir)

    def place_document(self, reference: str, folder: Path) -> None:
        """Ensure the PDF for reference is in folder: move a filed copy, or copy from the cache."""
        existing = self.find_file(reference, "AmazonBusiness_")
        if existing and existing.parent == folder:
            return
        if existing:
            old_dir = existing.parent
            # A per-invoice folder travels as a unit: move everything in it.
            if (
                old_dir.name == reference
                and old_dir.parent == self.root / PROCESSING
                and old_dir.is_dir()
            ):
                self._move_dir_contents(old_dir, folder)
            else:
                self.move(self._origin(existing), folder / existing.name)
            return
        cached = _cached_doc(self.documents_dir, reference)
        if cached:
            self.actions.append(Action("copy", folder / cached.name, cached))
        else:
            self.missing.append(reference)

    def place_payment_folder(self, match: PaymentMatch, top: str) -> Path:
        pid = match.payment.reference or "unknown"
        target = self.root / top / payment_folder_name(pid)
        existing = _find_dir(self.root, pid)
        if existing and existing != target:
            if existing.parent.name == top:
                target = existing  # keep a hand-filed folder's own name
            else:
                self._move_dir_contents(existing, target)
        return target

    def finish(self) -> None:
        for d in sorted(self._emptied):
            self.actions.append(Action("rmdir", d))


def summary_text(match: PaymentMatch) -> str:
    p = match.payment
    lines = [
        f"Payment {p.reference}",
        f"Amount: ${p.amount}",
        f"Requested: {p.issued or '-'}   Applied: {p.closed_date or 'not yet'}",
        f"Paid from account ending: {p.paid_from or '-'}",
        "",
        f"{'Invoice':<16}{'Issued':<12}{'Amount':>10}{'Credits':>10}{'Net':>10}  Orders",
    ]
    for inv in match.invoices:
        net = net_amount(inv, match.credits)
        credit = (inv.amount or Decimal(0)) - net
        orders = ", ".join(inv.order_ids) or (
            "several (see invoice)" if inv.multiple_orders else "-"
        )
        cols = f"{inv.reference or '?':<16}{inv.issued!s:<12}{inv.amount!s:>10}"
        lines.append(f"{cols}{credit!s:>10}{net!s:>10}  {orders}")
    for c in match.credits:
        lines.append(f"  credit memo {c.reference} ${c.amount} against {c.original_invoice}")
    lines += ["", f"Invoices total: ${match.invoiced_total}"]
    lines.append("Balanced: yes" if match.balanced else "Balanced: NO - check this payment by hand")
    return "\n".join(lines) + "\n"


def index_csv(entries: list[LedgerEntry], result: MatchResult) -> str:
    paid_by: dict[str, LedgerEntry] = {}
    for m in result.matches:
        for inv in m.invoices:
            if inv.reference:
                paid_by[inv.reference] = m.payment
    credits = [e for e in entries if e.kind is Kind.CREDIT_MEMO]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Invoice #", "Order #", "Issued", "Due", "Amount", "Credits", "Net",
                "Status", "Payment #", "Paid on"])  # fmt: skip
    for e in entries:
        if e.kind is not Kind.INVOICE or not e.reference:
            continue
        net = net_amount(e, credits)
        pay = paid_by.get(e.reference)
        w.writerow([
            e.reference,
            " ".join(e.order_ids) or ("multiple" if e.multiple_orders else ""),
            e.issued or "", e.due_date or "", e.amount or "", (e.amount or Decimal(0)) - net, net,
            "paid" if pay else e.stage.value,
            pay.reference if pay else "",
            pay.closed_date if pay else "",
        ])  # fmt: skip
    return buf.getvalue()


def build_plan(
    root: Path, documents_dir: Path, entries: list[LedgerEntry], result: MatchResult
) -> Planner:
    """Plan every move/copy/write needed to bring root up to date. Changes nothing."""
    plan = Planner(root, documents_dir)
    matched_refs: set[str] = set()

    # Paid: one folder per applied payment.
    for m in result.matches:
        folder = plan.place_payment_folder(m, PAID)
        pid = m.payment.reference or ""
        cached = documents_dir / "payments" / pid
        if pid and not plan.find_file(pid, "Payment"):
            receipt = cached / f"Payment {pid} receipt.pdf"
            if receipt.exists():
                plan.actions.append(Action("copy", folder / receipt.name, receipt))
            else:
                plan.missing.append(f"receipt {pid}")
        detail = cached / f"{pid} detail.pdf"
        already = plan.find_file(f"{pid} detail") or plan.find_file(f"{pid} Invoices")
        if pid and detail.exists() and not already:
            plan.actions.append(Action("copy", folder / detail.name, detail))
        for doc in [*m.invoices, *m.credits]:
            if doc.reference:
                matched_refs.add(doc.reference)
                plan.place_document(doc.reference, folder)
        plan.actions.append(
            Action(
                "write", folder / f"Payment {m.payment.reference} summary.txt", text=summary_text(m)
            )
        )

    for inv in result.unmatched_invoices:
        if inv.reference:
            plan.place_document(inv.reference, root / PAID / NO_PAYMENT)

    # Processing: per payment when one processing payment covers the processing invoices.
    # An invoice a payment's details list is paid, even if Amazon still labels it processing.
    processing_invoices = [
        e
        for e in entries
        if e.kind is Kind.INVOICE
        and e.stage is Stage.PROCESSING
        and e.reference
        and e.reference not in matched_refs
    ]
    processing_payments = [
        e for e in entries if e.kind is Kind.PAYMENT and e.stage is Stage.PROCESSING
    ]
    leftover = list(processing_invoices)
    for pay in processing_payments:
        group = [i for i in leftover if i.amount is not None]
        match = PaymentMatch(pay, group)
        if group and match.balanced:
            folder = plan.place_payment_folder(match, PROCESSING)
            for inv in group:
                plan.place_document(inv.reference or "", folder)
            plan.actions.append(
                Action(
                    "write",
                    folder / f"Payment {pay.reference} summary.txt",
                    text=summary_text(match),
                )
            )
            leftover = []
    for inv in leftover:
        ref = inv.reference or ""
        plan.place_document(ref, root / PROCESSING / ref)

    # Unpaid: flat folder.
    for inv in entries:
        if (
            inv.kind is Kind.INVOICE
            and inv.stage is Stage.UNPAID
            and inv.reference
            and inv.reference not in matched_refs
        ):
            plan.place_document(inv.reference, root / UNPAID)

    plan.actions.append(Action("write", root / INDEX, text=index_csv(entries, result)))
    plan.finish()
    return plan


def apply(actions: list[Action]) -> None:
    for a in actions:
        if a.verb == "rmdir":
            if a.target.is_dir() and all(_is_system(f) for f in a.target.iterdir()):
                for f in a.target.iterdir():
                    f.unlink()
                a.target.rmdir()
            continue
        a.target.parent.mkdir(parents=True, exist_ok=True)
        if a.verb == "copy" and a.source:
            shutil.copy2(a.source, a.target)
        elif a.verb == "move" and a.source:
            if a.target.exists():
                raise FileExistsError(f"refusing to overwrite {a.target}")
            shutil.move(str(a.source), str(a.target))
        elif a.verb == "write" and a.text is not None:
            a.target.write_bytes(a.text.encode("utf-8"))


def changes_only(actions: list[Action]) -> list[Action]:
    """Drop writes whose content is already on disk, so re-runs show a clean plan."""
    out = []
    for a in actions:
        if (
            a.verb == "write"
            and a.text is not None
            and a.target.exists()
            and a.target.read_bytes() == a.text.encode("utf-8")
        ):
            continue
        out.append(a)
    return out
