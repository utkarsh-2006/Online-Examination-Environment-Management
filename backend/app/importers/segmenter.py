"""Common question-structure engine.

Turns an ordered stream of `Block`s (from PDF, DOCX, Markdown or conventional
HTML) into sections, passages, questions, options and answer keys.

Design rules:
  * Deterministic pattern-based extraction; no AI, no network.
  * Never invent an answer: answers come only from explicit source evidence
    (an answer line, an answer-key section, a checked task box, a marker such
    as a tick) and are labelled with where they came from.
  * Never silently drop content: anything that cannot be placed is reported
    in `unrecognised`, and uncertain structure is flagged per question.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from ..richtext import escape, norm_space, sanitize, to_plain
from ..schema import Answer, Asset, ImportResult, MatchSpec, Option, Passage, Question, Section, SourceRef
from .blocks import Block

# ----------------------------------------------------------------- patterns --
Q_START = re.compile(
    r"^\s*(?:(?:Q(?:uestion)?|Qn|Ques)\s*\.?\s*(?:No\.?\s*)?(\d{1,3})\s*[.):\]\-–]?\s+"  # Q1 / Q.1 / Question 1
    r"|(\d{1,3})\s*[.)\]]\s+"  # 1. / 1) / 1]
    r"|\((\d{1,3})\)\s+)"  # (1)
    r"(\S.*)$",
    re.S,
)
OPT_START = re.compile(r"^\s*(?:\(([A-Ha-h])\)|\[([A-Ha-h])\]|([A-Ha-h])[.)])\s*(\S.*)$", re.S)
INLINE_OPT = re.compile(r"(?:(?<=\s)|^)(?:\(([a-hA-H])\)|([a-hA-H])\))\s+")
ANSWER_LINE = re.compile(r"^\s*(?:correct\s+)?(?:ans(?:wer)?s?|key)\s*(?:\(s\))?\s*[:.\-–=)]\s*(.+)$", re.I | re.S)
EXPLANATION_LINE = re.compile(r"^\s*(?:explanation|solution|hint|rationale)\s*[:.\-–]\s*(.*)$", re.I | re.S)
ASSERTION_LINE = re.compile(r"^\s*assertion\s*(?:\(\s*A\s*\))?\s*[:.\-–]\s*(.*)$", re.I | re.S)
REASON_LINE = re.compile(r"^\s*reason\s*(?:\(\s*R\s*\))?\s*[:.\-–]\s*(.*)$", re.I | re.S)
ANSWER_KEY_HEADING = re.compile(
    r"^\s*(?:answer\s*key|answers?|key\s+to\s+answers|answer\s+sheet|solutions?|marking\s+scheme)\s*(?:\(.*\))?\s*[:.]?\s*$", re.I
)
SECTION_HEADING = re.compile(r"^\s*(?:section|part)\s*[-–:]?\s*([A-Z]|[IVX]{1,4}|\d{1,2})\b\s*[-–:.]?\s*(.*)$", re.I)
PASSAGE_HEADING = re.compile(
    r"^\s*(?:read\s+the\s+(?:following\s+)?(?:passage|paragraph|text|extract|case)|case[\s-]*(?:study|based)|"
    r"passage\b|comprehension|source[\s-]*based|unseen\s+passage)",
    re.I,
)
MARKS_TAIL = re.compile(r"\s*[\[(]\s*(\d+(?:\.\d+)?)\s*(?:marks?|mks?|m)\s*[\])]\s*$", re.I)
SECTION_MARKS = [
    re.compile(r"(\d+)\s*[x×X\*]\s*(\d+(?:\.\d+)?)\s*=\s*\d+"),
    re.compile(r"(\d+(?:\.\d+)?)\s*marks?\s*each", re.I),
    re.compile(r"each\s+(?:question\s+)?carr(?:y|ies)\s+(\d+(?:\.\d+)?)\s*marks?", re.I),
]
META_PATTERNS = {
    "subject": re.compile(r"^\s*subject\s*[:\-–]\s*(.+)$", re.I),
    "duration": re.compile(r"(?:time(?:\s+allowed)?|duration)\s*[:\-–]?\s*(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?)\b", re.I),
    "total_marks": re.compile(r"(?:max(?:imum)?\.?\s*marks?|total\s+marks?|full\s+marks?)\s*[:\-–]?\s*(\d+)", re.I),
}
INSTRUCTIONS_HEADING = re.compile(r"^\s*(?:general\s+)?instructions?\s*[:.]?\s*$", re.I)
TICK = re.compile(r"\s*(?:✓|✔|☑|\(correct\)|\[correct\]|\*correct\*)\s*", re.I)
BLANK = re.compile(r"_{3,}|…{2,}|\.{5,}|\(\s*\)\s*$|\[\s*\]")
LONG_HINTS = re.compile(r"\b(explain|describe|discuss|derive|elaborate|in\s+detail|write\s+(?:a\s+)?(?:short\s+)?note|essay|compare\s+and\s+contrast|illustrate|prove)\b", re.I)
MULTI_HINTS = re.compile(r"\b(select\s+all|choose\s+all|more\s+than\s+one|one\s+or\s+more\s+(?:correct|options)|all\s+that\s+apply|multiple\s+correct)\b", re.I)
TF_HINTS = re.compile(r"\b(true\s+or\s+false|true\s*/\s*false|\(\s*T\s*/\s*F\s*\)|state\s+whether)\b", re.I)
MATCH_HINTS = re.compile(r"\bmatch\b", re.I)

SECTION_TYPE_HINTS = [
    (re.compile(r"multiple[\s-]*choice|\bmcqs?\b|choose\s+the\s+(?:correct|best)|objective", re.I), "mcq_single"),
    (re.compile(r"fill\s+in\s+the\s+blanks?", re.I), "fill_blank"),
    (re.compile(r"true\s+or\s+false|true\s*/\s*false|state\s+whether", re.I), "true_false"),
    (re.compile(r"match\s+the\s+following|matching", re.I), "match_following"),
    (re.compile(r"assertion", re.I), "assertion_reason"),
    (re.compile(r"very\s+short|short[\s-]*answer|one\s+word|one\s+mark", re.I), "short_answer"),
    (re.compile(r"long[\s-]*answer|essay|descriptive", re.I), "long_answer"),
    (re.compile(r"case[\s-]*(?:study|based)|passage|comprehension|source[\s-]*based", re.I), "case_based"),
]

LETTERS = "ABCDEFGH"


def _label_index(label: str) -> int:
    return LETTERS.index(label.upper()) if label and label.upper() in LETTERS else -1


@dataclass
class _QBuild:
    q: Question
    text_parts: list[str] = field(default_factory=list)
    opt_open: bool = False  # last thing appended was an option (for wrapped lines)
    answer_tokens: list[str] = field(default_factory=list)
    answer_source: str = ""
    marked_options: list[int] = field(default_factory=list)  # options flagged by tick / [x]
    emphasised_options: list[int] = field(default_factory=list)  # options only highlighted / bold
    issues: list[tuple[str, str, str]] = field(default_factory=list)  # (code, severity, message)
    ocr_conf: list[float] = field(default_factory=list)
    in_reason: bool = False


class Segmenter:
    def __init__(self, document: str, fmt: str):
        self.document = document
        self.fmt = fmt
        self.res = ImportResult()
        self.cur: Optional[_QBuild] = None
        self.built: list[_QBuild] = []
        self.section: Optional[Section] = None
        self.section_hint: Optional[str] = None
        self.passage: Optional[Passage] = None
        self.passage_open = False  # still collecting passage text
        self.mode = "preamble"  # preamble | instructions | questions | answer_key
        self.key: dict[tuple[Optional[str], str], tuple[str, str]] = {}  # (section, number) -> (raw, locator)
        self.key_section: Optional[str] = None
        self.last_number: Optional[int] = None
        self.pending_assets: list[Asset] = []
        self.preamble_lines: list[str] = []

    # ============================================================ driver ==
    def run(self, blocks: list[Block]) -> ImportResult:
        for b in blocks:
            try:
                self._consume(b)
            except Exception as e:  # never let one odd block kill the import
                self.res.unrecognised.append(f"[{b.locator or b.page}] could not interpret block ({e}): {b.plain[:120]}")
        self._close_question()
        self._finalise()
        return self.res

    def _consume(self, b: Block) -> None:
        plain = b.plain.strip()
        if b.kind == "rule":
            return
        if b.kind == "image":
            self._attach_asset(b)
            return
        if not plain and b.kind != "table":
            return

        # ---- answer-key section -------------------------------------
        if (b.kind == "heading" or len(plain) < 40) and ANSWER_KEY_HEADING.match(plain):
            self._close_question()
            self.mode = "answer_key"
            self.key_section = None
            return
        if self.mode == "answer_key":
            if self._consume_key(b):
                return
            # a heading that is not key-like ends the key section
            if b.kind == "heading" and not SECTION_HEADING.match(plain):
                self.mode = "questions"
            elif b.kind != "heading":
                self.res.unrecognised.append(f"[{self._loc(b)}] unparsed line in answer key: {plain[:160]}")
                return

        # ---- structured question tables -----------------------------
        if b.kind == "table" and self._table_is_question_bank(b):
            self._close_question()
            self._consume_question_table(b)
            return

        # ---- "Instructions" heading before the questions ---------------
        if self.cur is None and not self.built and INSTRUCTIONS_HEADING.match(plain):
            self.mode = "instructions"
            return

        # ---- section headings ----------------------------------------
        sec = SECTION_HEADING.match(plain)
        hint_type = self._type_hint(plain)
        is_heading_like = (
            b.kind == "heading"
            or (sec is not None and len(plain) < 120)
            or (hint_type is not None and b.kind == "para" and len(plain) < 70 and "?" not in plain
                and not OPT_START.match(plain) and not ANSWER_LINE.match(plain)
                and not ASSERTION_LINE.match(plain) and not REASON_LINE.match(plain)
                and not (self.cur is not None and plain.rstrip().endswith(".")))
        )
        if self.mode == "instructions" and b.kind != "heading":
            is_heading_like = False  # e.g. "Section A carries 1 mark" inside the instructions
        if is_heading_like and not self._question_start(b):
            if sec or hint_type or self.mode in ("questions",) or b.kind == "heading" and self.res.title:
                self._open_section(b, plain, hint_type)
                return

        # ---- passage / case-study heading ---------------------------
        if PASSAGE_HEADING.match(plain) and not self._question_start(b):
            self._close_question()
            self.passage = Passage(title=plain[:120], text="")
            self.res.passages.append(self.passage)
            self.passage_open = True
            # text after the heading phrase on the same line belongs to the passage
            if b.kind != "heading" and len(plain) > 60:
                self.passage.text = b.text
            self.mode = "questions"
            return

        # ---- question start ------------------------------------------
        qs = self._question_start(b)
        if qs:
            number, rest = qs
            self._start_question(number, rest, b)
            return

        # ---- preamble -------------------------------------------------
        if self.mode in ("preamble", "instructions") and self.cur is None:
            self._consume_preamble(b, plain)
            return

        # ---- passage body ---------------------------------------------
        if self.passage_open and self.cur is None and self.passage is not None:
            if b.kind == "table":
                self.passage.text += _table_html(b)
            else:
                self.passage.text += ("<br>" if self.passage.text else "") + b.text
            return

        if self.cur is None:
            # free text between sections, e.g. section instructions
            if self.section is not None and b.kind in ("para", "list_item"):
                self.section.instructions = (self.section.instructions + " " + plain).strip()
                hint_marks = self._section_marks(plain)
                if hint_marks:
                    self.section.marks_per_question = hint_marks
                return
            self.res.unrecognised.append(f"[{self._loc(b)}] text outside any question: {plain[:160]}")
            return

        self._consume_in_question(b, plain)

    # ======================================================= preamble ==
    def _consume_preamble(self, b: Block, plain: str) -> None:
        if not self.res.title and (b.kind == "heading" or (len(plain) < 90 and not self.preamble_lines)):
            self.res.title = plain[:150]
            return
        for key, pat in META_PATTERNS.items():
            m = pat.search(plain)
            if not m:
                continue
            if key == "subject" and not self.res.subject:
                self.res.subject = m.group(1).strip()[:80]
            elif key == "duration" and not self.res.duration_minutes:
                val = float(m.group(1))
                self.res.duration_minutes = int(val * 60 if m.group(2).lower().startswith("h") else val)
            elif key == "total_marks" and not self.res.total_marks:
                self.res.total_marks = float(m.group(1))
        if INSTRUCTIONS_HEADING.match(plain):
            self.mode = "instructions"
            return
        line = b.plain if b.kind != "list_item" else f"• {b.plain}"
        self.preamble_lines.append(line)

    # ======================================================= sections ==
    def _type_hint(self, plain: str) -> Optional[str]:
        if len(plain) > 160:
            return None
        for pat, t in SECTION_TYPE_HINTS:
            if pat.search(plain):
                return t
        return None

    def _section_marks(self, plain: str) -> Optional[float]:
        for i, pat in enumerate(SECTION_MARKS):
            m = pat.search(plain)
            if m:
                return float(m.group(2) if i == 0 else m.group(1))
        return None

    def _open_section(self, b: Block, plain: str, hint_type: Optional[str]) -> None:
        self._close_question()
        self.mode = "questions"
        self.passage = None
        self.passage_open = False
        self.section = Section(title=plain[:160], marks_per_question=self._section_marks(plain))
        self.section_hint = hint_type
        self.res.sections.append(self.section)
        self.last_number = None
        if hint_type == "case_based":
            self.passage = Passage(title=plain[:120])
            self.res.passages.append(self.passage)
            self.passage_open = True

    # ====================================================== questions ==
    def _question_start(self, b: Block) -> Optional[tuple[str, str]]:
        if b.kind == "list_item" and b.ordered and b.list_label.isdigit() and b.level == 0:
            # numbered list items are questions unless we are clearly inside an option list
            if self.cur is not None and self._looks_like_option_list_item(b):
                return None
            return b.list_label, b.text
        if b.kind not in ("para", "heading", "list_item"):
            return None
        m = Q_START.match(b.plain)
        if not m:
            return None
        number = m.group(1) or m.group(2) or m.group(3)
        rest_plain = m.group(4)
        # "1. 5 g ..." / years like "2019." are not question numbers
        if int(number) > 300:
            return None
        # A numbered line inside an answer/option context with a big jump is not a new question
        if self.last_number is not None and self.cur is not None:
            n = int(number)
            if n != self.last_number + 1 and n != 1 and abs(n - self.last_number) > 3 and not b.kind == "heading":
                return None
        # preserve rich formatting: strip the number prefix from the rich text
        rich = _strip_prefix_rich(b.text, len(b.plain) - len(rest_plain))
        return number, rich

    def _looks_like_option_list_item(self, b: Block) -> bool:
        # only for Word lists numbered 1,2,3 used for options (rare): treat as options when the
        # current question has options already numbered from the same list.
        return False

    def _start_question(self, number: str, rich: str, b: Block) -> None:
        self._close_question()
        self.mode = "questions"
        n = int(number)
        q = Question(number=number)
        q.source = SourceRef(document=self.document, format=self.fmt, page=b.page, locator=self._loc(b), excerpt=b.plain[:200])
        if self.section:
            q.section_id = self.section.id
            if self.section.marks_per_question:
                q.marks = self.section.marks_per_question
        if self.passage is not None:
            q.passage_id = self.passage.id
            self.passage_open = False
        qb = _QBuild(q=q)
        if self.last_number is not None and n != self.last_number + 1:
            if n == 1:
                qb.issues.append(("numbering_restart", "info", "Question numbering restarted at 1 without a new section heading."))
            elif n <= self.last_number:
                qb.issues.append(("numbering_duplicate", "warning", f"Question number {n} follows {self.last_number}; possible duplicate or mis-split."))
            else:
                qb.issues.append(("numbering_gap", "warning", f"Numbering jumps from {self.last_number} to {n}; questions may be missing."))
        self.last_number = n
        if ANSWER_LINE.match(to_plain(rich)) or EXPLANATION_LINE.match(to_plain(rich)):
            qb.issues.append(("not_a_question", "warning", "This numbered item reads like an answer or note, not a question."))
        self.cur = qb
        self._track_ocr(b)
        if self.pending_assets:
            q.assets.extend(self.pending_assets)
            self.pending_assets = []
        self._add_question_text(rich, b)

    OCR_LINE_THRESHOLD = 0.9

    def _track_ocr(self, b: Block) -> None:
        if self.cur is None or b.ocr_confidence is None:
            return
        self.cur.ocr_conf.append(b.ocr_confidence)
        if b.ocr_confidence < self.OCR_LINE_THRESHOLD:
            self.cur.q.metadata.setdefault("ocr_uncertain_lines", []).append(
                {"text": b.plain[:200], "confidence": round(b.ocr_confidence, 3), "page": b.page})

    def _add_question_text(self, rich: str, b: Block) -> None:
        """Handle the first line of a question, which may carry inline options / marks / answers."""
        plain = to_plain(rich)
        m = ASSERTION_LINE.match(plain)
        if m:
            self.cur.q.assertion = escape(m.group(1)).strip()
            return
        # inline options "... (a) x (b) y (c) z (d) w"
        stem, opts = _split_inline_options(rich)
        if opts:
            self.cur.text_parts.append(stem)
            for label, txt in opts:
                self._add_option(label, txt, b)
            return
        self.cur.text_parts.append(rich)

    def _consume_in_question(self, b: Block, plain: str) -> None:
        qb = self.cur
        assert qb is not None
        self._track_ocr(b)

        if b.kind == "table":
            self._question_table(b)
            return
        if b.kind == "code":
            qb.text_parts.append(f"<pre><code>{b.text}</code></pre>")
            return

        m = ANSWER_LINE.match(plain)
        if m:
            qb.answer_tokens.append(m.group(1).strip())
            qb.answer_source = f"inline answer line ({self._loc(b)})"
            qb.opt_open = False
            return
        m = EXPLANATION_LINE.match(plain)
        if m:
            qb.q.explanation = (qb.q.explanation + " " + escape(m.group(1))).strip()
            qb.opt_open = False
            return
        m = ASSERTION_LINE.match(plain)
        if m:
            qb.q.assertion = escape(m.group(1)).strip()
            qb.in_reason = False
            return
        m = REASON_LINE.match(plain)
        if m and (qb.q.assertion or "assertion" in " ".join(qb.text_parts).lower()):
            qb.q.reason = escape(m.group(1)).strip()
            qb.in_reason = True
            return

        # task list items: "- [x] option" / "- [ ] option"
        if b.kind == "list_item" and b.checked is not None:
            label = LETTERS[len(qb.q.options)] if len(qb.q.options) < len(LETTERS) else str(len(qb.q.options) + 1)
            self._add_option(label, b.text, b, marked=bool(b.checked))
            return

        # nested numbered list under a question (1. 2. 3. 4.) -> options A-D
        if b.kind == "list_item" and b.ordered and b.list_label.isdigit() and b.level > 0:
            n = int(b.list_label)
            self._add_option(LETTERS[n - 1] if 1 <= n <= len(LETTERS) else b.list_label, b.text, b, emphasised=b.emphasis)
            qb.q.metadata["option_labels_source"] = "numeric list"
            return

        # explicit option labels
        om = OPT_START.match(plain)
        if b.kind == "list_item" and b.ordered and b.list_label and b.list_label.isalpha() and len(b.list_label) == 1:
            self._add_option(b.list_label, b.text, b, emphasised=b.emphasis)
            return
        if om:
            label = om.group(1) or om.group(2) or om.group(3)
            # avoid treating "A. Haber process 1. Fe" (match rows) as options for match questions
            if qb.q.match is None and self._match_row(plain):
                return
            body = _strip_prefix_rich(b.text, len(plain) - len(om.group(4)))
            stem, more = _split_inline_options(body, first_label=label)
            if more:
                self._add_option(label, stem, b, emphasised=b.emphasis)
                for lab, txt in more:
                    self._add_option(lab, txt, b)
            else:
                self._add_option(label, body, b, emphasised=b.emphasis)
            return

        # inline options on a following line: "(a) x   (b) y"
        stem, opts = _split_inline_options(b.text)
        if opts and not to_plain(stem).strip():
            for label, txt in opts:
                self._add_option(label, txt, b)
            return

        # match-the-following rows written as text
        if MATCH_HINTS.search(" ".join(qb.text_parts)) and self._match_row(plain):
            return

        # unlabelled bullet items after a question -> options
        if b.kind == "list_item" and not b.ordered:
            label = LETTERS[len(qb.q.options)] if len(qb.q.options) < len(LETTERS) else str(len(qb.q.options) + 1)
            self._add_option(label, b.text, b, emphasised=b.emphasis, inferred_label=True)
            return

        # continuation text
        if qb.in_reason:
            qb.q.reason += " " + b.text
        elif qb.opt_open and qb.q.options and self.fmt == "pdf":
            # wrapped option line in a PDF
            qb.q.options[-1].text += " " + b.text
        elif qb.q.options and self.fmt != "pdf":
            # text after options: keep it, but flag it for review rather than guessing
            qb.text_parts.append(b.text)
            qb.issues.append(("text_after_options", "warning", "Text found after the options; check it belongs to this question."))
        else:
            qb.text_parts.append(b.text)

    def _add_option(self, label: str, rich: str, b: Block, marked: bool = False, emphasised: bool = False, inferred_label: bool = False) -> None:
        qb = self.cur
        assert qb is not None
        txt = rich.strip()
        if TICK.search(to_plain(txt)):
            marked = True
            txt = TICK.sub(" ", txt).strip()
        opt = Option(label=label.upper() if len(label) == 1 else label, text=txt)
        qb.q.options.append(opt)
        idx = len(qb.q.options) - 1
        if marked:
            qb.marked_options.append(idx)
        elif emphasised:
            qb.emphasised_options.append(idx)
        if inferred_label:
            qb.q.metadata["option_labels_inferred"] = True
        qb.opt_open = True

    # ---------------------------------------------------- match rows --
    _MATCH_ROW = re.compile(r"^\s*\(?([A-Da-d]|i{1,3}|iv)\)?[.)]?\s+(.+?)\s{2,}\(?(\d|[ivx]{1,4}|[p-s]|[P-S])\)?[.)]?\s+(.+)$")
    _MATCH_ROW_PIPE = re.compile(r"^\s*(.+?)\s*[|\t]\s*(.+)$")

    def _match_row(self, plain: str) -> bool:
        qb = self.cur
        if qb is None or not MATCH_HINTS.search(to_plain(" ".join(qb.text_parts))):
            return False
        m = self._MATCH_ROW.match(plain)
        if not m:
            return False
        if qb.q.match is None:
            qb.q.match = MatchSpec()
        qb.q.match.left.append(escape(m.group(2).strip()))
        qb.q.match.right.append(escape(m.group(4).strip()))
        qb.opt_open = False
        return True

    # ---------------------------------------------- tables in questions --
    def _question_table(self, b: Block) -> None:
        qb = self.cur
        assert qb is not None
        cells = [c for row in b.rows_plain for c in row if c.strip()]
        rich_cells = [c for row in b.rows for c in row if to_plain(c).strip()]
        # 1. option grid: every non-empty cell starts with an option label
        if cells and all(OPT_START.match(c) for c in cells) and len(cells) >= 2:
            for c, rc in zip(cells, rich_cells):
                om = OPT_START.match(c)
                label = om.group(1) or om.group(2) or om.group(3)
                body = _strip_prefix_rich(rc, len(c) - len(om.group(4)))
                self._add_option(label, body, b)
            return
        # 2. match-the-following table
        ncols = max((len(r) for r in b.rows_plain), default=0)
        if MATCH_HINTS.search(to_plain(" ".join(qb.text_parts))) and ncols >= 2:
            rows = b.rows_plain
            rich_rows = b.rows
            start = 1 if rows and _is_match_header(rows[0]) else 0
            spec = qb.q.match or MatchSpec()
            for r, rr in zip(rows[start:], rich_rows[start:]):
                vals = [(p, rc) for p, rc in zip(r, rr) if p.strip()]
                if len(vals) < 2:
                    continue
                # drop leading label cells such as "A" / "1"
                left = [v for v in vals if not re.fullmatch(r"\(?[A-Za-z0-9ivx]{1,3}\)?[.)]?", v[0].strip())]
                if len(left) >= 2:
                    spec.left.append(_strip_label(left[0][1]))
                    spec.right.append(_strip_label(left[-1][1]))
                elif len(vals) >= 2:
                    spec.left.append(_strip_label(vals[0][1]))
                    spec.right.append(_strip_label(vals[-1][1]))
            qb.q.match = spec
            return
        # 3. otherwise the table is part of the question content
        qb.text_parts.append(_table_html(b))

    # ------------------------------------------ question bank as a table --
    _QCOL = re.compile(r"^(q(uestion)?\.?\s*(text)?|question\s*statement|stem)$", re.I)
    _NCOL = re.compile(r"^(s\.?\s*no\.?|q\.?\s*no\.?|no\.?|#|sl\.?\s*no\.?|number)$", re.I)
    _ACOL = re.compile(r"^(ans(wer)?|correct(\s+(answer|option))?|key)$", re.I)
    _OCOL = re.compile(r"^(option\s*)?\(?([a-h])\)?$|^option\s*([1-8])$", re.I)
    _MCOL = re.compile(r"^marks?$", re.I)
    _TCOL = re.compile(r"^type$", re.I)
    _ECOL = re.compile(r"^(explanation|solution)$", re.I)

    def _table_is_question_bank(self, b: Block) -> bool:
        if not b.rows_plain or len(b.rows_plain) < 2:
            return False
        header = [c.strip() for c in b.rows_plain[0]]
        return any(self._QCOL.match(h) for h in header) and len(header) >= 2

    def _consume_question_table(self, b: Block) -> None:
        header = [c.strip() for c in b.rows_plain[0]]
        cols: dict[str, int] = {}
        opt_cols: list[tuple[str, int]] = []
        for i, h in enumerate(header):
            if self._QCOL.match(h):
                cols["q"] = i
            elif self._NCOL.match(h):
                cols["n"] = i
            elif self._ACOL.match(h):
                cols["a"] = i
            elif self._MCOL.match(h):
                cols["m"] = i
            elif self._TCOL.match(h):
                cols["t"] = i
            elif self._ECOL.match(h):
                cols["e"] = i
            else:
                om = self._OCOL.match(h)
                if om:
                    lab = om.group(2) or LETTERS[int(om.group(3)) - 1]
                    opt_cols.append((lab.upper(), i))
        self.mode = "questions"
        for r_i, (row, rrow) in enumerate(zip(b.rows_plain[1:], b.rows[1:]), start=1):
            def cell(k: str) -> str:
                i = cols.get(k)
                return row[i].strip() if i is not None and i < len(row) else ""

            qtext_i = cols["q"]
            if qtext_i >= len(row) or not row[qtext_i].strip():
                continue
            number = re.sub(r"\D", "", cell("n")) or str((self.last_number or 0) + 1)
            fake = Block(kind="para", text=rrow[qtext_i], plain=row[qtext_i], page=b.page, locator=f"{b.locator} row {r_i}")
            self._start_question(number, rrow[qtext_i], fake)
            qb = self.cur
            for lab, i in opt_cols:
                if i < len(row) and row[i].strip():
                    self._add_option(lab, rrow[i], fake)
            if cell("a"):
                qb.answer_tokens.append(cell("a"))
                qb.answer_source = f"answer column of question table ({b.locator})"
            if cell("m"):
                try:
                    qb.q.marks = float(re.sub(r"[^\d.]", "", cell("m")))
                except ValueError:
                    pass
            if cell("e"):
                qb.q.explanation = escape(cell("e"))
            if cell("t"):
                qb.q.metadata["declared_type"] = cell("t")
            self._close_question()
        self.res.warnings.append(f"Question table detected at {b.locator}: rows mapped by column headers {header}.")

    # ======================================================= answer key ==
    _KEY_ENTRY = re.compile(r"(?:Q\.?\s*)?(\d{1,3})\s*[.):\-–=]\s*\(?\s*([A-Ha-h]|true|false|T|F)\s*\)?(?=[\s,;.]|$)", re.I)
    _KEY_LINE = re.compile(r"^\s*(?:Q\.?\s*)?(\d{1,3})\s*[.):\-–=]\s*(.+)$", re.S)

    def _consume_key(self, b: Block) -> bool:
        plain = b.plain.strip()
        sec = SECTION_HEADING.match(plain)
        if sec and len(plain) < 80:
            self.key_section = _norm_section(plain)
            return True
        if b.kind == "table":
            rows = b.rows_plain
            found = False
            # vertical: [number, answer] rows
            for r in rows:
                vals = [c.strip() for c in r]
                if len(vals) >= 2 and re.fullmatch(r"(?:Q\.?\s*)?\d{1,3}\.?", vals[0]):
                    self.key[(self.key_section, re.sub(r"\D", "", vals[0]))] = (vals[1], b.locator)
                    found = True
            # horizontal: row of numbers followed by row of answers
            if not found and len(rows) >= 2:
                for i in range(len(rows) - 1):
                    nums, ans = rows[i], rows[i + 1]
                    if sum(bool(re.fullmatch(r"\d{1,3}", c.strip())) for c in nums) >= 2:
                        for n, a in zip(nums, ans):
                            if re.fullmatch(r"\d{1,3}", n.strip()) and a.strip():
                                self.key[(self.key_section, n.strip())] = (a.strip(), b.locator)
                                found = True
            return found
        if b.kind == "list_item" and b.ordered and b.list_label.isdigit():
            # auto-numbered list (Markdown / Word): the number is not part of the text
            self.key[(self.key_section, b.list_label)] = (plain, self._loc(b))
            return True
        entries = self._KEY_ENTRY.findall(plain)
        if len(entries) >= 2:
            for n, a in entries:
                self.key[(self.key_section, n)] = (a, self._loc(b))
            return True
        m = self._KEY_LINE.match(plain)
        if m:
            self.key[(self.key_section, m.group(1))] = (m.group(2).strip(), self._loc(b))
            return True
        if b.kind == "list_item" and b.ordered and b.list_label.isdigit():
            self.key[(self.key_section, b.list_label)] = (plain, self._loc(b))
            return True
        return False

    # =================================================== assets & close ==
    def _attach_asset(self, b: Block) -> None:
        if b.asset is None:
            return
        if self.cur is not None:
            self.cur.q.assets.append(b.asset)
        elif self.passage_open and self.passage is not None:
            self.passage.assets.append(b.asset)
        else:
            self.pending_assets.append(b.asset)

    def _close_question(self) -> None:
        if self.cur is None:
            return
        qb = self.cur
        self.cur = None
        text = " ".join(p for p in qb.text_parts if p).strip()
        text = re.sub(r"(<br>\s*){3,}", "<br><br>", text)
        mm = MARKS_TAIL.search(to_plain(text))
        if mm:
            qb.q.marks = float(mm.group(1))
            text = MARKS_TAIL.sub("", text)
        qb.q.text = sanitize(text)
        qb.q.reason = sanitize(qb.q.reason.strip())
        for o in qb.q.options:
            o.text = sanitize(o.text)
        if qb.ocr_conf:
            qb.q.metadata["ocr_confidence"] = round(min(qb.ocr_conf), 3)
        self.built.append(qb)

    # ======================================================== finalise ==
    def _finalise(self) -> None:
        r = self.res
        if self.pending_assets:
            r.warnings.append(f"{len(self.pending_assets)} image(s) appeared before any question and were not attached.")
            r.unrecognised.extend(f"image {a.id} (page {a.page})" for a in self.pending_assets)
        r.instructions = "\n".join(self.preamble_lines).strip()

        numbers_seen: dict[str, int] = {}
        for qb in self.built:
            numbers_seen[qb.q.number] = numbers_seen.get(qb.q.number, 0) + 1
        sec_title = {s.id: _norm_section(s.title) for s in r.sections}

        for qb in self.built:
            q = qb.q
            section_key = sec_title.get(q.section_id or "")
            hint = None
            if q.section_id:
                sec = next((s for s in r.sections if s.id == q.section_id), None)
                hint = self._type_hint(sec.title) if sec else None

            # ---- answer evidence from the answer-key section
            if not qb.answer_tokens and not qb.marked_options:
                key_hit = self.key.get((section_key, q.number))
                ambiguous = False
                if key_hit is None and (None, q.number) in self.key:
                    key_hit = self.key[(None, q.number)]
                    ambiguous = numbers_seen.get(q.number, 0) > 1
                if key_hit:
                    qb.answer_tokens.append(key_hit[0])
                    qb.answer_source = f"answer key ({key_hit[1]})"
                    if ambiguous:
                        qb.q.metadata["key_ambiguous"] = True

            self._classify(qb, hint)
            self._resolve_answer(qb)
            self._score(qb)
            r.questions.append(q)

        if self.key:
            used = sum(1 for q in r.questions if "answer key" in q.answer.note)
            if used < len(self.key):
                r.warnings.append(f"Answer key has {len(self.key)} entries but only {used} could be matched to questions.")
        # drop empty sections
        used_secs = {q.section_id for q in r.questions}
        for s in r.sections:
            if s.id not in used_secs and s.instructions:
                r.unrecognised.append(f"Heading '{s.title[:60]}' with text but no questions: {s.instructions[:160]}")
        r.sections = [s for s in r.sections if s.id in used_secs]
        used_psg = {q.passage_id for q in r.questions}
        orphan = [p for p in r.passages if p.id not in used_psg and to_plain(p.text)]
        for p in orphan:
            r.unrecognised.append(f"Passage without questions: {to_plain(p.text)[:160]}")
        r.passages = [p for p in r.passages if p.id in used_psg]
        for p in r.passages:
            p.text = sanitize(p.text)

    def _classify(self, qb: _QBuild, hint: Optional[str]) -> None:
        q = qb.q
        plain = to_plain(q.text)
        opts_plain = [to_plain(o.text).strip().lower().rstrip(".") for o in q.options]
        tc = 0.95
        declared = str(q.metadata.get("declared_type", "")).lower()
        if q.assertion or (q.reason and "assertion" in plain.lower()):
            t = "assertion_reason"
            if not q.options:
                qb.issues.append(("ar_no_options", "warning", "Assertion–reason question without answer options; add the standard options in the editor."))
        elif q.match is not None and (q.match.left or q.match.right):
            t = "match_following"
            if len(q.match.left) != len(q.match.right):
                qb.issues.append(("match_unbalanced", "warning", "Match lists have different lengths."))
        elif q.options:
            if len(q.options) == 2 and set(opts_plain) <= {"true", "false", "t", "f"}:
                t = "true_false"
            elif len(q.options) == 1:
                t = "unclassified"
                qb.issues.append(("single_option", "error", "Only one option was found."))
            elif MULTI_HINTS.search(plain) or "multi" in declared or len(set(qb.marked_options)) > 1 or _multi_answer(qb.answer_tokens):
                t = "mcq_multi"
            else:
                t = "mcq_single"
                if MATCH_HINTS.search(plain) and q.match is None and hint != "mcq_single":
                    qb.issues.append(("match_no_lists", "info", "Mentions matching but no matching lists were found; treated as MCQ."))
            avg = sum(len(o) for o in opts_plain) / max(1, len(opts_plain))
            if avg > 110:
                tc = 0.55
                qb.issues.append(("long_options", "warning", "Options are very long; they may actually be sub-questions."))
            labels = [_label_index(o.label) for o in q.options]
            if labels and labels != list(range(len(labels))) and not q.metadata.get("option_labels_inferred"):
                qb.issues.append(("option_sequence", "warning", f"Option labels are not in sequence: {', '.join(o.label for o in q.options)}."))
                tc = min(tc, 0.7)
        elif TF_HINTS.search(plain) or hint == "true_false" or "true" in declared and "false" in declared:
            t = "true_false"
        elif BLANK.search(plain) or hint == "fill_blank":
            t = "fill_blank"
            if not BLANK.search(plain):
                tc = 0.75
        elif q.passage_id and hint in (None, "case_based"):
            t = "case_based"
        elif q.assets and len(plain) < 200:
            t = "image_based"
            tc = 0.8
        elif hint in ("short_answer", "long_answer") and len(plain) >= 8:
            # section says "short/long answer"; marks and wording decide between them
            t = "long_answer" if (q.marks >= 4 or LONG_HINTS.search(plain)) else "short_answer"
            tc = 0.9
        elif len(plain) < 8:
            t = "unclassified"
            tc = 0.3
            qb.issues.append(("too_short", "warning", "Question text is very short; extraction may be incomplete."))
        elif hint == "mcq_single":
            t = "unclassified"
            tc = 0.4
            qb.issues.append(("mcq_without_options", "error", "Question is in a multiple-choice section but no options were found."))
        else:
            t = "long_answer" if (q.marks >= 4 or LONG_HINTS.search(plain)) else "short_answer"
            tc = 0.7
        q.type = t  # type: ignore[assignment]
        q.type_confidence = tc

    def _resolve_answer(self, qb: _QBuild) -> None:
        q = qb.q
        a = Answer()
        if qb.marked_options:
            a.option_ids = [q.options[i].id for i in sorted(set(qb.marked_options))]
            a.status = "extracted"
            a.raw = ", ".join(q.options[i].label for i in sorted(set(qb.marked_options)))
            a.note = "marked in source (tick / checked box)"
            q.answer = a
            return
        if not qb.answer_tokens:
            if qb.emphasised_options and len(qb.emphasised_options) == 1 and q.options:
                i = qb.emphasised_options[0]
                a.option_ids = [q.options[i].id]
                a.status = "uncertain"
                a.raw = q.options[i].label
                a.note = "only formatting suggests this answer (highlight/bold); teacher must confirm"
            q.answer = a
            return
        raw = qb.answer_tokens[-1]
        a.raw = raw
        a.note = qb.answer_source
        rawp = to_plain(raw)
        if q.metadata.get("key_ambiguous"):
            a.note += "; question numbers repeat across sections, key match is ambiguous"

        if q.type == "true_false" and not q.options:
            v = rawp.strip().lower().rstrip(".")
            if v in ("true", "t"):
                a.option_ids, a.status = ["true"], "extracted"
            elif v in ("false", "f"):
                a.option_ids, a.status = ["false"], "extracted"
            else:
                a.status = "uncertain"
        elif q.options:
            labels = _answer_labels(rawp)
            by_label = {o.label.upper(): o for o in q.options}
            if labels and all(l in by_label for l in labels):
                a.option_ids = [by_label[l].id for l in labels]
                a.status = "extracted"
            else:
                # try matching option text
                norm = rawp.strip().lower().rstrip(".")
                hit = [o for o in q.options if to_plain(o.text).strip().lower().rstrip(".") == norm]
                if len(hit) == 1:
                    a.option_ids = [hit[0].id]
                    a.status = "extracted"
                    a.note += "; matched by option text"
                else:
                    a.status = "uncertain"
                    a.note += f"; could not map '{rawp[:40]}' to an option"
            if q.type == "true_false" and a.option_ids:
                # normalise to true/false ids for the renderer
                o = next(o for o in q.options if o.id == a.option_ids[0])
                a.option_ids = ["true" if to_plain(o.text).lower().startswith("t") else "false"]
                q.options = []
        elif q.type == "match_following" and q.match:
            pairs = re.findall(r"([A-Da-d]|i{1,3}|iv)\s*[-–→:=]\s*(\d|[ivx]{1,4}|[p-sP-S])", rawp)
            if pairs:
                for l, rgt in pairs:
                    li = _any_index(l)
                    ri = _any_index(rgt)
                    if li is not None and ri is not None:
                        a.pairs[str(li)] = ri
                a.status = "extracted" if len(a.pairs) == len(q.match.left) else "uncertain"
            else:
                a.status = "uncertain"
        else:
            # fill in the blank / short / long answer: model answer text
            a.text = [t.strip() for t in re.split(r"\s*/\s*|\s+or\s+", rawp) if t.strip()] if q.type == "fill_blank" else [rawp]
            a.status = "extracted"
        if q.metadata.get("key_ambiguous") and a.status == "extracted":
            a.status = "uncertain"
        q.answer = a

    def _score(self, qb: _QBuild) -> None:
        q = qb.q
        conf = 1.0
        conf = min(conf, q.type_confidence + 0.05)
        for code, sev, _ in qb.issues:
            conf -= 0.15 if sev == "error" else 0.08 if sev == "warning" else 0.02
        if q.answer.status == "uncertain":
            conf -= 0.1
        ocr = q.metadata.get("ocr_confidence")
        if ocr is not None:
            conf = min(conf, float(ocr))
            low = q.metadata.get("ocr_uncertain_lines") or []
            if low:
                qb.issues.append(("ocr_low_confidence", "warning",
                                  f"{len(low)} OCR line(s) below {self.OCR_LINE_THRESHOLD:.0%} confidence (lowest {ocr:.0%}); compare with the scan: "
                                  + " | ".join(l['text'][:60] for l in low[:3])))
            else:
                qb.issues.append(("ocr_source", "info", f"Text read by OCR (lowest line confidence {ocr:.0%})."))
        q.confidence = round(max(0.05, min(1.0, conf)), 2)
        q.metadata["extraction_issues"] = [{"code": c, "severity": s, "message": m} for c, s, m in qb.issues]

    def _loc(self, b: Block) -> str:
        if b.locator:
            return b.locator
        return f"page {b.page}" if b.page else ""


# ------------------------------------------------------------- helpers --
def _norm_section(title: str) -> Optional[str]:
    m = SECTION_HEADING.match(title or "")
    return m.group(1).upper() if m else None


def _is_match_header(row: list[str]) -> bool:
    j = " ".join(row).lower()
    return bool(re.search(r"column|list|set|group|\bi\b|\bii\b", j))


def _strip_label(rich: str) -> str:
    return re.sub(r"^\s*\(?[A-Za-z0-9]{1,3}\)?[.)]\s+", "", rich).strip()


def _strip_prefix_rich(rich: str, n_plain_chars: int) -> str:
    """Remove the first n plain-text characters from rich text, keeping tags."""
    if n_plain_chars <= 0:
        return rich
    out = []
    i = 0
    removed = 0
    while i < len(rich):
        if rich[i] == "<":
            j = rich.find(">", i)
            if j < 0:
                break
            out.append(rich[i:j + 1])
            i = j + 1
            continue
        if removed < n_plain_chars:
            if rich[i] == "&":
                j = rich.find(";", i)
                if 0 < j - i < 10:
                    i = j + 1
                    removed += 1
                    continue
            i += 1
            removed += 1
            continue
        out.append(rich[i:])
        break
    res = "".join(out).strip()
    # collapse empty wrappers left behind, e.g. "<b></b>"
    return re.sub(r"<(b|strong|i|em|u|span)>\s*</\1>", "", res).strip()


def _split_inline_options(rich: str, first_label: Optional[str] = None) -> tuple[str, list[tuple[str, str]]]:
    """Split "stem (a) x (b) y (c) z" into stem + options when labels are sequential."""
    plain_marks = list(INLINE_OPT.finditer(rich))
    if not plain_marks:
        return rich, []
    labels = [(m.group(1) or m.group(2)).upper() for m in plain_marks]
    start_letter = _label_index(first_label) + 1 if first_label else 0
    # find a run of sequential labels starting at A (or after first_label)
    seq: list[re.Match] = []
    expect = start_letter
    for m, lab in zip(plain_marks, labels):
        if _label_index(lab) == expect:
            seq.append(m)
            expect += 1
    if len(seq) < (1 if first_label else 2):
        return rich, []
    stem = rich[: seq[0].start()].strip()
    opts = []
    for i, m in enumerate(seq):
        end = seq[i + 1].start() if i + 1 < len(seq) else len(rich)
        opts.append(((m.group(1) or m.group(2)).upper(), rich[m.end():end].strip()))
    return stem, opts


def _answer_labels(raw: str) -> list[str]:
    raw = raw.strip()
    m = re.match(r"^(?:option\s*)?\(?([A-Ha-h])\)?(?:\s*(?:,|and|&|\+)\s*\(?([A-Ha-h])\)?)*(?=$|[\s.,;:)\-–])", raw, re.I)
    if not m:
        return []
    head = raw[: m.end()]
    return [x.upper() for x in re.findall(r"(?<![A-Za-z])([A-Ha-h])(?![A-Za-z])", head)]


def _multi_answer(tokens: list[str]) -> bool:
    return any(len(_answer_labels(to_plain(t))) > 1 for t in tokens)


_ROMAN = {"i": 0, "ii": 1, "iii": 2, "iv": 3, "v": 4, "vi": 5, "vii": 6, "viii": 7}


def _any_index(tok: str) -> Optional[int]:
    t = tok.strip().lower()
    if t.isdigit():
        return int(t) - 1
    if t in _ROMAN:
        return _ROMAN[t]
    if len(t) == 1 and t in "abcdefgh":
        return "abcdefgh".index(t)
    if len(t) == 1 and t in "pqrs":
        return "pqrs".index(t)
    return None


def _table_html(b: Block) -> str:
    rows = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in b.rows)
    return f"<table>{rows}</table>"


def segment(blocks: list[Block], document: str, fmt: str) -> ImportResult:
    return Segmenter(document, fmt).run(blocks)
