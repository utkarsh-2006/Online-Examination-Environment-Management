"""PDF importer (PyMuPDF), with OCR fallback for scanned pages.

Digital pages: spans -> visual lines (rows) with font size/bold, sub/superscript
detection, two-column ordering, header/footer removal, table detection
(PyMuPDF find_tables) and image extraction positioned in reading order so that
images attach to the question they appear in.

Scanned pages (no text layer, mostly image): rendered at 200 dpi and OCR'd; each
line keeps its OCR confidence so low-confidence questions are flagged for
review. Every block keeps its page number.

Resource rules (the demo runs on a 512 MB / 0.15 CPU host):
  * Table detection uses PyMuPDF's line-based finder only. PyMuPDF >= 2.x, by
    default, first runs an ONNX layout network (pymupdf-layout) on every page;
    that path crashed the process with a native access violation (exit 139 /
    SIGSEGV on Render) and costs a lot of memory, so it is always disabled.
    The finder only runs on pages that actually draw ruling lines.
  * Pages are processed one at a time; page images exist only while one page
    is being OCR'd. Page count, OCR page count and process memory are bounded
    (see the EXAMFORGE_* settings below); exceeding a limit stops with a clear
    message instead of letting the host kill the server.
"""
from __future__ import annotations

import gc
import inspect
import os
import re
import statistics
from collections import Counter
from dataclasses import dataclass, field
from typing import Optional

import pymupdf as fitz  # PyMuPDF

from ..richtext import escape, sanitize, to_plain
from ..schema import ImportResult
from .. import resources
from . import figures, ocr
from .assets import AssetStore
from .blocks import Block
from .segmenter import ANSWER_KEY_HEADING, SECTION_HEADING, SECTION_TYPE_HINTS, segment

DECORATION = re.compile(r"^[\s*~=#]{5,}$|^\s*(?:[-–]\s+){4,}[-–]\s*$")  # "**********" end-of-paper rules, "- - - - -" separators
# a running header that carries a value: "Q. Code:828841", "Paper code: 4521" (kept once, as paper metadata)
KEYED_HEADER = re.compile(r"^\s*[A-Za-z][A-Za-z. ]{1,24}?code\s*[:：]\s*[A-Za-z0-9/\-]{2,20}\s*$", re.I)
PREVIEW_ZOOM = 1.4  # source-page previews for checking image associations (~100 dpi)

MATH_FONT = re.compile(r"opensymbol|symbol|math|mt\s*extra|euclid|stix|cmsy|cmmi|cmex|mathtype", re.I)
MATH_CHARS = re.compile(r"[=<>≤≥±∑∫√∞∨¿∂∆πωθλμσ+−×÷|()\[\]{}^]")
PAGE_NO = re.compile(r"^\s*(?:page\s*)?\d{1,4}(?:\s*(?:of|/)\s*\d{1,4})?\s*$|^\s*[-–]\s*\d{1,4}\s*[-–]\s*$", re.I)

MAX_PAGES = int(os.environ.get("EXAMFORGE_MAX_PDF_PAGES") or "80")
MAX_OCR_PAGES = int(os.environ.get("EXAMFORGE_MAX_OCR_PAGES") or "25")
OCR_DPI = int(os.environ.get("EXAMFORGE_OCR_DPI") or "200")

try:
    import pymupdf.table as _pymupdf_table
except ImportError:  # pragma: no cover - very old PyMuPDF
    _pymupdf_table = None
# PyMuPDF 2.x: never let find_tables call the ONNX layout model (older versions have no such step)
_FIND_TABLES_KW = ({"use_layout": False}
                   if _pymupdf_table is not None and "use_layout" in inspect.signature(_pymupdf_table.find_tables).parameters else {})

PdfLimitError = resources.ResourceLimitError


def _has_rulings(page) -> bool:
    """True when the page draws enough horizontal/vertical lines or rectangles to form a table grid."""
    try:
        n = 0
        for d in page.get_drawings():
            for it in d.get("items", ()):
                if it[0] == "re":
                    n += 2
                elif it[0] == "l":
                    p1, p2 = it[1], it[2]
                    if abs(p1.x - p2.x) < 1.5 or abs(p1.y - p2.y) < 1.5:
                        n += 1
                if n >= 4:
                    return True
        return False
    except Exception:
        return True  # cannot tell: let the (line-based) finder decide


@dataclass
class Item:
    x0: float
    y0: float
    x1: float
    y1: float
    kind: str = "line"  # line | image | table
    rich: str = ""
    plain: str = ""
    size: float = 0
    bold: bool = False
    conf: Optional[float] = None
    block: Optional[Block] = None
    parts: list = field(default_factory=list)
    style: str = ""  # "group_instruction": text of a row that spans a question grid


def _span_rich(span: dict, line_size: float, baseline: float, main_box=None) -> str:
    t = escape(span["text"])
    if not t.strip():
        return t
    flags = span.get("flags", 0)
    size = span.get("size", line_size)
    oy = span.get("origin", (0, baseline))[1]
    if flags & 1:  # superscript flag
        return f"<sup>{t}</sup>"
    if size < line_size * 0.82:
        if oy > baseline + size * 0.15:
            return f"<sub>{t}</sub>"
        if oy < baseline - size * 0.15:
            return f"<sup>{t}</sup>"
        if main_box is not None and "bbox" in span:
            # equation editors often keep one baseline origin and move the glyph box instead ("W₁₆")
            y0, y1 = span["bbox"][1], span["bbox"][3]
            if y1 > main_box[3] + line_size * 0.1 and y0 > main_box[1]:
                return f"<sub>{t}</sub>"
            if y0 < main_box[1] - line_size * 0.1 and y1 < main_box[3]:
                return f"<sup>{t}</sup>"
    if flags & 2:
        t = f"<i>{t}</i>"
    if flags & 16 or "bold" in span.get("font", "").lower():
        t = f"<b>{t}</b>"
    return t


