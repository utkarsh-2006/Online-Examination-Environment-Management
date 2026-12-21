"""HTML importer.

The uploaded HTML is parsed with BeautifulSoup/lxml. Scripts are NEVER executed.

Strategies, tried in order:
  1. Embedded JavaScript question banks: <script> bodies are scanned with the
     safe literal parser (js_literal) for arrays of question-like objects,
     e.g. `const Q1 = [{ta:"..", en:"..", o:[..], a:2, m:{l:[..], r:[..]}}]`.
  2. JSON data blocks (<script type="application/json">).
  3. DOM question containers: radio/checkbox groups, or elements whose
     class/id says "question" with a list of options.
  4. Fallback: DOM converted to the block stream and handled by the common
     segmenter (numbered questions, (a)-(d) options, answer keys...).
"""
from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any, Optional

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from ..richtext import convert_math, detect_script, escape, sanitize, to_plain
from ..schema import Answer, ImportResult, MatchSpec, Option, Question, Section, SourceRef
from .assets import AssetStore, decode_text
from .blocks import Block
from .js_literal import IdentRef, find_literal_assignments
from .segmenter import LETTERS, segment

TEXT_KEYS = ["en", "ta", "q", "question", "text", "stem", "qn", "ques", "title", "hi", "te", "ml", "kn"]
LANG_KEYS = ["en", "ta", "hi", "te", "ml", "kn", "mr", "bn", "gu", "pa", "ur"]
OPT_KEYS = ["o", "options", "opts", "choices", "op", "opt"]
ANS_KEYS = ["a", "ans", "answer", "correct", "correctIndex", "correct_answer", "key", "c"]
MATCH_KEYS = ["m", "match", "matching"]
EXPL_KEYS = ["e", "ex", "exp", "explanation", "solution", "sol"]
IMG_KEYS = ["img", "image", "pic", "fig", "figure"]
MARK_KEYS = ["marks", "mark", "mk", "score"]


def _first(d: dict, keys: list[str]) -> tuple[Optional[str], Any]:
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return k, d[k]
    return None, None


def _is_question_obj(d: Any) -> bool:
    if not isinstance(d, dict):
        return False
    keys = set(d.keys())
    has_text = bool(keys & set(TEXT_KEYS))
    has_struct = bool(keys & set(OPT_KEYS)) or bool(keys & set(ANS_KEYS)) or bool(keys & set(MATCH_KEYS))
    return has_text and has_struct


def _is_bank(v: Any) -> bool:
    if not isinstance(v, list) or not v:
        return False
    qs = sum(1 for x in v if _is_question_obj(x))
    return qs >= 1 and qs >= 0.6 * len(v)


def _rich(s: Any) -> str:
    """A string from a JS bank -> sanitized rich text (banks often embed <sub>/<sup>)."""
    if s is None:
        return ""
    if not isinstance(s, str):
        s = str(s)
    s = s.replace("\r\n", "\n").replace("\n", "<br>")
    s, _ = convert_math(s) if "$" in s or "\\(" in s else (s, 0)
    return sanitize(s)


def _lang_variants(v: Any) -> dict[str, str]:
    """Normalise an option / text value to {lang: rich text}."""
    if isinstance(v, dict):
        out = {k: _rich(v[k]) for k in v if k in LANG_KEYS and v[k] not in (None, "")}
        if not out:
            k, val = _first(v, ["text", "t", "label", "value"])
            if k:
                out = {detect_script(to_plain(_rich(val))): _rich(val)}
        return out
    if isinstance(v, (list, tuple)) and v and all(isinstance(x, str) for x in v):
        if len(v) == 2:
            if v[0].strip() == v[1].strip():  # same text in both languages (e.g. a formula)
                return {"en": _rich(v[0])}
            l0, l1 = detect_script(v[0]), detect_script(v[1])
            if l0 != l1:
                return {l0: _rich(v[0]), l1: _rich(v[1])}
        return {"en": " / ".join(_rich(x) for x in v)}
    if isinstance(v, (int, float)):
        return {"en": escape(str(v))}
    if isinstance(v, str):
        r = _rich(v)
        return {detect_script(to_plain(r)): r}
    return {}


