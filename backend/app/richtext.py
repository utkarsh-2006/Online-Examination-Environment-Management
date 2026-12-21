"""Rich-text helpers: sanitization, plain-text conversion, math conversion.

Uploaded documents are untrusted. Everything that may be rendered in a browser
passes through `sanitize()`, which keeps only a small whitelist of formatting
tags (sub/sup for chemistry, tables, MathML for equations) and no attributes
that can carry script.
"""
from __future__ import annotations

import html
import re

import bleach

ALLOWED_TAGS = {
    "b", "strong", "i", "em", "u", "sub", "sup", "br", "span", "p", "small",
    "code", "pre", "ul", "ol", "li",
    "table", "thead", "tbody", "tr", "th", "td",
    # MathML (rendered natively by modern browsers)
    "math", "mrow", "mi", "mn", "mo", "msup", "msub", "msubsup", "mfrac", "msqrt",
    "mroot", "mtext", "mspace", "mover", "munder", "munderover", "mtable", "mtr", "mtd",
    "semantics", "annotation", "mstyle",
}
ALLOWED_ATTRS = {
    "span": ["class"],
    "td": ["colspan", "rowspan"],
    "th": ["colspan", "rowspan"],
    "math": ["display", "xmlns"],
    "mo": ["stretchy", "fence", "separator"],
    "mstyle": ["displaystyle"],
    "annotation": ["encoding"],
    "code": ["class"],
}

_ws_re = re.compile(r"[ \t\r\f\v]+")


def sanitize(text: str) -> str:
    if not text:
        return ""
    cleaned = bleach.clean(text, tags=ALLOWED_TAGS, attributes=ALLOWED_ATTRS, strip=True, strip_comments=True)
    return cleaned.strip()


def escape(text: str) -> str:
    return html.escape(text or "", quote=False)


_tag_re = re.compile(r"<[^>]+>")


def to_plain(rich: str) -> str:
    """Rich text -> plain text (used for classification and matching)."""
    if not rich:
        return ""
    t = re.sub(r"<br\s*/?>", "\n", rich, flags=re.I)
    t = _tag_re.sub("", t)
    t = html.unescape(t)
    return _ws_re.sub(" ", t).strip()


def norm_space(text: str) -> str:
    return _ws_re.sub(" ", text or "").strip()


# ---------------------------------------------------------------- math ----
try:  # optional: TeX -> MathML
    from latex2mathml.converter import convert as _tex_to_mathml  # type: ignore
except Exception:  # pragma: no cover
    _tex_to_mathml = None

_display_math = re.compile(r"\$\$(.+?)\$\$", re.S)
_inline_math = re.compile(r"(?<![\\$\w])\$(?!\s)([^$\n]{1,300}?)(?<!\s)\$(?!\w)")
_paren_math = re.compile(r"\\\((.+?)\\\)", re.S)


def _convert(tex: str, display: bool) -> str:
    if _tex_to_mathml is None:
        return f'<span class="tex">{escape(tex)}</span>'
    try:
        out = _tex_to_mathml(tex)
        if display:
            out = out.replace("<math", '<math display="block"', 1)
        return out
    except Exception:
        return f'<span class="tex">{escape(tex)}</span>'


def convert_math(text: str) -> tuple[str, int]:
    """Convert $...$, $$...$$ and \\(...\\) TeX spans (in already-escaped text) to MathML."""
    count = 0

    def rep(display: bool):
        def _r(m: re.Match) -> str:
            nonlocal count
            count += 1
            return _convert(html.unescape(m.group(1)), display)
        return _r

    text = _display_math.sub(rep(True), text)
    text = _paren_math.sub(rep(False), text)
    text = _inline_math.sub(rep(False), text)
    return text, count


# ------------------------------------------------------------- scripts ----
def detect_script(text: str) -> str:
    """Very small script detector: returns 'ta' for Tamil, 'hi' for Devanagari, else 'en'."""
    tamil = sum(1 for c in text if "\u0b80" <= c <= "\u0bff")
    deva = sum(1 for c in text if "\u0900" <= c <= "\u097f")
    latin = sum(1 for c in text if c.isascii() and c.isalpha())
    if tamil and tamil >= latin * 0.3:
        return "ta"
    if deva and deva >= latin * 0.3:
        return "hi"
    return "en"
