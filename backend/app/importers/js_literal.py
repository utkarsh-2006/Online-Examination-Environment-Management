"""Safe JavaScript *literal* parser.

Extracts array/object/string/number literals from untrusted JavaScript source
WITHOUT executing anything. It understands only data syntax:

  arrays, objects (identifier / string / number keys), strings ('', "", and
  template literals without ${}), numbers, true/false/null/undefined,
  comments, trailing commas, and "a" + "b" string concatenation.

Anything else (function calls, identifiers used as values, expressions) raises
`NotALiteral`, and the caller simply skips that candidate.
"""
from __future__ import annotations

import re
from typing import Any


class NotALiteral(Exception):
    pass


class IdentRef(str):
    """A bare identifier used as a value (only produced when allow_refs=True).

    It is just the *name*; nothing is evaluated or resolved."""


_ident_start = re.compile(r"[A-Za-z_$\u00c0-\uffff]")
_ident_char = re.compile(r"[\w$\u00c0-\uffff]")
_number_re = re.compile(r"[+-]?(?:0[xX][0-9a-fA-F]+|0[bB][01]+|0[oO][0-7]+|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)")

_SIMPLE_ESC = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}


class _Parser:
    def __init__(self, src: str, pos: int, max_depth: int = 64, allow_refs: bool = False):
        self.s = src
        self.i = pos
        self.n = len(src)
        self.max_depth = max_depth
        self.allow_refs = allow_refs

    # ------------------------------------------------------------ lexing --
    def ws(self) -> None:
        s, n = self.s, self.n
        while self.i < n:
            c = s[self.i]
            if c in " \t\r\n\ufeff\u00a0\u2028\u2029":
                self.i += 1
            elif s.startswith("//", self.i):
                j = s.find("\n", self.i)
                self.i = n if j < 0 else j + 1
            elif s.startswith("/*", self.i):
                j = s.find("*/", self.i + 2)
                if j < 0:
                    raise NotALiteral("unterminated comment")
                self.i = j + 2
            else:
                break

    def peek(self) -> str:
        return self.s[self.i] if self.i < self.n else ""

    # ------------------------------------------------------------ values --
    def value(self, depth: int = 0) -> Any:
        if depth > self.max_depth:
            raise NotALiteral("too deep")
        self.ws()
        c = self.peek()
        if c == "[":
            v: Any = self.array(depth)
        elif c == "{":
            v = self.obj(depth)
        elif c in "\"'`":
            v = self.string()
            v = self.concat(v)
        elif c and (c.isdigit() or c in "+-."):
            m = _number_re.match(self.s, self.i)
            if not m:
                raise NotALiteral(f"bad number at {self.i}")
            self.i = m.end()
            txt = m.group(0)
            try:
                if re.match(r"[+-]?0[xXbBoO]", txt):
                    v = int(txt, 0)
                elif re.fullmatch(r"[+-]?\d+", txt):
                    v = int(txt)
                else:
                    v = float(txt)
            except ValueError as e:
                raise NotALiteral(str(e))
        else:
            word = self.ident()
            if word == "true":
                v = True
            elif word == "false":
                v = False
            elif word in ("null", "undefined"):
                v = None
            elif self.allow_refs and self.peek() not in "(.[`":
                v = IdentRef(word)
            else:
                raise NotALiteral(f"identifier {word!r} used as a value")
        return v

    def concat(self, v: str) -> str:
        """Support "a" + "b" + 'c' (common in hand-written question banks)."""
        while True:
            save = self.i
            self.ws()
            if self.peek() == "+":
                self.i += 1
                self.ws()
                if self.peek() in "\"'`":
                    v += self.string()
                    continue
            self.i = save
            return v

    def ident(self) -> str:
        if self.i >= self.n or not _ident_start.match(self.s[self.i]):
            raise NotALiteral(f"unexpected {self.peek()!r} at {self.i}")
        j = self.i + 1
        while j < self.n and _ident_char.match(self.s[j]):
            j += 1
        w = self.s[self.i:j]
        self.i = j
        return w

    def string(self) -> str:
        q = self.s[self.i]
        self.i += 1
        out: list[str] = []
        s, n = self.s, self.n
        while True:
            if self.i >= n:
                raise NotALiteral("unterminated string")
            c = s[self.i]
            if c == q:
                self.i += 1
                return "".join(out)
            if c == "\\":
                self.i += 1
                if self.i >= n:
                    raise NotALiteral("bad escape")
                e = s[self.i]
                if e in _SIMPLE_ESC and not (e == "0" and self.i + 1 < n and s[self.i + 1].isdigit()):
                    out.append(_SIMPLE_ESC[e])
                    self.i += 1
                elif e == "x":
                    out.append(chr(int(s[self.i + 1:self.i + 3], 16)))
                    self.i += 3
                elif e == "u":
                    if s[self.i + 1:self.i + 2] == "{":
                        j = s.index("}", self.i)
                        out.append(chr(int(s[self.i + 2:j], 16)))
                        self.i = j + 1
                    else:
                        cp = int(s[self.i + 1:self.i + 5], 16)
                        self.i += 5
                        # combine surrogate pairs
                        if 0xD800 <= cp <= 0xDBFF and s.startswith("\\u", self.i):
                            lo = int(s[self.i + 2:self.i + 6], 16)
                            if 0xDC00 <= lo <= 0xDFFF:
                                cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00)
                                self.i += 6
                        out.append(chr(cp))
                elif e == "\r":
                    self.i += 2 if s[self.i + 1:self.i + 2] == "\n" else 1
                elif e in "\n\u2028\u2029":
                    self.i += 1
                else:
                    out.append(e)
                    self.i += 1
                continue
            if q == "`" and c == "$" and s[self.i + 1:self.i + 2] == "{":
                raise NotALiteral("template literal with interpolation")
            if q != "`" and c == "\n":
                raise NotALiteral("newline in string")
            out.append(c)
            self.i += 1

    def array(self, depth: int) -> list:
        self.i += 1
        out: list = []
        while True:
            self.ws()
            c = self.peek()
            if c == "]":
                self.i += 1
                return out
            if c == ",":  # hole
                self.i += 1
                out.append(None)
                continue
            out.append(self.value(depth + 1))
            self.ws()
            c = self.peek()
            if c == ",":
                self.i += 1
            elif c == "]":
                self.i += 1
                return out
            else:
                raise NotALiteral(f"expected , or ] at {self.i}, got {c!r}")

    def obj(self, depth: int) -> dict:
        self.i += 1
        out: dict = {}
        while True:
            self.ws()
            c = self.peek()
            if c == "}":
                self.i += 1
                return out
            if c in "\"'":
                key = self.string()
            elif c.isdigit():
                m = _number_re.match(self.s, self.i)
                key = m.group(0) if m else ""
                self.i = m.end() if m else self.i
            elif c == "[":
                raise NotALiteral("computed key")
            else:
                key = self.ident()
            self.ws()
            if self.peek() != ":":
                raise NotALiteral(f"expected : after key {key!r}")
            self.i += 1
            out[key] = self.value(depth + 1)
            self.ws()
            c = self.peek()
            if c == ",":
                self.i += 1
            elif c == "}":
                self.i += 1
                return out
            else:
                raise NotALiteral(f"expected , or }} at {self.i}, got {c!r}")