def _primary(var: dict[str, str], pref: str = "en") -> tuple[str, dict[str, str]]:
    if not var:
        return "", {}
    if pref in var:
        return var[pref], var
    k = next(iter(var))
    return var[k], var


class BankExtractor:
    def __init__(self, filename: str, assets: AssetStore):
        self.filename = filename
        self.assets = assets
        self.warnings: list[str] = []

    def find_banks(self, scripts: list[tuple[int, str]]) -> list[tuple[str, list, int]]:
        banks: list[tuple[str, list, int]] = []
        seen_names: Counter = Counter()
        for si, src in scripts:
            for name, value, _s, _e in find_literal_assignments(src, min_len=1):
                cands: list[tuple[str, list]] = []
                if _is_bank(value):
                    cands.append((name, value))
                elif isinstance(value, dict):
                    # { Q1: [...], Q2: [...] }
                    for k, v in value.items():
                        if _is_bank(v):
                            cands.append((f"{name}.{k}" if name not in ("window",) else k, v))
                elif isinstance(value, list) and all(isinstance(x, list) for x in value):
                    for i, v in enumerate(value):
                        if _is_bank(v):
                            cands.append((f"{name}[{i}]", v))
                for n, v in cands:
                    seen_names[n] += 1
                    banks.append((n if seen_names[n] == 1 else f"{n}#{seen_names[n]}", v, si))
        return banks

    def bank_labels(self, soup: BeautifulSoup, scripts: list[tuple[int, str]], names: list[str]) -> dict[str, str]:
        """Find human titles for banks without executing anything.

        Looks for (a) object literals that reference a bank by identifier next to a
        title string, and (b) DOM elements whose attributes mention the bank name."""
        labels: dict[str, str] = {}
        name_set = set(names)
        for _si, src in scripts:
            for _n, value, _s, _e in find_literal_assignments(src, min_len=1, allow_refs=True):
                stack = [value]
                while stack:
                    v = stack.pop()
                    if isinstance(v, dict):
                        refs = [x for x in v.values() if isinstance(x, IdentRef) and x in name_set]
                        strs = [x for x in v.values() if isinstance(x, str) and not isinstance(x, IdentRef) and 0 < len(x) < 80]
                        if len(refs) == 1 and strs:
                            labels.setdefault(refs[0], strs[0])
                        for k, x in v.items():
                            if k in name_set and isinstance(x, str) and not isinstance(x, IdentRef) and len(x) < 80:
                                labels.setdefault(k, x)
                        stack.extend(x for x in v.values() if isinstance(x, (list, dict)))
                    elif isinstance(v, list):
                        stack.extend(x for x in v if isinstance(x, (list, dict)))
        for el in soup.find_all(True):
            if not isinstance(el, Tag):
                continue
            text = el.get_text(" ", strip=True)
            if not text or len(text) > 60:
                continue
            for attr, val in el.attrs.items():
                vals = val if isinstance(val, list) else [val]
                for vv in vals:
                    for n in names:
                        if n not in labels and re.search(rf"(?<![\w$]){re.escape(n)}(?![\w$])", str(vv)):
                            labels[n] = text
        return labels

    def answer_base(self, banks: list[tuple[str, list, int]], code: str) -> tuple[int, str, bool]:
        """Decide whether numeric answers are 0- or 1-based. Returns (base, reason, certain)."""
        zero = one = 0
        for _n, bank, _si in banks:
            for q in bank:
                if not isinstance(q, dict):
                    continue
                k, a = _first(q, ANS_KEYS)
                _ok, opts = _first(q, OPT_KEYS)
                if isinstance(a, int) and isinstance(opts, list):
                    if a == 0:
                        zero += 1
                    if a == len(opts):
                        one += 1
        if zero and not one:
            return 0, f"{zero} answers use index 0, so answers are 0-based", True
        if one and not zero:
            return 1, f"{one} answers equal the option count, so answers are 1-based", True
        if re.search(r"\.\s*(?:a|ans|answer|correct)\s*-\s*1\b", code):
            return 1, "page script subtracts 1 from the answer index (static code reading)", True
        if re.search(r"===?\s*\w+\.(?:a|ans|answer|correct)\b|\.(?:a|ans|answer|correct)\s*===?\s*\w+\b", code):
            return 0, "page script compares the option index directly to the answer field (static code reading)", True
        return 0, "no evidence found; assumed 0-based (JavaScript convention)", False

    def build(self, banks, labels: dict[str, str], base: int, base_certain: bool, base_reason: str) -> tuple[list[Section], list[Question], set[str]]:
        sections: list[Section] = []
        questions: list[Question] = []
        langs: set[str] = set()
        for name, bank, si in banks:
            title = labels.get(name) or labels.get(name.split(".")[-1]) or f"Question bank {name}"
            sec = Section(title=title if title.startswith("Question bank") else f"{title} ({name})")
            sections.append(sec)
            for idx, raw in enumerate(bank):
                if not _is_question_obj(raw):
                    self.warnings.append(f"Bank {name} entry {idx + 1} is not a question object; skipped: {str(raw)[:80]}")
                    continue
                q = self.question(raw, name, idx, si, base, base_certain, base_reason)
                q.section_id = sec.id
                langs.update(q.translations.keys())
                questions.append(q)
        return sections, questions, langs

    def question(self, d: dict, bank: str, idx: int, si: int, base: int, base_certain: bool, base_reason: str) -> Question:
        q = Question(number=str(idx + 1))
        issues = []
        # ---- text (multilingual)
        var: dict[str, str] = {}
        for k in LANG_KEYS:
            if isinstance(d.get(k), str) and d[k].strip():
                var[k] = _rich(d[k])
        if not var:
            k, v = _first(d, ["q", "question", "text", "stem", "qn", "ques", "title"])
            var = _lang_variants(v) if k else {}
        q.text, q.translations = _primary(var)
        if len(q.translations) <= 1:
            q.translations = {}
        # ---- options
        _ok, opts = _first(d, OPT_KEYS)
        if isinstance(opts, list):
            for i, o in enumerate(opts):
                ov = _lang_variants(o)
                txt, tr = _primary(ov)
                q.options.append(Option(label=LETTERS[i] if i < len(LETTERS) else str(i + 1), text=txt, translations=tr if len(tr) > 1 else {}))
        # ---- matching lists
        _mk, m = _first(d, MATCH_KEYS)
        if isinstance(m, dict):
            left = m.get("l") or m.get("left") or m.get("a") or []
            right = m.get("r") or m.get("right") or m.get("b") or []
            spec = MatchSpec()
            for side, items in (("left", left), ("right", right)):
                for it in items if isinstance(items, list) else []:
                    ov = _lang_variants(it)
                    txt, tr = _primary(ov)
                    getattr(spec, side).append(txt)
                    for lang, t in tr.items():
                        if lang != "en":
                            getattr(spec, f"{side}_translations").setdefault(lang, []).append(t)
            q.match = spec
        # ---- answer
        ak, a = _first(d, ANS_KEYS)
        ans = Answer()
        if ak is None or a is None:
            ans.status = "missing"
        else:
            ans.raw = json.dumps(a, ensure_ascii=False)[:60]
            idxs: list[int] = []
            if isinstance(a, bool):
                ans.option_ids = ["true" if a else "false"]
            elif isinstance(a, (int, float)) and float(a).is_integer():
                idxs = [int(a) - base]
            elif isinstance(a, list) and all(isinstance(x, int) for x in a):
                idxs = [int(x) - base for x in a]
            elif isinstance(a, str):
                s = a.strip()
                if re.fullmatch(r"[A-Ha-h]", s):
                    idxs = [LETTERS.index(s.upper())]
                elif re.fullmatch(r"\d+", s):
                    idxs = [int(s) - base]
                else:
                    hit = [i for i, o in enumerate(q.options) if to_plain(o.text).strip().lower() == to_plain(_rich(s)).strip().lower()]
                    if hit:
                        idxs = hit
                    elif not q.options:
                        ans.text = [to_plain(_rich(s))]
            if idxs:
                if all(0 <= i < len(q.options) for i in idxs):
                    ans.option_ids = [q.options[i].id for i in idxs]
                else:
                    issues.append(("answer_out_of_range", "error", f"Answer index {a} is outside the {len(q.options)} options."))
            if ans.option_ids or ans.text:
                ans.status = "extracted" if base_certain or not idxs else "uncertain"
                ans.note = f"field '{ak}' of the JS bank" + (f"; index base: {base_reason}" if idxs else "")
            else:
                ans.status = "uncertain"
                ans.note = f"field '{ak}' = {ans.raw} could not be mapped to an option"
        q.answer = ans
        # ---- explanation / image / marks / extra metadata
        _ek, ex = _first(d, EXPL_KEYS)
        if ex and not (_ek == "e" and isinstance(ex, (int, float))):
            q.explanation, _ = _primary(_lang_variants(ex))
        _ik, img = _first(d, IMG_KEYS)
        if isinstance(img, str) and img:
            q.assets.append(self.assets.from_reference(img))
        _mk2, mk = _first(d, MARK_KEYS)
        if isinstance(mk, (int, float)):
            q.marks = float(mk)
        known = set(TEXT_KEYS + LANG_KEYS + OPT_KEYS + ANS_KEYS + MATCH_KEYS + EXPL_KEYS + IMG_KEYS + MARK_KEYS)
        extra = {k: v for k, v in d.items() if k not in known and isinstance(v, (str, int, float, bool))}
        if extra:
            q.metadata["source_fields"] = extra
        # ---- type
        opts_plain = [to_plain(o.text).lower() for o in q.options]
        if q.match and (q.match.left or q.match.right):
            q.type = "match_following"
        elif q.options and set(opts_plain) <= {"true", "false"} and len(q.options) == 2:
            q.type = "true_false"
            if q.answer.option_ids:
                chosen = next(o for o in q.options if o.id == q.answer.option_ids[0])
                q.answer.option_ids = ["true" if to_plain(chosen.text).lower() == "true" else "false"]
            q.options = []
        elif re.search(r"assertion", to_plain(q.text), re.I) and re.search(r"reason", to_plain(q.text), re.I):
            q.type = "assertion_reason"
        elif isinstance(a, list) and len(a) > 1:
            q.type = "mcq_multi"
        elif q.options:
            q.type = "mcq_single" if len(q.options) > 1 else "unclassified"
        elif re.search(r"_{3,}|…{2,}|\.{5,}", to_plain(q.text)):
            q.type = "fill_blank"
        else:
            q.type = "short_answer"
            q.type_confidence = 0.7
        if not to_plain(q.text):
            issues.append(("empty_text", "error", "Question has no text."))
        q.source = SourceRef(document=self.filename, format="html", locator=f"script #{si + 1}, bank {bank}, item {idx + 1}",
                             excerpt=json.dumps(d, ensure_ascii=False)[:200])
        conf = 0.97 if base_certain else 0.85
        conf -= 0.15 * sum(1 for i in issues if i[1] == "error")
        q.confidence = round(max(0.1, conf), 2)
        q.metadata["extraction_issues"] = [{"code": c, "severity": s, "message": m} for c, s, m in issues]
        return q


