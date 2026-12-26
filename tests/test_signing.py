import json
from pathlib import Path

import pdfplumber
import pytest
from pypdf import PdfReader
from reportlab.pdfgen.canvas import Canvas
from typer.testing import CliRunner

from amazon_orders_invoices import filing, signing
from amazon_orders_invoices.cli import app
from amazon_orders_invoices.matching import match_payments
from amazon_orders_invoices.models import LedgerEntry
from tests.test_ledger import invoice, payment

runner = CliRunner()
PAID, UNPAID, NEW = "1PAI-0000-AAAA", "1UNP-0000-AAAA", "1NEW-0000-AAAA"


def make_invoice(
    path: Path, *, total: bool = True, crowded: bool = False, initials: bool = False
) -> Path:
    """A made-up invoice laid out like Amazon's: summary box on page 1, total again on page 2."""
    path.parent.mkdir(parents=True, exist_ok=True)
    c = Canvas(str(path), pagesize=(612, 792))
    c.setFont("Helvetica", 10)
    c.drawString(31, 792 - 226, "Total before tax")
    c.drawRightString(346, 792 - 226, "$12.00")
    if total:
        c.drawString(31, 792 - 266, "Amount due")
        c.drawRightString(371, 792 - 266, "$ 12.00 USD")
    c.line(31, 792 - 275, 371, 792 - 275)
    c.drawString(31, 792 - 306, "Pay by")
    c.drawString(31, 792 - 328, "Electronic funds transfer")
    c.drawString(285, 792 - 328, "Check")
    if initials:  # red pen strokes, like invoices initialed on a phone
        c.setStrokeColorRGB(1, 0.32, 0.32)
        c.bezier(306, 792 - 292, 320, 792 - 262, 340, 792 - 300, 364, 792 - 272)
        c.setStrokeColorRGB(0, 0, 0)
    if crowded:
        for y in range(272, 400, 8):
            c.drawString(31, 792 - y, "x" * 65)
    c.showPage()
    c.drawString(31, 700, "Amount due $12.00")
    c.save()
    return path


def name(ref: str) -> str:
    return f"AmazonBusiness_Invoice_{ref}.pdf"


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """One paid and one unpaid invoice filed, one downloaded but not filed."""
    root, data = tmp_path / "Amazon", tmp_path / "data"
    monkeypatch.setenv("AOI_DATA_DIR", str(data))
    monkeypatch.setenv("AOI_OUTPUT_DIR", str(root))
    monkeypatch.setenv("AOI_SIGNATURE", "SQE")
    data.mkdir()
    root.mkdir()
    rows = [
        payment("P1", "$12.00"),
        invoice(PAID, "$12.00"),
        invoice(UNPAID, "$12.00", status="CURRENT", closed=None),
    ]
    (data / "ledger.json").write_text(json.dumps(rows))
    for ref in (PAID, UNPAID):
        make_invoice(data / "documents" / "invoices" / name(ref))
    entries = [LedgerEntry.from_api(r) for r in rows]
    plan = filing.build_plan(root, data / "documents", entries, match_payments(entries))
    filing.apply(plan.actions)
    rows.append(invoice(NEW, "$12.00", status="CURRENT", closed=None))
    (data / "ledger.json").write_text(json.dumps(rows))
    make_invoice(data / "documents" / "invoices" / name(NEW))
    return root, data