def parse_literal_at(src: str, pos: int, allow_refs: bool = False) -> tuple[Any, int]:
    """Parse one literal starting at `pos`. Returns (value, end_position)."""
    p = _Parser(src, pos, allow_refs=allow_refs)
    v = p.value()
    return v, p.i


# `NAME = [` / `NAME: [` / `"NAME": [` / `NAME = {` assignments
_assign_re = re.compile(r"""(?:\b(?:const|let|var)\s+)?(?:window\.)?["']?([A-Za-z_$][\w$]*)["']?\s*(=|:)\s*(?=[\[{])""")


def find_literal_assignments(src: str, min_len: int = 2, allow_refs: bool = False) -> list[tuple[str, Any, int, int]]:
    """Find `name = <literal>` / `name: <literal>` in a script.

    Returns a list of (name, value, start, end). Candidates whose value is not a
    pure literal are skipped. Matches nested inside an already-parsed literal
    are skipped too.
    """
    results: list[tuple[str, Any, int, int]] = []
    consumed_until = -1
    for m in _assign_re.finditer(src):
        start = m.end()
        if start < consumed_until:
            continue
        # `a == [..]` or `a => {` are not assignments
        if m.group(2) == "=" and src[m.end(2) - 2:m.end(2)] in ("==", "!=", "<=", ">="):
            continue
        try:
            value, end = parse_literal_at(src, start, allow_refs=allow_refs)
        except (NotALiteral, ValueError, IndexError):
            continue
        if isinstance(value, (list, dict)) and len(value) >= min_len:
            results.append((m.group(1), value, start, end))
            consumed_until = end
    return results
