"""File downloaded documents into the Drive folder layout.

Layout:

    <root>/
      Unpaid invoices/                       AmazonBusiness_Invoice_<inv>.pdf
      Payments Processing/
        Payment - <payment-id>/              invoices in a payment not yet applied
        <invoice#>/                          processing invoice with no known payment
      Service Year 2026/                     Sep 2025 - Aug 2026
        Q3 (Mar-May)/
          Payment - <payment-id>/            receipt, detail, invoices, credit memos, summary
        No payment found/                    paid invoices that matched no payment
      Amazon index.csv                       one row per invoice

Paid payments go in the service year and quarter of the date they were sent.
Older layouts (a flat "Payments & Invoices" folder) are migrated: hand-filed
payment folders keep their names and move into place.

Planning is separate from doing: build_plan() returns actions, apply() runs them.
Nothing is ever deleted except folders the plan has just emptied.
"""

from __future__ import annotations

import csv
import io
import shutil
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from amazon_orders_invoices.matching import MatchResult, PaymentMatch, net_amount
from amazon_orders_invoices.models import Kind, LedgerEntry, Stage

UNPAID = "Unpaid invoices"
PROCESSING = "Payments Processing"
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


QUARTERS = {1: "Q1 (Sep-Nov)", 2: "Q2 (Dec-Feb)", 3: "Q3 (Mar-May)", 4: "Q4 (Jun-Aug)"}


def service_year(d: date) -> int:
    """Service years run September to August and are named by the year they end in."""
    return d.year + 1 if d.month >= 9 else d.year


def quarter(d: date) -> int:
    return (d.month - 9) % 12 // 3 + 1


def year_folder(root: Path, d: date) -> Path:
    return root / f"Service Year {service_year(d)}"


def quarter_folder(root: Path, d: date) -> Path:
    return year_folder(root, d) / QUARTERS[quarter(d)]


def payment_date(payment: LedgerEntry) -> date:
    """When the payment was sent: requested date, else the date in its id, else applied."""
    if payment.issued:
        return payment.issued
    ref = payment.reference or ""
    try:
        return datetime.strptime(ref[:6], "%y%m%d").date()
    except ValueError:
        return payment.closed_date or date.today()


def payment_folder_name(payment_id: str) -> str:
    return f"Payment - {payment_id}"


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
        self._dirs = sorted(d for d in root.rglob("*") if d.is_dir()) if root.is_dir() else []
        self._moved: dict[Path, Path] = {}  # planned src -> dst

    def find_dir(self, key: str) -> Path | None:
        """An existing folder anywhere under root whose name contains key (a payment id)."""
        for d in self._dirs:
            if key in d.name:
                return d
        return None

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

    def write(self, target: Path, text: str) -> None:
        """Write text to target, unless the file that will be there already says the same."""
        current = self._origin(target)
        if current.is_file() and current.read_bytes() == text.encode("utf-8"):
            return
        self.actions.append(Action("write", target, text=text))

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

    def place_payment_folder(self, match: PaymentMatch, parent: Path) -> Path:
        """The payment's folder under parent, moving an existing one there if needed."""
        pid = match.payment.reference or "unknown"
        existing = self.find_dir(pid)
        if not existing:
            return parent / payment_folder_name(pid)
        target = parent / existing.name  # keep a hand-filed folder's own name
        if existing != target:
            self._move_dir_contents(existing, target)
        return target

    def _will_be_empty(self, d: Path) -> bool:
        return all(f in self._moved for f in d.rglob("*") if f.is_file() and not _is_system(f))

    def finish(self) -> None:
        """Remove folders the plan empties (deepest first). Working folders are kept."""
        keep = {self.root, self.root / UNPAID, self.root / PROCESSING}
        candidates: set[Path] = set(self._emptied)
        for src in self._moved:
            candidates.update(p for p in src.parents if p.is_relative_to(self.root))
        for d in sorted(candidates - keep, key=lambda p: len(p.parts), reverse=True):
            if d.is_dir() and self._will_be_empty(d):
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
        folder = plan.place_payment_folder(m, quarter_folder(root, payment_date(m.payment)))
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
        plan.write(folder / f"Payment {m.payment.reference} summary.txt", summary_text(m))

    for inv in result.unmatched_invoices:
        if inv.reference:
            when = inv.closed_date or inv.issued or date.today()
            plan.place_document(inv.reference, year_folder(root, when) / NO_PAYMENT)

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
            folder = plan.place_payment_folder(match, root / PROCESSING)
            for inv in group:
                plan.place_document(inv.reference or "", folder)
            plan.write(folder / f"Payment {pay.reference} summary.txt", summary_text(match))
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

    plan.write(root / INDEX, index_csv(entries, result))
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
