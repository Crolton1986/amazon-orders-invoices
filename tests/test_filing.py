from pathlib import Path

from amazon_orders_invoices import filing
from amazon_orders_invoices.matching import match_payments
from amazon_orders_invoices.models import LedgerEntry
from tests.test_ledger import credit, invoice, payment


def touch(path: Path, content: bytes = b"%PDF") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def run(root: Path, docs: Path, rows: list[dict[str, object]]) -> filing.Planner:
    entries = [LedgerEntry.from_api(r) for r in rows]
    plan = filing.build_plan(root, docs, entries, match_payments(entries))
    filing.apply(filing.changes_only(plan.actions))
    return plan


def tree(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


def cache_invoice(docs: Path, ref: str) -> None:
    touch(docs / "invoices" / f"AmazonBusiness_Invoice_{ref}.pdf")


def test_files_fresh_layout(tmp_path: Path) -> None:
    root, docs = tmp_path / "Amazon", tmp_path / "cache"
    for ref in ("1PAI-0000-AAAA", "1PAI-0000-BBBB", "1UNP-0000-AAAA", "1PRO-0000-AAAA"):
        cache_invoice(docs, ref)
    touch(docs / "payments" / "P1" / "Payment P1 receipt.pdf")
    touch(docs / "payments" / "P1" / "P1 detail.pdf")

    plan = run(
        root,
        docs,
        [
            payment("P1", "$30.00"),
            invoice("1PAI-0000-AAAA", "$10.00"),
            invoice("1PAI-0000-BBBB", "$20.00"),
            invoice("1UNP-0000-AAAA", "$5.00", status="CURRENT", closed=None),
            invoice("1PRO-0000-AAAA", "$7.00", status="PAYMENT_PROCESSING", closed=None),
            invoice("PENDING", "$1.00", status="PENDING", closed=None),
        ],
    )

    assert plan.missing == []
    assert tree(root) == {
        "Service Year 2027/Q1 (Sep-Nov)/Payment - P1/Payment P1 receipt.pdf",
        "Service Year 2027/Q1 (Sep-Nov)/Payment - P1/P1 detail.pdf",
        "Service Year 2027/Q1 (Sep-Nov)/Payment - P1/AmazonBusiness_Invoice_1PAI-0000-AAAA.pdf",
        "Service Year 2027/Q1 (Sep-Nov)/Payment - P1/AmazonBusiness_Invoice_1PAI-0000-BBBB.pdf",
        "Service Year 2027/Q1 (Sep-Nov)/Payment - P1/Payment P1 summary.txt",
        "Unpaid invoices/AmazonBusiness_Invoice_1UNP-0000-AAAA.pdf",
        "Payments Processing/1PRO-0000-AAAA/AmazonBusiness_Invoice_1PRO-0000-AAAA.pdf",
        "Amazon index.csv",
    }
    summary = (
        root / "Service Year 2027/Q1 (Sep-Nov)/Payment - P1/Payment P1 summary.txt"
    ).read_text()
    assert "1PAI-0000-AAAA" in summary and "Balanced: yes" in summary
    index = (root / "Amazon index.csv").read_text()
    assert "1PAI-0000-AAAA,112-1111111-2222222" in index and ",P1," in index


def test_respects_hand_filed_folders_and_moves_when_paid(tmp_path: Path) -> None:
    root, docs = tmp_path / "Amazon", tmp_path / "cache"
    # Hand-filed paid folder with its own spelling and receipt name.
    hand = root / "Payments & Invoices" / "Payment- 251205-224557-aaaaaa"
    touch(hand / "Payment- 251205-224557-aaaaaa.pdf")
    touch(hand / "AmazonBusiness_Invoice_1OLD-0000-AAAA.pdf")
    # Per-invoice processing folder whose invoice has since been paid by P2.
    proc = root / "Payments Processing" / "1GYT-0000-AAAA"
    touch(proc / "AmazonBusiness_Invoice_1GYT-0000-AAAA.pdf")
    touch(proc / "AmazonBusiness_Payment_1GYT-0000-AAAA.pdf")
    touch(proc / "desktop.ini", b"[.ShellClassInfo]")
    touch(docs / "payments" / "P2" / "Payment P2 receipt.pdf")
    # Unpaid invoice that is now paid.
    touch(root / "Unpaid invoices" / "AmazonBusiness_Invoice_1UNP-0000-AAAA.pdf")

    rows = [
        payment("251205-224557-aaaaaa", "$10.00", applied="Dec 8, 2025", requested="Dec 5, 2025"),
        invoice("1OLD-0000-AAAA", "$10.00", closed="Dec 8, 2025"),
        payment("P2", "$15.00"),
        invoice("1GYT-0000-AAAA", "$12.00"),
        invoice("1UNP-0000-AAAA", "$3.00"),
    ]
    plan = run(root, docs, rows)

    assert plan.missing == []
    files = tree(root)
    assert (
        "Service Year 2026/Q2 (Dec-Feb)/Payment- 251205-224557-aaaaaa/"
        "Payment- 251205-224557-aaaaaa.pdf" in files
    )
    assert not any("Payment - 251205" in f for f in files)  # no duplicate folder
    p2 = "Service Year 2027/Q1 (Sep-Nov)/Payment - P2/"
    assert {
        p2 + "AmazonBusiness_Invoice_1GYT-0000-AAAA.pdf",
        p2 + "AmazonBusiness_Payment_1GYT-0000-AAAA.pdf",
        p2 + "AmazonBusiness_Invoice_1UNP-0000-AAAA.pdf",
        p2 + "Payment P2 receipt.pdf",
    } <= files
    assert not proc.exists()  # emptied per-invoice folder removed, desktop.ini with it
    assert not (root / "Payments & Invoices").exists()  # old flat layout migrated away
    assert not any(f.endswith("desktop.ini") for f in files)
    assert not any(f.startswith("Unpaid invoices/") for f in files)

    # Second run: nothing left to do.
    entries = [LedgerEntry.from_api(r) for r in rows]
    again = filing.build_plan(root, docs, entries, match_payments(entries))
    assert filing.changes_only(again.actions) == []


def test_credit_memo_filed_with_payment(tmp_path: Path) -> None:
    root, docs = tmp_path / "Amazon", tmp_path / "cache"
    cache_invoice(docs, "1FFF-0000-AAAA")
    touch(docs / "invoices" / "AmazonBusiness_CreditMemo_11KC-0000-AAAA.pdf")
    touch(docs / "payments" / "P1" / "Payment P1 receipt.pdf")
    run(
        root,
        docs,
        [
            payment("P1", "$126.67", applied="Aug 6, 2026"),
            invoice("1FFF-0000-AAAA", "$212.91", closed="Aug 6, 2026"),
            credit("11KC-0000-AAAA", "$86.24", "1FFF-0000-AAAA"),
        ],
    )
    folder = root / "Service Year 2027/Q1 (Sep-Nov)" / "Payment - P1"
    assert (folder / "AmazonBusiness_CreditMemo_11KC-0000-AAAA.pdf").exists()
    assert "credit memo 11KC-0000-AAAA" in (folder / "Payment P1 summary.txt").read_text()


def test_missing_documents_reported(tmp_path: Path) -> None:
    plan = run(
        tmp_path / "Amazon",
        tmp_path / "cache",
        [invoice("1NOP-0000-AAAA", "$1", status="CURRENT", closed=None)],
    )
    assert plan.missing == ["1NOP-0000-AAAA"]


def test_invoice_in_payment_details_is_paid_even_if_labelled_processing(tmp_path: Path) -> None:
    root, docs = tmp_path / "Amazon", tmp_path / "cache"
    cache_invoice(docs, "1D3H-0000-AAAA")
    touch(docs / "payments" / "P1" / "Payment P1 receipt.pdf")
    rows = [
        payment("P1", "$7.00", applied="Aug 6, 2026"),
        invoice("1D3H-0000-AAAA", "$7.00", status="PAYMENT_PROCESSING", closed=None),
    ]
    entries = [LedgerEntry.from_api(r) for r in rows]
    result = match_payments(entries, {"P1": ["1D3H-0000-AAAA"]})
    plan = filing.build_plan(root, docs, entries, result)
    filing.apply(filing.changes_only(plan.actions))
    files = tree(root)
    assert (
        "Service Year 2027/Q1 (Sep-Nov)/Payment - P1/AmazonBusiness_Invoice_1D3H-0000-AAAA.pdf"
        in files
    )
    assert not any(f.startswith("Payments Processing/") for f in files)
    assert (
        "1D3H-0000-AAAA,112-1111111-2222222,2026-10-20,2026-11-19,7.00,0.00,7.00,paid,P1"
        in (root / "Amazon index.csv").read_text()
    )


def test_service_year_and_quarter() -> None:
    from datetime import date

    assert filing.service_year(date(2025, 9, 1)) == 2026
    assert filing.service_year(date(2026, 8, 31)) == 2026
    assert filing.quarter(date(2025, 9, 1)) == 1
    assert filing.quarter(date(2025, 11, 30)) == 1
    assert filing.quarter(date(2025, 12, 1)) == 2
    assert filing.quarter(date(2026, 2, 28)) == 2
    assert filing.quarter(date(2026, 3, 21)) == 3
    assert filing.quarter(date(2026, 8, 6)) == 4


def test_payment_date_falls_back_to_id() -> None:
    p = LedgerEntry.from_api(
        {"type": "PAYMENTS", "status": "APPLIED", "id": "260321-011506-abc123"}
    )
    from datetime import date

    assert filing.payment_date(p) == date(2026, 3, 21)


def test_unmatched_goes_under_service_year(tmp_path: Path) -> None:
    root, docs = tmp_path / "Amazon", tmp_path / "cache"
    cache_invoice(docs, "1L4K-0000-AAAA")
    run(root, docs, [invoice("1L4K-0000-AAAA", "$41.00", closed="Dec 8, 2025")])
    assert "Service Year 2026/No payment found/AmazonBusiness_Invoice_1L4K-0000-AAAA.pdf" in tree(
        root
    )


def test_migrating_unchanged_summary_is_a_move_not_a_rewrite(tmp_path: Path) -> None:
    root, docs = tmp_path / "Amazon", tmp_path / "cache"
    cache_invoice(docs, "1PAI-0000-AAAA")
    touch(docs / "payments" / "P1" / "Payment P1 receipt.pdf")
    rows = [payment("P1", "$10.00"), invoice("1PAI-0000-AAAA", "$10.00")]
    run(root, docs, rows)
    # Simulate the old flat layout: move the filed folder back to "Payments & Invoices".
    filed = root / "Service Year 2027" / "Q1 (Sep-Nov)" / "Payment - P1"
    old = root / "Payments & Invoices" / "Payment - P1"
    old.parent.mkdir(parents=True)
    filed.rename(old)

    entries = [LedgerEntry.from_api(r) for r in rows]
    plan = filing.build_plan(root, docs, entries, match_payments(entries))
    verbs = [a.verb for a in filing.changes_only(plan.actions)]
    assert "write" not in verbs
    assert verbs.count("move") == 3  # receipt, invoice, summary