# ------------------------------------------------------ DOM strategies --
def _strip_unsafe(soup: BeautifulSoup) -> None:
    for t in soup(["script", "style", "noscript", "template", "iframe", "object", "embed", "svg", "canvas", "form > button"]):
        t.decompose()
    for c in soup.find_all(string=lambda s: isinstance(s, Comment)):
        c.extract()


def _el_rich(el: Tag) -> str:
    return sanitize(el.decode_contents())


def _dom_radio_groups(soup: BeautifulSoup, filename: str, assets: AssetStore) -> list[Question]:
    groups: dict[str, list[Tag]] = {}
    for inp in soup.find_all("input"):
        if inp.get("type", "").lower() in ("radio", "checkbox") and inp.get("name"):
            groups.setdefault(inp["name"], []).append(inp)
    questions = []
    for gi, (name, inputs) in enumerate(groups.items(), start=1):
        if len(inputs) < 2:
            continue
        # lowest common ancestor
        anc = inputs[0].parent
        while anc is not None and not all(anc in i.parents for i in inputs[1:]):
            anc = anc.parent
        if anc is None:
            continue
        q = Question(number=str(gi))
        multi = inputs[0].get("type", "").lower() == "checkbox"
        correct: list[int] = []
        option_texts = []
        for i, inp in enumerate(inputs):
            lab = None
            if inp.get("id"):
                lab = soup.find("label", attrs={"for": inp["id"]})
            if lab is None and inp.parent and inp.parent.name == "label":
                lab = inp.parent
            if lab is not None:
                txt = _el_rich(lab)
            else:
                sib = inp.next_sibling
                txt = escape(str(sib).strip()) if isinstance(sib, NavigableString) else (_el_rich(sib) if isinstance(sib, Tag) else "")
            option_texts.append(to_plain(txt))
            q.options.append(Option(label=LETTERS[i] if i < 8 else str(i + 1), text=txt))
            flags = " ".join([str(inp.get("data-correct", "")), str(inp.get("data-answer", "")), " ".join(inp.get("class", []))]).lower()
            if inp.has_attr("checked") or "true" in flags or "correct" in flags:
                correct.append(i)
        # question text = ancestor text minus option texts
        clone = BeautifulSoup(str(anc), "lxml")
        for inp in clone.find_all(["input", "label"]):
            inp.decompose()
        stem_plain = clone.get_text(" ", strip=True)
        for t in option_texts:
            stem_plain = stem_plain.replace(t, " ")
        stem_plain = re.sub(r"\s+", " ", stem_plain).strip()
        num = re.match(r"^(?:Q\.?\s*)?(\d{1,3})\s*[.):]\s*", stem_plain)
        if num:
            q.number = num.group(1)
            stem_plain = stem_plain[num.end():]
        q.text = escape(stem_plain)
        q.type = "mcq_multi" if multi else "mcq_single"
        if correct:
            q.answer = Answer(status="extracted", option_ids=[q.options[i].id for i in correct], raw=",".join(LETTERS[i] for i in correct),
                              note="checked / data-correct attribute in the HTML form")
        for img in anc.find_all("img"):
            q.assets.append(assets.from_reference(img.get("src", ""), img.get("alt", "")))
        q.source = SourceRef(document=filename, format="html", locator=f"form group '{name}'", excerpt=stem_plain[:200])
        q.confidence = 0.85
        questions.append(q)
    return questions