def _cell_text(page, rect) -> str:
    """Text inside `rect`, as visual lines read left to right.

    Spans in another font (a "−" set in a fallback font, a symbol) are often
    separate lines in the text layer; joining by block order would move them
    to the end ("ε = N × ΔΦ/Δt … sign −"). Spans are grouped by vertical overlap
    and sorted by x instead."""
    spans = []
    d = page.get_text("dict", clip=rect, flags=fitz.TEXTFLAGS_TEXT)
    for blk in d.get("blocks", []):
        for ln in blk.get("lines", []):
            for s in ln.get("spans", []):
                if s["text"].strip():
                    spans.append((fitz.Rect(s["bbox"]), s["text"]))
    rows: list[list] = []  # [y0, y1, [(x0, text)]]
    for r, t in sorted(spans, key=lambda x: (x[0].y0, x[0].x0)):
        mid = (r.y0 + r.y1) / 2
        for row in rows:
            if row[0] <= mid <= row[1]:
                row[2].append((r.x0, r.x1, t))
                row[0], row[1] = min(row[0], r.y0), max(row[1], r.y1)
                break
        else:
            rows.append([r.y0, r.y1, [(r.x0, r.x1, t)]])
    lines = []
    for _, _, parts in rows:
        parts.sort()
        text, prev_x1 = "", None
        for x0, x1, t in parts:
            if prev_x1 is not None and x0 - prev_x1 > 1.5 and not text.endswith(" ") and not t.startswith(" "):
                text += " "
            text += t
            prev_x1 = x1
        lines.append(text.strip())
    return "\n".join(lines).strip()


def _join_cell_lines(text: str) -> str:
    """Join the visual lines of one table cell.

    A narrow column wraps a value that is one token in the source: "20" / "0" is 200, "60-" / "70" is 60-70 and
    "Mathematic" / "s" is "Mathematics". Those wraps are joined without a space; ordinary wrapped words
    ("Dividend yield" / "(percent)") keep one."""
    out = ""
    for ln in (x.strip() for x in (text or "").split("\n")):
        if not ln:
            continue
        if not out:
            out = ln
        elif (re.search(r"\d$", out) and re.fullmatch(r"\d{1,3}", ln) and re.search(r"(?:^|\s)\d{1,3}$", out)) \
                or re.search(r"[A-Za-z0-9][-–]$", out) and re.match(r"[A-Za-z0-9]", ln) \
                or re.search(r"[a-z]$", out) and re.fullmatch(r"[a-z]{1,2}", ln):
            out += ln
        else:
            out += " " + ln
    return out


def _table_rows(page, t) -> list[list[str]]:
    """Cell text read from the page's text layer by cell rectangle.

    The table finder's own extract() orders characters one by one, which breaks
    ligature glyphs ("flux" came out as "ful x", "difference" as "difef rence");
    reading each cell rectangle with get_text keeps the text layer's order."""
    fallback = t.extract()
    out: list[list[str]] = []
    try:
        for r_i, row in enumerate(t.rows):
            cells = []
            for c_i, bbox in enumerate(row.cells):
                txt = ""
                if bbox is not None:
                    txt = _cell_text(page, fitz.Rect(bbox))
                if not txt and r_i < len(fallback) and c_i < len(fallback[r_i]):
                    txt = fallback[r_i][c_i] or ""
                cells.append(txt)
            out.append(cells)
        return out
    except Exception:
        return fallback


# ---- question grids: papers that set every question in a bordered table (No. | question | marks) ----
QNUM_CELL = re.compile(r"^\s*(?:Q\.?\s*)?(\d{1,3})\s*[.)]?\s*$")
MARKS_CELL = re.compile(r"^\s*[(\[]?\s*(\d{1,2}(?:\.\d)?)\s*[)\]]?\s*$")


def _col_edges(t) -> Optional[list[float]]:
    for row in t.rows:
        if row.cells and all(c is not None for c in row.cells):
            return [c[0] for c in row.cells] + [row.cells[-1][2]]
    return None


def _grid_hits(rows: list[list[str]]) -> int:
    """Rows that read "question number | question text (| marks)"."""
    hits = 0
    for r in rows:
        if len(r) < 3:  # "number | answer" is an answer key, not a question grid
            continue
        body = " ".join(c for c in r[1:-1] if c)
        # a marks column: "1 | Electric potential … | a | Coulomb (C)" is a match table
        marks_ok = not (r[-1] or "").strip() or MARKS_CELL.match(r[-1])
        if QNUM_CELL.match(r[0] or "") and len(body) >= 30 and marks_ok:
            hits += 1
    return hits


