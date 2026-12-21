"""Markdown importer: markdown-it token stream -> Blocks -> common segmenter."""
from __future__ import annotations

import re

from markdown_it import MarkdownIt

from ..richtext import convert_math, escape, sanitize, to_plain
from ..schema import Asset, ImportResult
from .assets import AssetStore, decode_text
from .blocks import Block
from .segmenter import segment

TASK = re.compile(r"^\s*\[([ xX])\]\s+")


def _inline_to_rich(tok, assets: AssetStore, images: list[Asset]) -> str:
    """Render an inline token's children to the rich-text subset."""
    out: list[str] = []
    for c in tok.children or []:
        t = c.type
        if t == "text":
            out.append(escape(c.content))
        elif t == "code_inline":
            out.append(f"<code>{escape(c.content)}</code>")
        elif t in ("softbreak", "hardbreak"):
            out.append("<br>" if t == "hardbreak" else " ")
        elif t in ("strong_open", "strong_close"):
            out.append("<b>" if t.endswith("open") else "</b>")
        elif t in ("em_open", "em_close"):
            out.append("<i>" if t.endswith("open") else "</i>")
        elif t == "html_inline":
            # allow only formatting tags such as <sub>/<sup>; sanitize() strips the rest
            out.append(c.content)
        elif t == "image":
            src = c.attrs.get("src", "")
            alt = c.content or ""
            images.append(assets.from_reference(str(src), alt))
        elif t in ("link_open", "link_close"):
            pass
        else:
            out.append(escape(c.content or ""))
    rich, _ = convert_math("".join(out))
    return sanitize(rich)


def to_blocks(text: str, assets: AssetStore) -> list[Block]:
    md = MarkdownIt("commonmark", {"html": True}).enable("table")
    tokens = md.parse(text)
    blocks: list[Block] = []
    list_stack: list[dict] = []  # {"ordered": bool, "n": next number}
    i = 0
    pending_item: dict | None = None
    while i < len(tokens):
        tok = tokens[i]
        line = (tok.map[0] + 1) if tok.map else None
        loc = f"line {line}" if line else ""
        t = tok.type
        if t in ("bullet_list_open", "ordered_list_open"):
            start = int(tok.attrs.get("start", 1) or 1) if t == "ordered_list_open" else 1
            list_stack.append({"ordered": t == "ordered_list_open", "n": start})
        elif t in ("bullet_list_close", "ordered_list_close"):
            list_stack.pop()
        elif t == "list_item_open":
            ls = list_stack[-1]
            label = str(ls["n"]) if ls["ordered"] else ""
            if ls["ordered"]:
                # markdown renumbers lists; keep the number actually written in the source
                if tok.info and tok.info.isdigit():
                    label = tok.info
                    ls["n"] = int(tok.info)
                ls["n"] += 1
            pending_item = {"label": label, "ordered": ls["ordered"], "level": len(list_stack) - 1, "loc": loc, "first": True}
        elif t == "list_item_close":
            pending_item = None
        elif t == "heading_open":
            inline = tokens[i + 1]
            images: list[Asset] = []
            rich = _inline_to_rich(inline, assets, images)
            blocks.append(Block(kind="heading", text=rich, level=int(tok.tag[1]), locator=loc))
            blocks.extend(Block(kind="image", asset=a, locator=loc) for a in images)
            i += 2
        elif t == "paragraph_open":
            inline = tokens[i + 1]
            images = []
            raw = inline.content
            checked = None
            if pending_item is not None and pending_item["first"]:
                m = TASK.match(raw)
                if m:
                    checked = m.group(1).lower() == "x"
                    # strip the "[x] " from the first text child
                    for c in inline.children or []:
                        if c.type == "text":
                            c.content = TASK.sub("", c.content, count=1)
                            break
            if pending_item is not None and pending_item["first"]:
                pending_item["first"] = False
                # the first line is the list item; following lines (soft breaks) are separate lines,
                # e.g. options or "Answer:" written under a numbered question
                lines = [p for p in re.split(r"\s*<br>\s*", _inline_lines(inline, assets, images)) if to_plain(p).strip()]
                if lines:
                    blocks.append(Block(kind="list_item", text=lines[0], ordered=pending_item["ordered"], list_label=pending_item["label"],
                                        level=pending_item["level"], checked=checked, locator=pending_item["loc"]))
                    for p in lines[1:]:
                        blocks.append(Block(kind="para", text=p, locator=pending_item["loc"]))
            else:
                # paragraphs may contain several lines (soft breaks); split them so that
                # "a) ..." lines written without blank lines are seen individually
                parts = re.split(r"\s*<br>\s*|\n", _inline_lines(inline, assets, images))
                for p in parts:
                    if to_plain(p).strip():
                        blocks.append(Block(kind="para", text=p, locator=loc))
            blocks.extend(Block(kind="image", asset=a, locator=loc) for a in images)
            i += 2
        elif t in ("fence", "code_block"):
            blocks.append(Block(kind="code", text=escape(tok.content.rstrip()), plain=tok.content.strip(), locator=loc))
        elif t == "table_open":
            rows, rows_plain = [], []
            j = i + 1
            row: list[str] = []
            while tokens[j].type != "table_close":
                tj = tokens[j]
                if tj.type == "tr_open":
                    row = []
                elif tj.type == "tr_close":
                    rows.append(row)
                    rows_plain.append([to_plain(c) for c in row])
                elif tj.type == "inline":
                    row.append(_inline_to_rich(tj, assets, []))
                j += 1
            blocks.append(Block(kind="table", rows=rows, rows_plain=rows_plain, plain=" ".join(" ".join(r) for r in rows_plain), locator=loc))
            i = j
        elif t == "hr":
            blocks.append(Block(kind="rule", locator=loc))
        elif t == "html_block":
            plain = to_plain(tok.content)
            if plain:
                blocks.append(Block(kind="para", text=sanitize(tok.content), locator=loc))
        i += 1
    return blocks


def _inline_lines(inline, assets: AssetStore, images: list) -> str:
    """Like _inline_to_rich but keeps soft line breaks as separators."""
    for c in inline.children or []:
        if c.type == "softbreak":
            c.type = "hardbreak"
    return _inline_to_rich(inline, assets, images)


def import_markdown(data: bytes, filename: str, assets: AssetStore) -> ImportResult:
    text = _decode(data)
    blocks = to_blocks(text, assets)
    res = segment(blocks, filename, "markdown")
    res.strategy = "markdown-it token stream → common question segmenter"
    if "$" in text and "<math" not in "".join(q.text for q in res.questions) and re.search(r"\$[^$]+\$", text):
        res.warnings.append("TeX-like $...$ found but not converted to MathML; shown as raw TeX.")
    return res


def _decode(data: bytes) -> str:
    return decode_text(data)