def snapshot(folder: Path) -> dict[Path, bytes]:
    return {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def signed(folder: Path) -> set[str]:
    return {p.name for p in folder.rglob("AmazonBusiness_*.pdf") if signing.is_signed(p)}


@pytest.mark.parametrize("style", signing.STYLES)
@pytest.mark.parametrize("text", ["SQE", "Bartholomew Q. Longname-Example"])
def test_signature_sits_below_total_and_touches_nothing(
    tmp_path: Path, text: str, style: str
) -> None:
    pdf = make_invoice(tmp_path / "a.pdf")
    before = pdf.read_bytes()
    with pdfplumber.open(pdf) as doc:
        old_curves = len(doc.pages[0].curves)
    spot = signing.sign(pdf, signing.Signature(text, style), tmp_path / "originals")

    with pdfplumber.open(pdf) as doc:
        page, second = doc.pages
        ink = page.curves[old_curves:]
        assert ink and not second.curves
        x0, x1 = min(c["x0"] for c in ink), max(c["x1"] for c in ink)
        top, bottom = min(c["top"] for c in ink), max(c["bottom"] for c in ink)
        words = page.extract_words()
        assert "$ 12.00 USD" in page.extract_text()
    # The ink really is where find_spot said, so its collision check holds.
    assert (x0, top, x1, bottom) == pytest.approx(spot.box, abs=0.6)
    due = next(w for w in words if w["text"] == "due")
    assert due["bottom"] < top < due["bottom"] + 25
    assert not any(
        x0 < w["x1"] and w["x0"] < x1 and top < w["bottom"] and w["top"] < bottom for w in words
    )
    assert (tmp_path / "originals" / "a.pdf").read_bytes() == before
    assert text not in str(PdfReader(pdf).metadata)
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize(
    ("options", "message"),
    [({"total": False}, "no 'Amount due'"), ({"crowded": True}, "not enough clear space")],
)
def test_never_guesses_a_spot(tmp_path: Path, options: dict[str, bool], message: str) -> None:
    pdf = make_invoice(tmp_path / "a.pdf", **options)
    before = pdf.read_bytes()
    with pytest.raises(signing.SigningError, match=message):
        signing.sign(pdf, signing.Signature("SQE"), tmp_path / "originals")
    assert pdf.read_bytes() == before


def test_unsupported_character() -> None:
    with pytest.raises(signing.SigningError, match="山"):
        signing.Signature("山 Example")


def test_preview_changes_nothing(setup: tuple[Path, Path], tmp_path: Path) -> None:
    before = snapshot(tmp_path)
    result = runner.invoke(app, ["sign", "--all"])
    assert result.exit_code == 0
    assert "3 to sign" in result.output
    assert snapshot(tmp_path) == before


def test_signs_only_named_invoice_then_skips_it(setup: tuple[Path, Path], tmp_path: Path) -> None:
    root, data = setup
    result = runner.invoke(app, ["sign", PAID.lower(), "--apply"])
    assert result.exit_code == 0, result.output
    assert signed(root) == {name(PAID)}
    assert signed(data) == set()  # originals and downloads untouched
    before = snapshot(tmp_path)
    again = runner.invoke(app, ["sign", PAID, "--apply"])
    assert "1 already signed" in again.output
    assert snapshot(tmp_path) == before


def test_unpaid_includes_not_yet_filed(setup: tuple[Path, Path]) -> None:
    root, _ = setup
    assert runner.invoke(app, ["sign", "--unpaid", "--apply"]).exit_code == 0
    assert signed(root) == {name(UNPAID)}
    # Filing carries the signed copy over, and leaves nothing more to do.
    assert runner.invoke(app, ["file", "--apply"]).exit_code == 0
    assert signed(root) == {name(UNPAID), name(NEW)}
    assert "already filed" in runner.invoke(app, ["file"]).output


def test_one_bad_pdf_does_not_stop_the_rest(setup: tuple[Path, Path]) -> None:
    root, _ = setup
    (root / "Unpaid invoices" / name(UNPAID)).write_bytes(b"not a pdf")
    result = runner.invoke(app, ["sign", "--all", "--apply"])
    assert result.exit_code == 1
    assert "2 signed" in result.output and f"problem: {name(UNPAID)}" in result.output


@pytest.mark.parametrize("args", [[], [PAID, "--all"], ["--unpaid", "--all"]])
def test_needs_exactly_one_selection(setup: tuple[Path, Path], args: list[str]) -> None:
    result = runner.invoke(app, ["sign", *args])
    assert result.exit_code == 1 and "just one" in result.output


def test_blank_signature_and_unknown_invoice(
    setup: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    result = runner.invoke(app, ["sign", "9ZZZ-0000-ZZZZ"])
    assert result.exit_code == 1 and "not an invoice in the last fetch" in result.output
    monkeypatch.setenv("AOI_SIGNATURE", "  ")
    result = runner.invoke(app, ["sign", "--all"])
    assert result.exit_code == 1 and "AOI_SIGNATURE" in result.output


def test_style_setting(setup: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    root, _ = setup
    monkeypatch.setenv("AOI_SIGNATURE_STYLE", "crayon")
    result = runner.invoke(app, ["sign", PAID, "--apply"])
    assert result.exit_code == 1 and "print, cursive, flowing, rounded" in result.output
    assert signed(root) == set()

    used: list[str] = []
    real = signing.Signature

    def spy(text: str, style: str) -> signing.Signature:
        used.append(style)
        return real(text, style)

    monkeypatch.setattr(signing, "Signature", spy)
    monkeypatch.setenv("AOI_SIGNATURE_STYLE", " Cursive ")
    assert runner.invoke(app, ["sign", PAID, "--apply"]).exit_code == 0
    assert used == ["cursive"] and signed(root) == {name(PAID)}


def test_hand_initialed_invoice_is_left_alone(setup: tuple[Path, Path]) -> None:
    root, _ = setup
    pdf = make_invoice(root / "Unpaid invoices" / name(UNPAID), initials=True)
    before = pdf.read_bytes()
    assert signing.state(pdf) is signing.State.MARKED
    result = runner.invoke(app, ["sign", "--all", "--apply"])
    assert result.exit_code == 0, result.output
    assert "2 signed" in result.output and "skipped (initialed by hand)" in result.output
    assert pdf.read_bytes() == before


@pytest.mark.parametrize("options", [{}, {"crowded": True}, {"total": False}])
def test_ordinary_invoice_is_not_mistaken_for_initialed(
    tmp_path: Path, options: dict[str, bool]
) -> None:
    pdf = make_invoice(tmp_path / "a.pdf", **options)
    assert signing.state(pdf) is signing.State.UNSIGNED