QCLASS = re.compile(r"\b(question|ques|qn|mcq|quiz[-_]?item|q-item)\b", re.I)


def _dom_question_containers(soup: BeautifulSoup, filename: str, assets: AssetStore) -> list[Question]:
    out = []
    containers = [el for el in soup.find_all(True) if QCLASS.search(" ".join(el.get("class", [])) + " " + str(el.get("id", "")))
                  and el.find(["ul", "ol"])]
    # keep innermost containers only
    containers = [c for c in containers if not any(c is not o and o in c.descendants for o in containers)]
    for n, c in enumerate(containers, start=1):
        lst = c.find(["ul", "ol"])
        items = lst.find_all("li", recursive=False)
        if len(items) < 2:
            continue
        q = Question(number=str(n))
        stem_parts = []
        for ch in c.children:
            if ch is lst:
                break
            if isinstance(ch, Tag):
                stem_parts.append(_el_rich(ch))
            elif isinstance(ch, NavigableString) and str(ch).strip():
                stem_parts.append(escape(str(ch).strip()))
        q.text = sanitize(" ".join(stem_parts))
        correct = []
        for i, li in enumerate(items):
            q.options.append(Option(label=LETTERS[i] if i < 8 else str(i + 1), text=_el_rich(li)))
            flags = " ".join([" ".join(li.get("class", [])), str(li.get("data-correct", "")), str(li.get("data-answer", ""))]).lower()
            if "correct" in flags.split() or flags.strip().endswith("true") or "data-correct" in li.attrs and li["data-correct"] in ("1", "true"):
                correct.append(i)
        data_ans = c.get("data-answer") or c.get("data-correct")
        if data_ans and not correct:
            s = str(data_ans).strip()
            if re.fullmatch(r"[A-Ha-h]", s) and LETTERS.index(s.upper()) < len(items):
                correct = [LETTERS.index(s.upper())]
        q.type = "mcq_multi" if len(correct) > 1 else "mcq_single"
        if correct:
            q.answer = Answer(status="extracted", option_ids=[q.options[i].id for i in correct], raw=",".join(LETTERS[i] for i in correct),
                              note="class/data attribute marking the correct option")
        for img in c.find_all("img"):
            q.assets.append(assets.from_reference(img.get("src", ""), img.get("alt", "")))
        q.source = SourceRef(document=filename, format="html", locator=f"<{c.name} class='{' '.join(c.get('class', []))}'> #{n}",
                             excerpt=c.get_text(" ", strip=True)[:200])
        q.confidence = 0.8
        out.append(q)
    return out


