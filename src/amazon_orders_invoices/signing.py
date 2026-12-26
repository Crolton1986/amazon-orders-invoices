"""Stamp a handwritten-style signature under "Amount due" on page 1 of invoice PDFs.

The text comes from AOI_SIGNATURE and the font from AOI_SIGNATURE_STYLE. It is
drawn as outlines, so its real ink extent is known and it is only placed where it touches
no existing text or rule.
"""

from __future__ import annotations

import math
import re
import shutil
from dataclasses import dataclass, field
from enum import StrEnum
from importlib.resources import as_file, files
from pathlib import Path
from typing import Any

import pdfplumber
from fontTools.pens.basePen import BasePen
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject

from amazon_orders_invoices.models import Kind, LedgerEntry

STYLES = {
    "print": "NothingYouCouldDo.ttf",
    "cursive": "Cedarville-Cursive.ttf",
    "flowing": "MrDeHaviland-Regular.ttf",
    "rounded": "Sacramento-Regular.ttf",
}
SIGNED_KEY = "/AOISigned"  # PDF metadata flag; holds no name
INK = "0.08 0.14 0.47 rg"  # dark blue
TILT = math.radians(3)
MAX_SIZE, MIN_SIZE = 32.0, 9.0
GAP = 1.5  # points kept clear around the ink
MARK_REACH = 45.0  # colored ink this close under the total is someone's initials
RULE_REACH = 20.0  # a divider this close under the total may sit above the signature

Box = tuple[float, float, float, float]  # x0, top, x1, bottom; origin at the page's top left
_MONEY = re.compile(r"^\(?-?\$?[\d,]*\.\d{2}\)?$")


class SigningError(RuntimeError):
    pass


class _PathPen(BasePen):  # type: ignore[misc]
    """Collects glyph outlines as PDF path operators."""

    def __init__(self, glyphs: Any) -> None:
        super().__init__(glyphs)
        self.ops: list[str] = []

    def _add(self, op: str, *points: tuple[float, float]) -> None:
        self.ops.append(" ".join(f"{x:.3f} {y:.3f}" for x, y in points) + f" {op}")

    def _moveTo(self, pt: tuple[float, float]) -> None:
        self._add("m", pt)

    def _lineTo(self, pt: tuple[float, float]) -> None:
        self._add("l", pt)

    def _curveToOne(
        self, pt1: tuple[float, float], pt2: tuple[float, float], pt3: tuple[float, float]
    ) -> None:
        self._add("c", pt1, pt2, pt3)

    def _closePath(self) -> None:
        self.ops.append("h")


class Signature:
    """Text laid out in one of the handwriting fonts, scalable to any size."""

    def __init__(self, text: str, style: str = "print") -> None:
        self.text = " ".join(text.split())
        if not self.text:
            raise SigningError("the signature is blank")
        if style not in STYLES:
            raise SigningError(f"unknown style '{style}' (choose {', '.join(STYLES)})")
        with as_file(files("amazon_orders_invoices") / "fonts" / STYLES[style]) as path:
            font = TTFont(path)
        cmap = font.getBestCmap()
        unknown = sorted({c for c in self.text if ord(c) not in cmap})
        if unknown:
            raise SigningError(f"the {style} style has no character for: {' '.join(unknown)}")
        self._glyphs = font.getGlyphSet()
        self._names = [cmap[ord(c)] for c in self.text]
        self._em = float(font["head"].unitsPerEm)
        self.bounds = self._measure()  # at 1pt, y up

    def _draw(self, pen: Any, size: float, x: float, y: float) -> None:
        k = size / self._em
        cos, sin = k * math.cos(TILT), k * math.sin(TILT)
        advance = 0.0
        for name in self._names:
            glyph = self._glyphs[name]
            matrix = (cos, sin, -sin, cos, x + advance * cos, y + advance * sin)
            glyph.draw(TransformPen(pen, matrix))
            advance += glyph.width

    def _measure(self) -> Box:
        pen = BoundsPen(self._glyphs)
        self._draw(pen, 1.0, 0.0, 0.0)
        if pen.bounds is None:
            raise SigningError("the signature has nothing to draw")
        x0, y0, x1, y1 = pen.bounds
        return (float(x0), float(y0), float(x1), float(y1))

    def size_on_page(self, size: float) -> tuple[float, float]:
        x0, y0, x1, y1 = self.bounds
        return (x1 - x0) * size, (y1 - y0) * size

    def content(self, box: Box, size: float, page_height: float) -> bytes:
        """PDF drawing operators that put the ink exactly in box."""
        pen = _PathPen(self._glyphs)
        x0, y0, _, _ = self.bounds
        self._draw(pen, size, box[0] - x0 * size, page_height - box[3] - y0 * size)
        return "\n".join(["q", INK, *pen.ops, "f", "Q"]).encode("ascii")