def _is_question_grid(t, rows: list[list[str]], prev_edges: Optional[list[float]]) -> bool:
    if max((len(r) for r in rows), default=0) < 3:
        return False
    if rows and any(c and len(c) <= 40 and re.search(r"\b(?:answers?|solutions?|key|expected response)\b", c, re.I)
                    for c in rows[0]):
        return False  # an answer-key table: a short "Answer" column header
    if _grid_hits(rows) >= 1:
        return True
    # a page holding only the continuation of a question set in the same grid as the previous page
    edges = _col_edges(t)
    if prev_edges and edges and len(edges) == len(prev_edges) and all(abs(a - b) < 4 for a, b in zip(edges, prev_edges)):
        return all(not (r[0] or "").strip() or QNUM_CELL.match(r[0]) for r in rows if len(r) > 1) \
            and sum(len(" ".join(c for c in r[1:] if c)) for r in rows) >= 30
    return False


def _is_text_fragment(rows: list[list[str]]) -> bool:
    """A "table" the line finder carved out of a question grid's own ruling: long sentences with mostly empty
    cells beside them. Real data tables have short, mostly filled cells."""
    cells = [c for r in rows for c in r]
    if not cells:
        return False
    blank = lambda c: not (c or "").strip() or bool(DECORATION.match(c or ""))  # noqa: E731
    empty = sum(1 for c in cells if blank(c))
    longest = max(len((c or "").replace("\n", " ")) for c in cells)
    ncols = max(len(r) for r in rows)
    empty_col = any(all(blank(r[j]) if j < len(r) else True for r in rows) for j in range(ncols))
    return (longest > 50 and empty >= 0.25 * len(cells)) or empty_col


def _inside(i: Item, r) -> bool:
    cy = (i.y0 + i.y1) / 2
    return i.x0 >= r[0] - 2 and i.x1 <= r[2] + 2 and r[1] - 1 <= cy <= r[3] + 1


def _apply_question_grid(t, items: list[Item], pno: int, edges_hint: Optional[list[float]] = None) -> list[Item]:
    """Read a question grid as text instead of as a data table.

    The number cell becomes a question-start marker (with the marks cell's value), the question cell's lines
    and images stay in reading order, and a row that spans the grid (shared instructions such as the
    assertion–reason options) is tagged so the segmenter does not glue it onto the previous question."""
    W = t.bbox[2] - t.bbox[0]
    for row in t.rows:
        cells = list(row.cells or [])
        real = [c for c in cells if c is not None]
        if not real:
            continue
        rb = row.bbox
        if (cells[0] is not None and cells[0][2] - cells[0][0] > 0.6 * W) or (len(real) == 1 and real[0][2] - real[0][0] > 0.6 * W):
            spanning = sorted((i for i in items if i.kind == "line" and _inside(i, rb)), key=lambda i: (i.y0, i.x0))
            if spanning and not SECTION_HEADING.match(spanning[0].plain.strip()):
                for i in spanning:
                    i.style = "group_instruction"
    # number and marks columns, by the grid's column edges (the finder does not always split every row)
    edges = _col_edges(t) or edges_hint
    if not edges or len(edges) < 3:
        return items
    tx0, ty0, tx1, ty1 = t.bbox
    in_band = lambda i: i.kind == "line" and i.style != "group_instruction" and ty0 - 1 <= (i.y0 + i.y1) / 2 <= ty1 + 1  # noqa: E731
    # justified text can put the number, the first line of the question and the marks in one text-layer line:
    # "10 A. Due to narrowing … small 2" -> "10" | "A. Due to narrowing … small" | "2"
    split: list[Item] = []
    for i in items:
        if not (in_band(i) and edges[0] - 2 <= i.x0 <= edges[1] and i.x1 > edges[1] + 4):
            continue
        m = re.match(r"^\s*(\d{1,3})\s+(\S.*)$", i.plain)
        if not m:
            continue
        num = Item(i.x0, i.y0, min(i.x1, edges[1]), i.y1, rich=m.group(1), plain=m.group(1), size=i.size)
        split.append(num)
        i.plain = m.group(2)
        i.rich = re.sub(r"^((?:\s|<[^>]+>)*)\d{1,3}\s+", r"\1", i.rich, count=1)
        i.x0 = edges[1]
        mt = re.search(r"\s(\d{1,2}(?:\.\d)?)\s*$", i.plain)
        if mt and len(edges) >= 4 and i.x1 > edges[-2]:
            split.append(Item(edges[-2], i.y0, i.x1, i.y1, rich=mt.group(1), plain=mt.group(1), size=i.size))
            i.plain = i.plain[: mt.start()].rstrip()
            i.rich = re.sub(r"\s+\d{1,2}(?:\.\d)?((?:\s|<[^>]+>)*)$", r"\1", i.rich, count=1)
            i.x1 = edges[-2]
    items = items + split
    nums = sorted((i for i in items if in_band(i) and i.x0 >= edges[0] - 2 and i.x1 <= edges[1] + 2 and QNUM_CELL.match(i.plain)),
                  key=lambda i: i.y0)
    marks_col = [i for i in items if len(edges) >= 4 and in_band(i) and i.x0 >= edges[-2] - 2 and i.x1 <= edges[-1] + 2
                 and MARKS_CELL.match(i.plain)]
    used: set[int] = set()
    row_tops = sorted(r.bbox[1] for r in t.rows if r.bbox)
    for k, num in enumerate(nums):
        nxt_y = nums[k + 1].y0 if k + 1 < len(nums) else ty1 + 1
        mk = next((i for i in sorted(marks_col, key=lambda i: i.y0) if id(i) not in used and num.y0 - 6 <= (i.y0 + i.y1) / 2 < nxt_y - 1), None)
        marks = float(MARKS_CELL.match(mk.plain).group(1)) if mk else None
        if mk:
            used.add(id(mk))
        items = [i for i in items if i is not num and i is not mk]
        n = QNUM_CELL.match(num.plain).group(1)
        blk = Block(kind="para", text=f"{n}.", plain=f"{n}.", page=pno, locator=f"page {pno}", style="qnum", marks=marks)
        # the number may be centred against a multi-line question: start the question at its row's top edge
        tops = [y for y in row_tops if y <= num.y0 + 1 and num.y0 - y <= 1.6 * max(num.size, 8) + 4]
        y0 = min(num.y0 - 2.5, max(tops) + 0.05) if tops else num.y0 - 2.5
        items.append(Item(num.x0, y0, num.x1, y0 + 1, kind="qnum", block=blk))
    return items