BLOCK_TAGS = {"p", "div", "section", "article", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "pre", "blockquote", "dt", "dd", "td", "th", "header", "footer", "main", "body"}


def _dom_blocks(soup: BeautifulSoup, assets: AssetStore) -> list[Block]:
    blocks: list[Block] = []
    body = soup.body or soup
    counter = [0]

    def emit_inline(parts: list, el_name: str, el: Tag, ordered_label: str = "") -> None:
        rich = sanitize("".join(parts))
        if not to_plain(rich):
            return
        counter[0] += 1
        loc = f"element {counter[0]} <{el_name}>"
        if el_name in ("h1", "h2", "h3", "h4", "h5", "h6"):
            blocks.append(Block(kind="heading", text=rich, level=int(el_name[1]), locator=loc))
        elif el_name == "li":
            parent = el.parent
            ordered = parent is not None and parent.name == "ol"
            depth = len([p for p in el.parents if p.name in ("ol", "ul")]) - 1
            blocks.append(Block(kind="list_item", text=rich, ordered=ordered, list_label=ordered_label, level=max(0, depth), locator=loc))
        else:
            for seg in re.split(r"<br\s*/?>", rich):
                if to_plain(seg):
                    blocks.append(Block(kind="para", text=seg.strip(), locator=loc))

    def walk(el: Tag) -> None:
        if el.name == "table":
            rows, rows_plain = [], []
            for tr in el.find_all("tr"):
                cells = tr.find_all(["td", "th"])
                row = [_el_rich(c) for c in cells]
                rows.append(row)
                rows_plain.append([to_plain(c) for c in row])
            if rows:
                counter[0] += 1
                blocks.append(Block(kind="table", rows=rows, rows_plain=rows_plain, plain=" ".join(" ".join(r) for r in rows_plain), locator=f"table {counter[0]}"))
            return
        if el.name == "pre":
            blocks.append(Block(kind="code", text=escape(el.get_text()), plain=el.get_text().strip()))
            return
        label = ""
        if el.name == "li" and el.parent is not None and el.parent.name == "ol":
            sibs = [s for s in el.parent.find_all("li", recursive=False)]
            start = int(el.parent.get("start", 1) or 1) if str(el.parent.get("start", "1")).isdigit() else 1
            typ = el.parent.get("type", "1")
            n = start + sibs.index(el)
            label = chr(ord("a") + n - 1) if typ == "a" else chr(ord("A") + n - 1) if typ == "A" else str(n)
        inline: list[str] = []
        for ch in el.children:
            if isinstance(ch, NavigableString):
                inline.append(escape(str(ch)))
            elif isinstance(ch, Tag):
                if ch.name == "img":
                    if inline:
                        emit_inline(inline, el.name, el, label)
                        inline, label = [], ""
                    a = assets.from_reference(ch.get("src", ""), ch.get("alt", ""))
                    blocks.append(Block(kind="image", asset=a))
                elif ch.name in BLOCK_TAGS or ch.name in ("ul", "ol") or ch.find(list(BLOCK_TAGS - {"body"})) is not None:
                    if inline:
                        emit_inline(inline, el.name, el, label)
                        inline, label = [], ""
                    walk(ch)
                elif ch.name == "br":
                    inline.append("<br>")
                else:
                    inline.append(str(ch))
        if inline:
            emit_inline(inline, el.name, el, label)

    walk(body)
    return blocks


