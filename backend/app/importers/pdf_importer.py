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

DECORATION = re.compile(r"^[\s*~=#]{5,}$")  # "**********" end-of-paper rules
# a running header that carries a value: "Q. Code:828841", "Paper code: 4521" (kept once, as paper metadata)
KEYED_HEADER = re.compile(r"^\s*[A-Za-z][A-Za-z. ]{1,24}?code\s*[:：]\s*[A-Za-z0-9/\-]{2,20}\s*$", re.I)
PREVIEW_ZOOM = 1.4  # source-page previews for checking image associations (~100 dpi)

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


def _span_rich(span: dict, line_size: float, baseline: float) -> str:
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


def _page_lines(page) -> list[Item]:
    d = page.get_text("dict", flags=fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES)
    items: list[Item] = []
    for blk in d.get("blocks", []):
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines", []):
            spans = [s for s in ln.get("spans", []) if s.get("text")]
            if not spans:
                continue
            sizes = [s["size"] for s in spans if s["text"].strip()]
            line_size = max(sizes) if sizes else spans[0]["size"]
            # dominant baseline = origin y of the largest span
            big = max(spans, key=lambda s: s["size"])
            baseline = big.get("origin", (0, ln["bbox"][3]))[1]
            rich = "".join(_span_rich(s, line_size, baseline) for s in spans)
            plain = "".join(s["text"] for s in spans)
            if not plain.strip():
                continue
            bold_chars = sum(len(s["text"].strip()) for s in spans if s.get("flags", 0) & 16 or "bold" in s.get("font", "").lower())
            total = sum(len(s["text"].strip()) for s in spans)
            x0, y0, x1, y1 = ln["bbox"]
            items.append(Item(x0, y0, x1, y1, rich=rich, plain=plain, size=line_size, bold=total > 0 and bold_chars >= total * 0.9))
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
        merged.append(Item(min(i.x0 for i in g), min(i.y0 for i in g), max(i.x1 for i in g), max(i.y1 for i in g),
                           rich="   ".join(i.rich.strip() for i in g), plain="   ".join(i.plain.strip() for i in g),
                           size=max(i.size for i in g), bold=all(i.bold for i in g), conf=min(confs) if confs else None))
    return merged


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
                for t in (tabs.tables if tabs else []):
                    rows = _table_rows(page, t)
                    if len(rows) < 2 or max(len(r) for r in rows) < 2:
                        continue
                    x0, y0, x1, y1 = t.bbox
                    rows_plain = [[(c or "").replace("\n", " ").strip() for c in r] for r in rows]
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
            if re.match(r"^\s*(?:Q\.?\s*)?\d{1,3}\s*[.)]\s", p):
                is_heading = False
            blocks.append(Block(kind="heading" if is_heading else "para", text=sanitize(it.rich), plain=to_plain(it.rich),
                                page=pno, locator=f"page {pno}", ocr_confidence=it.conf, emphasis=it.bold))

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
    res.warnings = warnings + res.warnings
    return res