@dataclass(frozen=True)
class Spot:
    box: Box
    size: float
    page_height: float


def _overlaps(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _total_line(words: list[dict[str, Any]]) -> Box | None:
    """The first "Amount due <money>" line, from its label to the end of the amount."""
    for i, word in enumerate(words[:-1]):
        due = words[i + 1]
        if word["text"].lower() != "amount" or due["text"].lower().rstrip(":") != "due":
            continue
        middle = (word["top"] + word["bottom"]) / 2
        amount = [
            w
            for w in words
            if w["top"] < middle < w["bottom"]
            and w["x0"] >= due["x1"]
            and (w["text"] in ("$", "USD") or _MONEY.match(w["text"]))
        ]
        if any(_MONEY.match(w["text"]) for w in amount):
            line = [word, due, *amount]
            return (
                word["x0"],
                min(w["top"] for w in line),
                max(w["x1"] for w in line),
                max(w["bottom"] for w in line),
            )
    return None


def find_spot(pdf: Path, signature: Signature) -> Spot:
    """The largest clear place for the signature just under the page 1 total."""
    with pdfplumber.open(pdf) as doc:
        page = doc.pages[0]
        if page.rotation or tuple(page.bbox[:2]) != (0, 0):
            raise SigningError("page 1 has an unusual orientation")
        height = float(page.height)
        words = page.extract_words()
        marks = [
            (float(o["x0"]), float(o["top"]), float(o["x1"]), float(o["bottom"]))
            for o in [*page.lines, *page.rects, *page.curves, *page.images]
        ]
    total = _total_line(words)
    if total is None:
        raise SigningError("no 'Amount due' total found on page 1")
    left, _, right, bottom = total
    blocked = [(w["x0"], w["top"], w["x1"], w["bottom"]) for w in words]
    # Something behind the total itself is a background, not an obstacle.
    blocked += [m for m in marks if not (m[1] <= total[1] and m[3] >= bottom)]
    rules = [
        m[3]
        for m in marks
        if m[3] - m[1] < 2 and bottom <= m[1] <= bottom + RULE_REACH and m[0] < right < m[2] + GAP
    ]
    size = MAX_SIZE
    while size >= MIN_SIZE:
        width, tall = signature.size_on_page(size)
        for start in [bottom, *sorted(rules)]:
            top = start + GAP
            box = (right - width, top, right, top + tall)
            clear = (box[0] - GAP, top - GAP / 2, right + GAP, box[3] + GAP)
            if box[0] >= left and not any(_overlaps(clear, b) for b in blocked):
                return Spot(box, size, height)
        size -= 0.5
    raise SigningError("not enough clear space under the total")


def is_signed(pdf: Path) -> bool:
    return SIGNED_KEY in (PdfReader(pdf).metadata or {})


def _is_colored(color: Any) -> bool:
    if not isinstance(color, (tuple, list)) or len(color) not in (3, 4):
        return False
    channels = [float(c) for c in color[:3]]
    return max(channels) - min(channels) > 0.2


def is_marked_by_hand(pdf: Path) -> bool:
    """Whether page 1 has colored pen strokes around the total, as when initialed by hand."""
    with pdfplumber.open(pdf) as doc:
        page = doc.pages[0]
        total = _total_line(page.extract_words())
        if total is None:
            return False
        ink = [
            c
            for c in page.curves
            if c["bottom"] - c["top"] > 4
            and (
                (c.get("fill") and _is_colored(c.get("non_stroking_color")))
                or (c.get("stroke") and _is_colored(c.get("stroking_color")))
            )
        ]
        ink += [a for a in page.annots if str(a["data"].get("Subtype")) in ("/'Ink'", "/'Stamp'")]
        area = (total[0], total[1], total[2] + GAP, total[3] + MARK_REACH)
        return any(_overlaps(area, (i["x0"], i["top"], i["x1"], i["bottom"])) for i in ink)


class State(StrEnum):
    SIGNED = "signed"  # by this tool
    MARKED = "marked"  # initialed by hand
    UNSIGNED = "unsigned"


def state(pdf: Path) -> State:
    if is_signed(pdf):
        return State.SIGNED
    return State.MARKED if is_marked_by_hand(pdf) else State.UNSIGNED


def sign(pdf: Path, signature: Signature, originals: Path) -> Spot:
    """Stamp pdf in place, keeping an untouched copy in originals."""
    spot = find_spot(pdf, signature)
    writer = PdfWriter(clone_from=pdf)
    page = writer.pages[0]
    overlay = PdfWriter().add_blank_page(page.mediabox.width, page.mediabox.height)
    stream = DecodedStreamObject()
    stream.set_data(signature.content(spot.box, spot.size, spot.page_height))
    overlay[NameObject("/Contents")] = stream
    page.merge_page(overlay)
    writer.add_metadata({SIGNED_KEY: "true"})

    originals.mkdir(parents=True, exist_ok=True)
    backup = originals / pdf.name
    if not backup.exists():
        shutil.copy2(pdf, backup)
    temp = pdf.with_name(pdf.name + ".tmp")
    try:
        with temp.open("wb") as f:
            writer.write(f)
        temp.replace(pdf)
    finally:
        temp.unlink(missing_ok=True)
    return spot


@dataclass
class Report:
    done: list[Path] = field(default_factory=list)
    already: int = 0
    marked: list[Path] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def sign_all(
    paths: list[Path], signature: Signature, originals: Path, *, apply: bool = True
) -> Report:
    """Sign each PDF that has no signature yet. Without apply, only check that it would work."""
    report = Report()
    for path in paths:
        try:
            found = state(path)
            if found is State.SIGNED:
                report.already += 1
                continue
            if found is State.MARKED:
                report.marked.append(path)
                continue
            if apply:
                sign(path, signature, originals)
            else:
                find_spot(path, signature)
        except Exception as exc:  # one unreadable or locked PDF must not stop the rest
            report.problems.append(f"{path.name}: {exc}")
            continue
        report.done.append(path)
    return report


def find_targets(root: Path, documents_dir: Path, references: list[str]) -> dict[str, list[Path]]:
    """Each invoice's filed PDFs under root, or its downloaded copy if it isn't filed yet."""

    def invoices(folder: Path) -> list[Path]:
        return sorted(folder.rglob("AmazonBusiness_Invoice_*.pdf")) if folder.is_dir() else []

    filed, cached = invoices(root), invoices(documents_dir / "invoices")
    return {
        ref: [p for p in filed if ref in p.name] or [p for p in cached if ref in p.name]
        for ref in references
    }


def invoice_entries(entries: list[LedgerEntry]) -> dict[str, LedgerEntry]:
    return {e.reference: e for e in entries if e.kind is Kind.INVOICE and e.reference}