OVERLINE = {1: "\u0305", 2: "\u033f"}  # combining overline / double overline: X̄ (mean), X̿ (grand mean)
MAX_BARS = 1500  # more short strokes than this on one page is a drawing, not equations: skip overbar recovery


def _thin_bars(page) -> list:
    """Short horizontal strokes (filled hairline rectangles or lines) that equation editors draw as overbars."""
    bars = []
    try:
        drawings = page.get_drawings()
    except Exception:  # noqa: BLE001 - a broken drawing list must not stop the import
        return bars
    for d in drawings:
        r = d.get("rect")
        if r is None or not (2.5 <= r.width <= 20 and r.height <= 1.2):
            continue
        if any(it[0] not in ("re", "l") for it in d.get("items", [])):
            continue
        bars.append(r)
    return bars


def _recover_overbars(page, flags, bars) -> tuple[dict, list]:
    """Map span key -> span text with combining overlines, for letters that have an overbar drawn right above them.

    A bar counts only when it is about one glyph wide, sits on the glyph's top edge, the glyph is a letter in italic /
    equation type, and no glyph rests on the bar from above (that would be a fraction bar). Bars near equation text
    that cannot be attributed this way are returned so the question can be flagged.
    """
    if len(bars) > MAX_BARS:  # hatching / charts drawn as thousands of strokes: not equation overbars
        return {}, []
    raw = page.get_text("rawdict", flags=flags)
    by_row: dict = {}  # glyphs indexed by the 8 pt band of their top edge, so each bar only looks at nearby glyphs
    for blk in raw.get("blocks", []):
        for ln in blk.get("lines", []):
            for s in ln.get("spans", []):
                text = "".join(c["c"] for c in s.get("chars", []))
                key = (tuple(round(v, 1) for v in s["bbox"]), text)
                mathy = bool(s.get("flags", 0) & 2) or bool(MATH_FONT.search(s.get("font", "")))
                for i, c in enumerate(s.get("chars", [])):
                    by_row.setdefault(int(c["bbox"][1] // 8), []).append((key, i, c, mathy))

    def near(y_from: float, y_to: float):
        for band in range(int(y_from // 8), int(y_to // 8) + 1):
            yield from by_row.get(band, ())

    marks: dict = {}
    unattributed = []
    for b in bars:
        best = None
        for key, i, c, mathy in near(b.y0 - 12, b.y0 + 4):
            cx0, cy0, cx1, cy1 = c["bbox"]
            w, hgt = cx1 - cx0, cy1 - cy0
            if w <= 0 or hgt <= 0:
                continue
            if not (cx0 - 2.5 <= b.x0 and b.x1 <= cx1 + 2.5 and 0.6 * w <= b.width <= 1.8 * w):
                continue
            if not (cy0 - 4 <= b.y0 and b.y1 <= cy0 + 0.3 * hgt):
                continue
            dist = abs((b.x0 + b.x1) / 2 - (cx0 + cx1) / 2)
            if best is None or dist < best[0]:
                best = (dist, key, i, c, mathy)
        if best is None:
            continue
        _, key, i, c, mathy = best
        # a glyph resting on the bar from above makes it a fraction bar
        fraction = any(cc is not c and cc["bbox"][0] < b.x1 and cc["bbox"][2] > b.x0 and cc["bbox"][1] < b.y0
                       and cc["bbox"][3] > b.y0 - 1.5 and cc["c"].strip() for _, _, cc, _ in near(b.y0 - 48, b.y0))
        if fraction:
            continue
        if c["c"].isalpha() and mathy:
            marks.setdefault(key, {}).setdefault(i, 0)
            marks[key][i] += 1
        else:
            unattributed.append(b)
    out = {}
    for key, pos in marks.items():
        text = key[1]
        out[key] = "".join(ch + (OVERLINE.get(min(pos.get(i, 0), 2), "") if pos.get(i) else "") for i, ch in enumerate(text))
    return out, unattributed


def _page_lines(page) -> list[Item]:
    flags = fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES
    d = page.get_text("dict", flags=flags)
    bars = _thin_bars(page)
    overbars, lost = _recover_overbars(page, flags, bars) if bars else ({}, [])
    items: list[Item] = []
    for blk in d.get("blocks", []):
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines", []):
            spans = [s for s in ln.get("spans", []) if s.get("text")]
            if not spans:
                continue
            recovered = False
            if overbars:
                fixed = []
                for s in spans:
                    new = overbars.get((tuple(round(v, 1) for v in s["bbox"]), s["text"]))
                    if new is not None:
                        s = dict(s, text=new)
                        recovered = True
                    fixed.append(s)
                spans = fixed
            lx0, ly0, lx1, ly1 = ln["bbox"]
            lost_here = any(lx0 - 2 <= b.x0 and b.x1 <= lx1 + 2 and ly0 - 4 <= b.y0 <= ly0 + 0.3 * (ly1 - ly0) for b in lost)
            sizes = [s["size"] for s in spans if s["text"].strip()]
            line_size = max(sizes) if sizes else spans[0]["size"]
            # dominant baseline = origin y of the largest span
            big = max(spans, key=lambda s: s["size"])
            baseline = big.get("origin", (0, ln["bbox"][3]))[1]
            parts_rich, ref_box = [], big.get("bbox")
            for s in spans:
                parts_rich.append(_span_rich(s, line_size, baseline, ref_box))
                if s["text"].strip() and s.get("size", line_size) >= line_size * 0.82 and "bbox" in s:
                    ref_box = s["bbox"]  # a script is judged against the full-size glyph it follows ("W" in W₁₆)
            rich = "".join(parts_rich)
            plain = "".join(s["text"] for s in spans)
            if not plain.strip():
                continue
            bold_chars = sum(len(s["text"].strip()) for s in spans if s.get("flags", 0) & 16 or "bold" in s.get("font", "").lower())
            total = sum(len(s["text"].strip()) for s in spans)
            x0, y0, x1, y1 = ln["bbox"]
            # equation-editor glyphs (OpenSymbol, Symbol, Cambria Math, MT Extra …): the formula's layout may not survive
            math = any(MATH_FONT.search(s.get("font", "")) and MATH_CHARS.search(s["text"]) for s in spans)
            # "math_lost": a drawn symbol (bar) over this line could not be placed; "math_bar": overbars were recovered
            style = "math_lost" if lost_here and (math or recovered) else "math_bar" if recovered else "math" if math else ""
            items.append(Item(x0, y0, x1, y1, rich=rich, plain=plain, size=line_size, bold=total > 0 and bold_chars >= total * 0.9,
                              style=style))
    return items


def _merge_rows(items: list[Item]) -> list[Item]:
    """Join line fragments that sit on the same visual row (e.g. '(a) x   (b) y')."""
    lines = sorted([i for i in items if i.kind == "line"], key=lambda i: ((i.y0 + i.y1) / 2, i.x0))
    rows: list[list[Item]] = []
    for it in lines:
        cy = (it.y0 + it.y1) / 2
        h = max(it.y1 - it.y0, 1)
        if rows:
            last = rows[-1]
            lcy = sum((r.y0 + r.y1) / 2 for r in last) / len(last)
            if abs(cy - lcy) < h * 0.45:
                last.append(it)
                continue
        rows.append([it])
    merged: list[Item] = []
    for g in rows:
        g.sort(key=lambda i: i.x0)
        confs = [i.conf for i in g if i.conf is not None]
        rich, plain = _join_row(g)
        styles = {i.style for i in g}
        style = ("group_instruction" if styles == {"group_instruction"} else next((m for m in ("math_lost", "math_bar", "math") if m in styles), ""))
        merged.append(Item(min(i.x0 for i in g), min(i.y0 for i in g), max(i.x1 for i in g), max(i.y1 for i in g),
                           rich=rich, plain=plain, size=max(i.size for i in g), bold=all(i.bold for i in g),
                           conf=min(confs) if confs else None, style=style))
    return merged


def _join_row(g: list[Item]) -> tuple[str, str]:
    """Join the fragments of one visual row.

    Fragments that touch belong to the same word ("Ma" + "rks)" of an underlined heading). A smaller fragment
    set above or below the row's main text is a superscript / subscript that the text layer stored as its own
    line (W<sub>16</sub><sup>4</sup> in "Compute W₁₆⁴"); it is marked as such and joined without a gap."""
    if len(g) == 1:
        return g[0].rich.strip(), g[0].plain.strip()
    main = max(g, key=lambda i: (i.size, len(i.plain)))
    rich, plain, prev = "", "", None
    for it in g:
        r, p = it.rich.strip(), it.plain.strip()
        script = None
        if it.conf is None and it is not main and it.size < main.size * 0.82 and len(p) <= 4 and "<su" not in r:
            cy, mcy = (it.y0 + it.y1) / 2, (main.y0 + main.y1) / 2
            if (it.y0 < main.y0 - main.size * 0.1 and it.y1 < main.y1) or cy < mcy - main.size * 0.15:
                script = "sup"
            elif (it.y1 > main.y1 + main.size * 0.1 and it.y0 > main.y0) or cy > mcy + main.size * 0.15:
                script = "sub"
        if script:
            r = f"<{script}>{r}</{script}>"
        if prev is not None:
            gap = it.x0 - prev.x1
            touching = gap < max(0.6, min(it.size, prev.size) * 0.12)
            if not (touching or (script and gap < main.size * 0.5)):
                rich += "   "
                plain += "   "
        rich += r
        plain += p
        prev = it
    return rich, plain


def _take_captions(items: list[Item]) -> list[Item]:
    """Find the caption line printed just below (or above) each image, e.g. "Figure 13a.".

    The caption is stored on the image (so it can be matched with "shown in figure 13a" in the question
    text) and removed from the text stream. Captions drawn *inside* the picture are not read."""
    imgs = [i for i in items if i.kind == "image" and i.block is not None and i.block.asset is not None]
    lines = [i for i in items if i.kind == "line" and len(i.plain.strip()) <= 120 and figures.CAPTION.match(i.plain.strip())]
    used: set[int] = set()
    for im in sorted(imgs, key=lambda i: i.y0):
        best = None
        for ln in lines:
            if id(ln) in used:
                continue
            if ln.x1 < im.x0 - 40 or ln.x0 > im.x1 + 40:  # must overlap the picture's columns (centred or left-aligned)
                continue
            below, above = ln.y0 - im.y1, im.y0 - ln.y1
            d = below if -4 <= below <= 36 else (above + 8 if -4 <= above <= 24 else None)  # prefer a caption below
            if d is not None and (best is None or d < best[0]):
                best = (d, ln)
        if best:
            ln = best[1]
            used.add(id(ln))
            a = im.block.asset
            a.caption = ln.plain.strip()[:200]
            a.figure = figures.caption_key(a.caption)
    return [i for i in items if id(i) not in used]


FIGURE_RESIDUE_GAP = 14.0  # points around an image within which a stray character belongs to the drawing


def _drop_figure_residue(items: list[Item]) -> tuple[list[Item], int]:
    """Text lines of one or two characters on or right beside an image ("s" left over from a drawing's
    label) are part of the figure, not question text. Anything longer is kept."""
    imgs = [i for i in items if i.kind == "image"]
    g = FIGURE_RESIDUE_GAP
    drop = {id(ln) for ln in items
            if ln.kind == "line" and 0 < len(ln.plain.strip()) <= 2
            and any(ln.x0 >= im.x0 - g and ln.x1 <= im.x1 + g and ln.y0 >= im.y0 - g and ln.y1 <= im.y1 + g for im in imgs)}
    return [i for i in items if id(i) not in drop], len(drop)


def _layout(items: list[Item], width: float) -> list[Item]:
    """Order a page's items for reading: detect two-column layouts, then merge rows per column."""
    key = lambda i: (i.y0, i.x0)  # noqa: E731
    mid = width / 2
    lines = [i for i in items if i.kind == "line"]

    def col(i: Item) -> str:
        return "L" if i.x1 <= mid + 8 else "R" if i.x0 >= mid - 8 else "F"

    n_r = sum(1 for i in lines if col(i) == "R")
    n_l = sum(1 for i in lines if col(i) == "L")
    n_f = sum(1 for i in lines if col(i) == "F")
    two_col = bool(lines) and n_r >= 0.25 * len(lines) and n_l >= 0.25 * len(lines) and n_f <= 0.15 * len(lines)
    if not two_col:
        others = [i for i in items if i.kind != "line"]
        return sorted(_merge_rows(lines) + others, key=key)
    col_items = [i for i in items if col(i) != "F"]
    first_col_y = min(i.y0 for i in col_items) if col_items else 0
    groups = {
        "top": [i for i in items if col(i) == "F" and i.y0 < first_col_y],
        "L": [i for i in items if col(i) == "L"],
        "R": [i for i in items if col(i) == "R"],
    }
    groups["rest"] = [i for i in items if col(i) == "F" and i not in groups["top"]]
    out: list[Item] = []
    for g in ("top", "L", "R", "rest"):
        gl = [i for i in groups[g] if i.kind == "line"]
        go = [i for i in groups[g] if i.kind != "line"]
        out.extend(sorted(_merge_rows(gl) + go, key=key))
    return out


def _merge_split_tables(blocks: list[Block]) -> list[Block]:
    """A table that ends one page and continues at the top of the next (same columns) is one table."""
    out: list[Block] = []
    for b in blocks:
        prev = out[-1] if out else None
        if (prev is not None and b.kind == "table" and prev.kind == "table" and prev.page is not None and b.page == prev.page + 1
                and b.rows_plain and prev.rows_plain and len(b.rows_plain[0]) == len(prev.rows_plain[0])):
            prev.rows = prev.rows + b.rows
            prev.rows_plain = prev.rows_plain + b.rows_plain
            prev.plain = " ".join(" ".join(r) for r in prev.rows_plain)
            prev.locator = f"pages {prev.page}–{b.page} table"
            continue
        out.append(b)
    return out


def import_pdf(data: bytes, filename: str, assets: AssetStore, progress=None) -> ImportResult:
    try:
        doc = fitz.open(stream=data, filetype="pdf")
    except Exception as e:
        raise ValueError(f"Not a readable PDF ({e}). The file may be corrupted.")
    if doc.needs_pass:
        raise ValueError("The PDF is password-protected. Remove the password and upload again.")
    if doc.page_count == 0:
        raise ValueError("The PDF has no pages.")
    if doc.page_count > MAX_PAGES:
        n = doc.page_count
        doc.close()
        raise PdfLimitError(f"The PDF has {n} pages; this server accepts up to {MAX_PAGES} pages per document. "
                            "Split the paper into smaller files and upload them together.", "page_limit")
    try:
        return _import_open_pdf(doc, filename, assets, progress)
    finally:
        if not doc.is_closed:
            doc.close()


def _import_open_pdf(doc, filename: str, assets: AssetStore, progress=None) -> ImportResult:

    warnings: list[str] = []
    pages: list[tuple[int, float, float, list[Item]]] = []
    ocr_pages: list[int] = []
    ocr_failed: list[int] = []
    ocr_skipped: list[int] = []
    tables_found = 0
    grids_found = 0  # tables that are the paper's question layout (No. | question | marks), read as text
    grid_edges: Optional[list[float]] = None
    residue = 0  # stray characters beside images dropped as part of the figure
    engine = None

    for pno in range(doc.page_count):
        page = doc[pno]
        W, H = page.rect.width, page.rect.height
        if progress:
            progress(f"Reading page {pno + 1} of {doc.page_count}")
        resources.check_deadline(f"page {pno + 1}")
        text_len = len(page.get_text().strip())
        img_infos = page.get_image_info(xrefs=True)
        page_area = W * H
        img_cover = sum(max(0, (b["bbox"][2] - b["bbox"][0]) * (b["bbox"][3] - b["bbox"][1])) for b in img_infos)
        scanned = text_len < 25 and (img_cover > 0.35 * page_area or not img_infos and text_len == 0)
        items: list[Item] = []

        if scanned:
            engine = engine or ocr.engine_name()
            if engine is None:
                ocr_failed.append(pno + 1)
                pages.append((pno + 1, W, H, items))
                continue
            if len(ocr_pages) >= MAX_OCR_PAGES:
                ocr_skipped.append(pno + 1)
                pages.append((pno + 1, W, H, items))
                continue
            # stop before the host's memory limit is hit, rather than being killed mid-page
            resources.check_memory(f"OCR of page {pno + 1}")
            if progress:
                progress(f"Running OCR on scanned page {pno + 1} of {doc.page_count} ({engine})")
            zoom = OCR_DPI / 72
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csGRAY)
            png = pix.tobytes("png")
            pix = None  # release the raw page image before OCR allocates its own buffers
            try:
                lines = ocr.ocr_png(png)
            except MemoryError:
                raise PdfLimitError(f"Not enough memory to run OCR on page {pno + 1}. Upload fewer scanned pages at a time.", "ocr_memory")
            except Exception as e:
                warnings.append(f"OCR failed on page {pno + 1}: {e}")
                ocr_failed.append(pno + 1)
                lines = []
            finally:
                png = None
                gc.collect()
            hs = [l.y1 - l.y0 for l in lines] or [12]
            med_h = statistics.median(hs)
            for l in lines:
                items.append(Item(l.x0 / zoom, l.y0 / zoom, l.x1 / zoom, l.y1 / zoom, rich=escape(l.text), plain=l.text,
                                  size=(l.y1 - l.y0) / zoom, bold=(l.y1 - l.y0) > med_h * 1.25, conf=l.conf))
            ocr_pages.append(pno + 1)
        else:
            items = _page_lines(page)
            # tables (line-based only; skipped on pages without ruling lines)
            try:
                tabs = page.find_tables(**_FIND_TABLES_KW) if _has_rulings(page) else None
                found = [(t, _table_rows(page, t)) for t in (tabs.tables if tabs else [])]
                data_tables = []
                for t, rows in found:
                    if rows and _is_question_grid(t, rows, grid_edges):
                        items = _apply_question_grid(t, items, pno + 1, grid_edges)
                        grid_edges = _col_edges(t) or grid_edges
                        grids_found += 1
                    else:
                        data_tables.append((t, rows))
                for t, rows in data_tables:
                    if not rows or max(len(r) for r in rows) < 2:
                        continue
                    if grid_edges is not None and _is_text_fragment(rows):
                        continue  # carved out of the question grid's lines: its text stays question text
                    x0, y0, x1, y1 = t.bbox
                    if len(rows) < 2:
                        # one ruled row at a page edge is usually a table split across pages ("Mathematics | 72 | 80 …")
                        cells = [c.strip() for c in rows[0]]
                        filled = [c for c in cells if c]
                        if not (len(cells) >= 3 and len(filled) * 2 >= len(cells) and any(re.fullmatch(r"[\d.\-–]+", c) for c in filled)
                                and (y1 > H * 0.75 or y0 < H * 0.25)):
                            continue
                    rows_plain = [[_join_cell_lines(c or "") for c in r] for r in rows]
                    blk = Block(kind="table", rows=[[escape(c) for c in r] for r in rows_plain], rows_plain=rows_plain,
                                plain=" ".join(" ".join(r) for r in rows_plain), page=pno + 1, locator=f"page {pno + 1} table")
                    items = [i for i in items if not (i.x0 >= x0 - 2 and i.x1 <= x1 + 2 and i.y0 >= y0 - 2 and i.y1 <= y1 + 2)]
                    items.append(Item(x0, y0, x1, y1, kind="table", block=blk))
                    tables_found += 1
            except Exception as e:  # find_tables is heuristic; never fatal
                warnings.append(f"Table detection skipped on page {pno + 1}: {e}")
            # images
            seen = set()
            for info in img_infos:
                xref = info.get("xref")
                if not xref or xref in seen:
                    continue
                seen.add(xref)
                x0, y0, x1, y1 = info["bbox"]
                if (x1 - x0) < 15 or (y1 - y0) < 15:
                    continue
                try:
                    raw = doc.extract_image(xref)
                    a = assets.save_image_bytes(raw["image"], page=pno + 1)
                except Exception:
                    a = None
                if a:
                    a.bbox = [round(v, 1) for v in (x0, y0, x1, y1)]
                    a.page_size = [round(W, 1), round(H, 1)]
                    a.source_document = filename
                    items.append(Item(x0, y0, x1, y1, kind="image", block=Block(kind="image", asset=a, page=pno + 1, locator=f"page {pno + 1}")))
            page_imgs = [i.block.asset for i in items if i.kind == "image"]
            if page_imgs:
                items = _take_captions(items)
                items, n_residue = _drop_figure_residue(items)
                residue += n_residue
                try:  # a small preview of the page lets the teacher check where each image came from
                    pix = page.get_pixmap(matrix=fitz.Matrix(PREVIEW_ZOOM, PREVIEW_ZOOM), colorspace=fitz.csGRAY)
                    url = assets.save_page_png(pno + 1, pix.tobytes("png"))
                    pix = None
                    for a in page_imgs:
                        a.page_url = url
                except Exception as e:  # previews are a convenience; never fail the import for one
                    warnings.append(f"Page preview skipped on page {pno + 1}: {e}")
        pages.append((pno + 1, W, H, items))

    # ---- header / footer removal (repeated text in top/bottom margins)
    margin_text: Counter = Counter()
    for pno, W, H, items in pages:
        for i in items:
            if i.kind == "line" and (i.y1 < H * 0.07 or i.y0 > H * 0.93):
                margin_text[re.sub(r"\d+", "#", i.plain.strip().lower())] += 1
    repeated = {t for t, c in margin_text.items() if c >= max(2, len(pages) * 0.5)}

    # ---- body font size, for heading detection
    sizes = [round(i.size, 1) for _, _, _, items in pages for i in items if i.kind == "line" for _ in range(max(1, len(i.plain) // 10))]
    body = statistics.median(sizes) if sizes else 11

    blocks: list[Block] = []
    removed = 0
    kept_once: set[str] = set()
    for pno, W, H, items in pages:
        for it in _layout(items, W):
            if it.kind != "line":
                blocks.append(it.block)
                continue
            p = it.plain.strip()
            in_margin = it.y1 < H * 0.07 or it.y0 > H * 0.93
            if PAGE_NO.match(p) or DECORATION.match(p):
                removed += 1
                continue
            norm = re.sub(r"\d+", "#", p.lower())
            if in_margin and norm in repeated:
                # a running "Q. Code: 828841" is paper metadata: read it once, drop the repeats
                if not (KEYED_HEADER.match(p) and norm not in kept_once):
                    removed += 1
                    continue
                kept_once.add(norm)
            is_heading = False
            if it.size >= body * 1.18 and len(p) < 120:
                is_heading = True
            elif it.bold and len(p) < 80 and (SECTION_HEADING.match(p) or ANSWER_KEY_HEADING.match(p) or p.isupper()
                                              or any(pat.search(p) for pat, _ in SECTION_TYPE_HINTS)):
                is_heading = True
            # bold numbered lines are questions, not headings
            if re.match(r"^\s*(?:Q\.?\s*)?\d{1,3}\s*[.)]\s", p) or (it.style == "group_instruction" and not SECTION_HEADING.match(p)):
                is_heading = False
            blocks.append(Block(kind="heading" if is_heading else "para", text=sanitize(it.rich), plain=to_plain(it.rich),
                                page=pno, locator=f"page {pno}", ocr_confidence=it.conf, emphasis=it.bold, style=it.style))
    blocks = _merge_split_tables(blocks)

    page_count = doc.page_count
    doc.close()
    if progress:
        progress("Identifying questions, instructions and answer keys")
    res = segment(blocks, filename, "pdf")
    res.pages = page_count
    res.ocr_used = bool(ocr_pages)
    res.ocr_engine = engine or ""
    strat = ["PyMuPDF text layer (spans → rows, column-aware ordering, line-based table detection, image placement)"]
    if ocr_pages:
        strat.append(f"OCR via {engine} on page(s) {', '.join(map(str, ocr_pages))}")
    res.strategy = " + ".join(strat) + " → common segmenter"
    if ocr_pages:
        warnings.append(f"{len(ocr_pages)} scanned page(s) were read with OCR ({engine}); OCR text needs teacher verification.")
    if ocr_failed:
        warnings.append(f"Page(s) {', '.join(map(str, ocr_failed))} appear to be scanned but no OCR engine was available; their content is missing.")
        res.unrecognised.append(f"Unread scanned page(s): {', '.join(map(str, ocr_failed))}")
    if ocr_skipped:
        warnings.append(f"OCR limit reached ({MAX_OCR_PAGES} scanned pages per document): page(s) {', '.join(map(str, ocr_skipped))} "
                        "were not read. Upload the remaining pages as a separate file.")
        res.unrecognised.append(f"Scanned page(s) not read because of the OCR page limit: {', '.join(map(str, ocr_skipped))}")
    res.ocr_pages = len(ocr_pages)
    if removed:
        warnings.append(f"{removed} header/footer/page-number line(s) removed.")
    if residue:
        warnings.append(f"{residue} stray character(s) printed beside an image were treated as part of the figure, not question text.")
    if tables_found:
        warnings.append(f"{tables_found} table(s) detected in the PDF layout.")
    if grids_found:
        warnings.append(f"The questions are set in a bordered grid (number | question | marks) on {grids_found} page(s); "
                        "it was read as question layout, not as data tables.")
    res.warnings = warnings + res.warnings
    return res