def import_html(data: bytes, filename: str, assets: AssetStore, progress=None) -> ImportResult:
    text = decode_text(data)
    soup = BeautifulSoup(text, "lxml")
    title = soup.title.get_text(strip=True) if soup.title else ""
    scripts = [(i, s.string or s.get_text()) for i, s in enumerate(soup.find_all("script"))
               if not s.get("src") and s.get("type") not in ("application/json", "application/ld+json", "importmap")]
    json_scripts = [(i, s.get_text()) for i, s in enumerate(soup.find_all("script")) if s.get("type") in ("application/json", "application/ld+json")]
    external_scripts = [s.get("src") for s in soup.find_all("script") if s.get("src")]

    res = ImportResult(title=title)
    if external_scripts:
        res.warnings.append(f"{len(external_scripts)} external script(s) referenced; they were not fetched or executed: {', '.join(map(str, external_scripts[:5]))}")

    # ---- strategy 1/2: embedded data banks
    if progress:
        progress(f"Scanning {len(scripts)} inline script(s) for question-bank literals (no execution)")
    ex = BankExtractor(filename, assets)
    banks = ex.find_banks(scripts)
    for i, js in json_scripts:
        try:
            v = json.loads(js)
        except Exception:
            continue
        if _is_bank(v):
            banks.append((f"json#{i}", v, i))
        elif isinstance(v, dict):
            for k, vv in v.items():
                if _is_bank(vv):
                    banks.append((k, vv, i))
    if banks:
        names = [b[0] for b in banks]
        if progress:
            progress(f"Found {len(banks)} question bank(s): {', '.join(names[:12])}{'…' if len(names) > 12 else ''}")
        labels = ex.bank_labels(soup, scripts, names)
        base, reason, certain = ex.answer_base(banks, "\n".join(s for _, s in scripts))
        sections, questions, langs = ex.build(banks, labels, base, certain, reason)
        res.sections, res.questions = sections, questions
        res.languages = sorted(langs, key=lambda l: (l != "en", l)) or ["en"]
        res.strategy = f"Embedded JavaScript question banks parsed as data literals ({len(banks)} bank(s)); scripts never executed"
        res.warnings.append(f"Answer index base: {reason}.")
        if not certain:
            res.warnings.append("Answer indices could not be confirmed as 0- or 1-based; answers are marked uncertain for teacher review.")
        res.warnings.extend(ex.warnings)
        res.warnings.append(f"Bank sizes: " + ", ".join(f"{n}={len(b)}" for n, b, _ in banks))
        _subject_from_title(res)
        return res

    # ---- strategy 3: DOM question containers
    _strip_unsafe(soup)
    qs = _dom_radio_groups(soup, filename, assets)
    strat = "HTML form radio/checkbox groups"
    if len(qs) < 2:
        qs = _dom_question_containers(soup, filename, assets)
        strat = "HTML elements marked as questions (class/id) with option lists"
    if len(qs) >= 2:
        res.questions = qs
        res.strategy = strat
        stray = [img for img in soup.find_all("img") if not any(img.get("src", "") == a.url for q in qs for a in q.assets)]
        if stray:
            res.unrecognised.extend(f"image outside any question: {str(img.get('src', ''))[:100]}" for img in stray)
            res.warnings.append(f"{len(stray)} image(s) found outside question containers; not attached (remote images are never fetched).")
        _subject_from_title(res)
        return res

    # ---- strategy 4: generic document flow
    if progress:
        progress("No structured question markup found; analysing document text flow")
    blocks = _dom_blocks(soup, assets)
    seg = segment(blocks, filename, "html")
    seg.title = seg.title or title
    seg.strategy = "HTML document flow (DOM → blocks) → common segmenter"
    seg.warnings = res.warnings + seg.warnings
    _subject_from_title(seg)
    return seg


SUBJECTS = ["Chemistry", "Physics", "Biology", "Mathematics", "Maths", "Botany", "Zoology", "Computer Science", "English", "History",
            "Geography", "Economics", "Accountancy", "Commerce", "Science", "Social Science", "Tamil"]


def _subject_from_title(res: ImportResult) -> None:
    if res.subject:
        return
    for s in SUBJECTS:
        if re.search(rf"\b{s}\b", res.title or "", re.I):
            res.subject = s
            return
