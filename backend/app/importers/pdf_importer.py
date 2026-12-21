"""PDF importer (PyMuPDF), with OCR fallback for scanned pages.

Digital pages: spans -> visual lines (rows) with font size/bold, sub/superscript
detection, two-column ordering, header/footer removal, table detection
(PyMuPDF find_tables) and image extraction positioned in reading order so that
images attach to the question they appear in.

Scanned pages (no text layer, mostly image): rendered at 200 dpi and OCR'd; each
line keeps its OCR confidence so low-confidence questions are flagged for
review. Every block keeps its page number.
"""
from __future__ import annotations

import re
import statistics
from collections import Counter
from dataclasses import dataclass, field
from typing import Optional

import pymupdf as fitz  # PyMuPDF

from ..richtext import escape, sanitize, to_plain
from ..schema import ImportResult
from . import ocr
from .assets import AssetStore
from .blocks import Block
from .segmenter import ANSWER_KEY_HEADING, SECTION_HEADING, SECTION_TYPE_HINTS, segment

PAGE_NO = re.compile(r"^\s*(?:page\s*)?\d{1,4}(?:\s*(?:of|/)\s*\d{1,4})?\s*$|^\s*[-–]\s*\d{1,4}\s*[-–]\s*$", re.I)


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

    warnings: list[str] = []
    pages: list[tuple[int, float, float, list[Item]]] = []
    ocr_pages: list[int] = []
    ocr_failed: list[int] = []
    tables_found = 0
    engine = None

    for pno in range(doc.page_count):
        page = doc[pno]
        W, H = page.rect.width, page.rect.height
        if progress:
            progress(f"Reading page {pno + 1} of {doc.page_count}")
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
            if progress:
                progress(f"OCR on scanned page {pno + 1} ({engine})")
            zoom = 200 / 72
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csGRAY)
            try:
                lines = ocr.ocr_png(pix.tobytes("png"))
            except Exception as e:
                warnings.append(f"OCR failed on page {pno + 1}: {e}")
                ocr_failed.append(pno + 1)
                lines = []
            hs = [l.y1 - l.y0 for l in lines] or [12]
            med_h = statistics.median(hs)
            for l in lines:
                items.append(Item(l.x0 / zoom, l.y0 / zoom, l.x1 / zoom, l.y1 / zoom, rich=escape(l.text), plain=l.text,
                                  size=(l.y1 - l.y0) / zoom, bold=(l.y1 - l.y0) > med_h * 1.25, conf=l.conf))
            ocr_pages.append(pno + 1)
        else:
            items = _page_lines(page)
            # tables
            try:
                tabs = page.find_tables()
                for t in tabs.tables:
                    rows = t.extract()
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
                    items.append(Item(x0, y0, x1, y1, kind="image", block=Block(kind="image", asset=a, page=pno + 1, locator=f"page {pno + 1}")))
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
    for pno, W, H, items in pages:
        for it in _layout(items, W):
            if it.kind != "line":
                blocks.append(it.block)
                continue
            p = it.plain.strip()
            in_margin = it.y1 < H * 0.07 or it.y0 > H * 0.93
            if PAGE_NO.match(p) or (in_margin and re.sub(r"\d+", "#", p.lower()) in repeated):
                removed += 1
                continue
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

    res = segment(blocks, filename, "pdf")
    res.pages = doc.page_count
    res.ocr_used = bool(ocr_pages)
    res.ocr_engine = engine or ""
    strat = ["PyMuPDF text layer (spans → rows, column-aware ordering, find_tables, image placement)"]
    if ocr_pages:
        strat.append(f"OCR via {engine} on page(s) {', '.join(map(str, ocr_pages))}")
    res.strategy = " + ".join(strat) + " → common segmenter"
    if ocr_pages:
        warnings.append(f"{len(ocr_pages)} scanned page(s) were read with OCR ({engine}); OCR text needs teacher verification.")
    if ocr_failed:
        warnings.append(f"Page(s) {', '.join(map(str, ocr_failed))} appear to be scanned but no OCR engine was available; their content is missing.")
        res.unrecognised.append(f"Unread scanned page(s): {', '.join(map(str, ocr_failed))}")
    if removed:
        warnings.append(f"{removed} header/footer/page-number line(s) removed.")
    if tables_found:
        warnings.append(f"{tables_found} table(s) detected in the PDF layout.")
    if assets.count:
        warnings.append(f"{assets.count} image(s) extracted and attached by position.")
    res.warnings = warnings + res.warnings
    return res
