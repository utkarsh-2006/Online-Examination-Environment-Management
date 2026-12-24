"""Common question-structure engine.

Turns an ordered stream of `Block`s (from PDF, DOCX, Markdown or conventional
HTML) into sections, passages, questions, options and answer keys.

Every block is classified before it can become part of a question:
  institution / exam title / subtitle / exam metadata / candidate field /
  instructions / section heading / section instructions / question /
  option / answer line / expected answer / explanation / response area /
  answer-key heading / answer-key entry / teacher note / image / unrecognised.
The classification of each block is recorded (`content_map`) so the import
report shows why something did or did not become a question.

Design rules:
  * Deterministic pattern-based extraction; no AI, no network.
  * A numbered line is a question only in question context: numbered lines in
    the instructions, the paper header or the answer key are not questions.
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
from ..schema import (Answer, Asset, AssetAssociation, ImportResult, MatchSpec, Option, Passage, Question, QuestionPart, Section,
                      SourceRef, TeacherMaterial)
from . import figures
from .blocks import Block

# ----------------------------------------------------------------- patterns --
Q_START = re.compile(
    r"^\s*(?:(?:Q(?:uestion)?|Qn|Ques)\s*\.?\s*(?:No\.?\s*)?(\d{1,3})\s*[.):\]\-–—]?\s+"  # Q1 / Q.1 / Question 1
    r"|(\d{1,3})\s*[.)\]](?:\s+|(?=\(\s*(?:[a-h]|[ivx]{1,4})\s*\)))"  # 1. / 1) / 1] / "11.(a)"
    r"|\((\d{1,3})\)\s+)"  # (1)
    r"(\S.*)$",
    re.S,
)
OPT_START = re.compile(r"^\s*(?:\(([A-Ha-h])\)|\[([A-Ha-h])\]|([A-Ha-h])[.)])\s*(\S.*)$", re.S)
INLINE_OPT = re.compile(r"(?:(?<=\s)|^)(?:\(([a-hA-H])\)|([a-hA-H])\))\s+")
ANSWER_LINE = re.compile(r"^\s*(?:correct\s+|right\s+)?(?:ans(?:wer)?s?|key)\s*(?:\(s\))?\s*[:.\-–=)]\s*(.+)$", re.I | re.S)
EXPECTED_LINE = re.compile(r"^\s*(?:expected|model|sample|suggested)\s+(?:answer|response|solution)s?\s*[:.\-–=]\s*(.+)$", re.I | re.S)
EXPLANATION_LINE = re.compile(r"^\s*(?:explanation|solution|hint|rationale)\s*[:.\-–]\s*(.*)$", re.I | re.S)
# answer space printed for the candidate: "Answer: ______", "Working: ......", a line of underscores,
# or a response template such as "Answer: True / False". These are not answers.
RESPONSE_AREA = re.compile(r"^\s*(?:(?:answer|working|solution|rough\s+work|space\s+for\s+working|response)\s*[:.\-–]?\s*)?[_.…\s]{6,}$", re.I)
ANSWER_TEMPLATE = re.compile(r"^\s*(?:true\s*(?:/|or)\s*false|t\s*/\s*f|yes\s*(?:/|or)\s*no)\s*\.?$", re.I)
# "[2 marks | Select all that apply]" / "(1 mark)" at the start or end of a question
MARKS_TAG = re.compile(r"[\[(]\s*(\d+(?:\.\d+)?)\s*(?:marks?|mks?|m)\b\.?\s*(?:[|,;:—–\-]\s*([^\])\[(]{1,48}?))?\s*[\])]", re.I)
# header of a heading-style question: "Question 6 — 2 marks — Multiple select"
QHEAD_META = re.compile(r"^[\s—–\-:|.]*(?:(\d+(?:\.\d+)?)\s*marks?\b)?\s*(?:[—–\-|:,]\s*(.{1,48}))?\s*$", re.I)
ASSERTION_LINE = re.compile(r"^\s*assertion\s*(?:\(\s*A\s*\))?\s*[:.\-–]\s*(.*)$", re.I | re.S)
REASON_LINE = re.compile(r"^\s*reason\s*(?:\(\s*R\s*\))?\s*[:.\-–]\s*(.*)$", re.I | re.S)
ANSWER_KEY_HEADING = re.compile(
    r"^\s*(?:answer\s*key|answers?|key\s+to\s+answers|answer\s+sheet|solutions?|marking\s+scheme)\s*(?:\(.*\))?\s*[:.]?\s*$", re.I
)
# headings that open teacher-only material: "TEACHER ANSWER KEY — DO NOT DISPLAY TO CANDIDATES",
# "Teacher reference / not for candidate display", "Marking scheme", "Answers"
TEACHER_HEADING = re.compile(
    r"\banswer[\s-]*keys?\b|\bmarking\s+(?:scheme|guide|key)\b|\bkey\s+to\s+answers\b|\banswers?\s+(?:and|&)\s+solutions?\b"
    r"|\bteacher'?s?\s+(?:reference|copy|key|answers?|notes?|use|only|material)\b|\bfor\s+teachers?\s+only\b"
    r"|\bnot\s+for\s+(?:the\s+)?(?:candidates?|students?|learners?)\b"
    r"|\bdo\s+not\s+(?:display|show|distribute|give)\b.{0,20}\b(?:candidates?|students?|learners?)\b",
    re.I,
)
INSTITUTION = re.compile(
    r"\b(?:college|school|university|universit[ée]|institute|institution|academy|vidyalaya[m]?|polytechnic|matriculation"
    r"|higher\s+secondary|public\s+school|board\s+of|department\s+of|faculty\s+of|council\s+of|kendriya|campus)\b",
    re.I,
)
# "Label: value" pairs found in the paper header (also colon-less "SUBJECT Physics LEVEL Grade 12")
META_LABELS = [
    ("subject", r"subject(?:\s+name)?|course(?:\s+name)?"),
    ("academic_level", r"level|class|grade|standard|std\.?|semester|programme|program|year\s+of\s+study"),
    ("duration", r"duration|time\s+allowed|time\s+allotted|time"),
    ("total_marks", r"max(?:imum)?\.?\s+marks?|total\s+marks?|full\s+marks?|marks"),
    ("institution", r"institution|school|college|university|centre|center"),
    ("candidate", r"candidate(?:'s)?\s+(?:name|id|number|no\.?)|student(?:'s)?\s+(?:name|id|number|no\.?)|name\s+of\s+(?:the\s+)?candidate"
                  r"|roll\s*(?:no\.?|number)|register\s*(?:no\.?|number)|reg\.?\s*no\.?|admission\s*(?:no\.?|number)|signature(?:\s+of\s+\w+)?|name"),
    ("field", r"q(?:uestion)?\.?\s*(?:paper\s+)?code|qp\s*code|date|paper\s+code|course\s+code|subject\s+code|exam(?:ination)?\s+code|set|series|version|session|term|exam(?:ination)?|paper|test"),
]
_META_LABEL_RE = re.compile(r"\b(?:" + "|".join(f"(?P<{k}{i}>{p})" for i, (k, p) in enumerate(META_LABELS)) + r")(?![\w])", re.I)
# a question header on its own line: "Question 3", "Q.3", "### Question 3"
QHEAD_ONLY = re.compile(r"^\s*(?:Q(?:uestion)?|Ques|Qn)\s*\.?\s*(?:No\.?\s*)?(\d{1,3})\s*[.:)]?\s*$", re.I)
INSTRUCTION_TEXT = re.compile(
    r"^\s*(?:answer|attempt|all\s+questions|write|use|read|candidates?|students?|do\s+not|don'?t|there\s+are|this\s+(?:question\s+)?paper|"
    r"each\s+question|marks?\b|the\s+(?:question\s+)?paper|the\s+teacher|questions?\s+\d|question\s+(?:no\.?\s*)?\d|sections?\b|show|draw|"
    r"calculators?|mobile|electronic|time\b|separate|neat|illegible|internal\s+choice|figures?\s+(?:in|to)|start|begin|ensure|check|"
    r"no\s+(?:marks|negative)|negative\s+marking|for\s+(?:numerical|each|all|multiple)|in\s+(?:case|section)|lines\s+labelled|you\s+(?:must|may|should|have)|"
    r"select|choose\s+(?:one|any)|only\b|rough\s+work|blue|black)",
    re.I,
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
INSTRUCTIONS_HEADING = re.compile(
    r"^\s*(?:general\s+|important\s+|special\s+)?instructions?(?:\s+(?:to|for)\s+(?:the\s+)?(?:candidates?|students?|examinees?))?\s*[:.\-–—]?\s*$"
    r"|^\s*read\s+the\s+(?:following\s+)?instructions(?:\s+carefully)?\s*[:.]?\s*$",
    re.I,
)
TICK = re.compile(r"\s*(?:✓|✔|☑|\(correct\)|\[correct\]|\*correct\*)\s*", re.I)
BLANK = re.compile(r"_{3,}|…{2,}|\.{5,}|\(\s*\)\s*$|\[\s*\]")
LONG_HINTS = re.compile(r"\b(explain|describe|discuss|derive|elaborate|in\s+detail|write\s+(?:a\s+)?(?:short\s+)?note|essay|compare\s+and\s+contrast|illustrate|prove)\b", re.I)
MULTI_HINTS = re.compile(r"\b(select\s+all|choose\s+all|more\s+than\s+one|one\s+or\s+more\s+(?:correct|options)|all\s+that\s+apply|multiple\s+correct)\b", re.I)
TF_HINTS = re.compile(r"\b(true\s+or\s+false|true\s*/\s*false|\(\s*T\s*/\s*F\s*\)|state\s+whether)\b", re.I)
MATCH_HINTS = re.compile(r"\bmatch\b", re.I)
CALC_HINTS = re.compile(r"\b(calculate|compute|evaluate\s+the|find\s+the\s+(?:value|magnitude|current|resistance|voltage|force|energy|work)|"
                        r"determine\s+the\s+(?:value|magnitude)|how\s+(?:much|many)|what\s+is\s+the\s+value)\b", re.I)
# a paper-kind line printed above or below the title ("PRACTICE ASSESSMENT / SAMPLE FILE", "Half-yearly examination")
PAPER_KIND = re.compile(r"\b(assessment|examination|exam|test|quiz|question\s+paper|practice|mock|sample|model\s+paper|worksheet|"
                        r"half[\s-]*yearly|annual|mid[\s-]*term|term[\s-]*end|unit\s+test|revision|fixture)\b", re.I)
# university paper header lines (each a whole line)
SEMESTER_LINE = re.compile(
    r"^\s*(?:(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|\d{1,2}\s*(?:st|nd|rd|th)|[IVX]{1,4})\s+semester"
    r"|semester\s*[:\-–]?\s*(?:[IVX]{1,4}|\d{1,2}))\s*$", re.I)
COURSE_LINE = re.compile(r"^\s*([A-Z]{2,5}\s?\d{3,6}[A-Z]?)\s*[–—:\-]\s*(\S.{2,100}?)\s*$")  # "ME18701 – FINITE ELEMENT ANALYSIS"
DEPARTMENT_LINE = re.compile(
    r"^\s*(?:\(\s*((?:department\s+of\s+)?[A-Za-z][A-Za-z&,.\s]{2,60}?\b(?:engineering|technology|sciences?|studies|management|"
    r"commerce|arts|pharmacy|architecture|medicine))\s*\)|((?:department\s+of\s+)?[A-Za-z][A-Za-z&,.\s]{2,60}?\b(?:engineering|technology)))\s*$",
    re.I)
# a row of the course-outcome table; the trailing digit is its RBT-level column
COURSE_OUTCOME = re.compile(r"^\s*CO\s*[-.]?\s*(\d{1,2})\s*[:.\-–]?\s+([A-Za-z].*?)(?:\s+\d)?\s*$")
REGULATION_LINE = re.compile(r"^\s*\(?\s*regulations?\s*[:\-–]?\s*([\w/.\- ]{2,30}?)\s*\)?\s*$", re.I)
# the printed column headers of a marks / outcome table: "CO RBT", "LEVEL", "Marks CO RBT", "COURSE STATEMENT RBT".
# They are layout, never a section, a title or a value.
_COL_WORD = r"(?:course|outcomes?|statements?|rbt|level|co|marks?|bloom'?s|bl|bt|k[-\s]?level|cognitive|q\.?\s*no\.?|sl\.?\s*no\.?)"
COLUMN_HEADER = re.compile(rf"^\s*{_COL_WORD}(?:\s+{_COL_WORD})*\s*$", re.I)
_COL_KEY = re.compile(r"\b(?:rbt|level|co|bt|bl|k[-\s]?level|outcomes?|statements?)\b", re.I)
CHOOSE_LINE = re.compile(r"^\s*(?:choose|select|pick|mark)\s+(?:the\s+)?(?:correct|right|best|appropriate)\s+(?:option|answer|alternative|code)s?\b", re.I)

SECTION_TYPE_HINTS = [
    # ("objective" alone is not used: "Mixed objective questions" sections also hold true/false, fill-in and matching)
    (re.compile(r"multiple[\s-]*choice|\bmcqs?\b|choose\s+the\s+(?:correct|best)|objective[\s-]*type", re.I), "mcq_single"),
    (re.compile(r"fill\s+in\s+the\s+blanks?", re.I), "fill_blank"),
    (re.compile(r"true\s+or\s+false|true\s*/\s*false|state\s+whether", re.I), "true_false"),
    (re.compile(r"match\s+the\s+following|matching", re.I), "match_following"),
    (re.compile(r"assertion", re.I), "assertion_reason"),
    (re.compile(r"numerical|numericals|\bproblems?\b|calculations?", re.I), "numerical"),
    (re.compile(r"very\s+short|short[\s-]*answer|one\s+word|one\s+mark", re.I), "short_answer"),
    (re.compile(r"long[\s-]*answer|essay|descriptive", re.I), "long_answer"),
    (re.compile(r"case[\s-]*(?:study|based)|passage|comprehension|source[\s-]*based", re.I), "case_based"),
]

LETTERS = "ABCDEFGH"

# "For visually impaired students": a replacement version of the question printed for those candidates only.
# It is not an extra question; it is kept as teacher reference.
VISUALLY_IMPAIRED = re.compile(
    r"^\s*for\s+(?:the\s+)?(?:visually\s+(?:impaired|challenged|handicapped)|blind|differently[\s-]+abled)\s+"
    r"(?:students?|candidates?|learners?)\b", re.I)
# a lettered item printed with no text after it ("A." above a picture option)
LONE_OPTION_LABEL = re.compile(r"^\s*(?:\(([A-Ha-h])\)|([A-Ha-h])[.)])\s*$")
LETTER_LABEL = re.compile(r"^\s*(?:\(([A-Ha-h])\)|([A-Ha-h])[.)])(?:\s*(\S.*))?$", re.S)
# "Students to attempt either option A or B." / "Attempt either sub-part C or D." / "Attempt any one"
CHOICE_LINE = re.compile(r"^\s*(?:students?\s+(?:to|may|should|must)\s+)?attempt\s+(?:either|any)\b", re.I)
# a sub-item label at a line start, kept on its own line when sub-parts stay as printed text
SUBITEM_START = re.compile(r"^\s*(?:\(?[ivx]{1,4}\)|[IVX]{1,4}[.)]|\(?[A-Ha-h][.)]|\([A-Ha-h]\))")
# an equation whose text layer did not survive: equation-editor fallback glyphs ("¿", "∨" for |…|),
# or a run of one/two-character tokens left by a stacked fraction or exponents ("7 2 z −1 + 1 8 z −2")
GARBLED_MATH = re.compile(r"[¿∨]|(?:(?<=\s)|^)(?:[^\s,;]{1,2}\s+){6,}[^\s,;]{1,2}(?=\s|$)")

# "(OR)" / "OR" / "— OR —" on its own line: internal choice between alternatives of one question
OR_LINE = re.compile(r"^\s*[(\[\-–—]*\s*or\s*[)\]\-–—]*\s*$", re.I)
# a lettered question part: "(a) A rod subjected to …" / "b) Derive …" (lower case: "(A)" is an option label)
PART_START = re.compile(r"^\s*(?:\(\s*([a-h])\s*\)|([a-h])\))\s*(\S.*)$", re.S)
# marks and outcome columns printed at the end of a part's first line: "… over   <b>(14)</b>   <b>1</b>   <b>3</b>"
_FMT = r"</?(?:b|strong|i|em|u|span)>"
PART_MARKS_TAIL = re.compile(rf"(?:\s|{_FMT})*\(\s*(\d{{1,3}}(?:\.\d+)?)\s*\)(?:\s|{_FMT}|\d{{1,2}}(?![\d.]))*$")
# a question's first line ending in the table's columns once column headers were printed:
# "… models.   <b>1</b>   <b>2</b>" (CO, RBT level) or "… for the   <b>(10)</b>   <b>1</b>   <b>3</b>" (marks, CO, RBT level)
QUESTION_COLUMNS_TAIL = re.compile(
    rf"(?:\s|{_FMT})+(?:\(\s*(\d{{1,3}}(?:\.\d+)?)\s*\)(?:\s|{_FMT})+)?(\d{{1,2}})(?:\s|{_FMT})+(\d)(?:\s|{_FMT})*$")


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
    in_assertion: bool = False
    expected_tokens: list[str] = field(default_factory=list)  # "Expected answer:" lines (model answers)
    expected_source: str = ""
    response_areas: int = 0  # answer-space lines removed from the question
    parts: list["_PartBuild"] = field(default_factory=list)
    pages: set = field(default_factory=set)  # pages on which the question (before any part) has text
    or_pending: bool = False  # an "(OR)" was read; the next block opens the alternative
    vi_lines: Optional[list[str]] = None  # collecting the version printed for visually impaired students
    vi_texts: list[str] = field(default_factory=list)
    text_mode: bool = False  # nested choices the part model cannot hold: keep the lettered items as printed text
    math_pages: set = field(default_factory=set)  # pages where the question has equation-editor content (PDF)
    symbol_lost_pages: set = field(default_factory=set)  # pages with a drawn math symbol (bar) that could not be placed


@dataclass
class _PartBuild:
    part: QuestionPart
    text_parts: list[str] = field(default_factory=list)
    pages: set = field(default_factory=set)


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
        self.placements: list[figures.Placement] = []  # where each image met the reading order
        self.preamble_lines: list[str] = []  # instructions
        self.instruction_numbers: list[int] = []
        self.instr_to_section = False
        self.title_block = False  # the previous block was the title (for two-line titles)
        self.title_locked = False  # metadata seen: later short lines are not title continuations
        self.title_from_kind = False  # the provisional title is a paper-kind line ("PRACTICE ASSESSMENT")
        self.outcome_open = False  # the previous header block was a course-outcome row (its text may wrap)
        self.columns: set[str] = set()  # table column headers printed in the current section ("co", "rbt", "level", "marks")
        self.group_stem: list[str] = []  # a grid row shared by the next questions (assertion–reason instructions)
        self.group_options: list[tuple[str, str]] = []
        self.group_open = False
        self.next: Optional[Block] = None  # look-ahead
        self.cmap: list[dict] = []
        self.counts: dict[str, int] = {}
        self.key_used: set = set()

    # ============================================================ driver ==
    def run(self, blocks: list[Block]) -> ImportResult:
        for i, b in enumerate(blocks):
            self.next = blocks[i + 1] if i + 1 < len(blocks) else None
            try:
                self._consume(b)
            except Exception as e:  # never let one odd block kill the import
                self._mark(b, "unrecognised")
                self.res.unrecognised.append(f"[{b.locator or b.page}] could not interpret block ({e}): {b.plain[:120]}")
        self._close_question()
        self._finalise()
        return self.res

    def _mark(self, b: Block, cls: str) -> None:
        """Record how a source block was classified (import report: content map)."""
        self.counts[cls] = self.counts.get(cls, 0) + 1
        if len(self.cmap) < 800:
            self.cmap.append({"loc": self._loc(b), "class": cls, "text": (b.plain or "").strip()[:90] if b.kind != "table" else f"table {len(b.rows_plain)}×{max((len(r) for r in b.rows_plain), default=0)}"})

    def _consume(self, b: Block) -> None:
        plain = b.plain.strip()
        if b.kind == "rule":
            return
        if b.kind == "image":
            self._mark(b, "image")
            self._attach_asset(b)
            return
        if not plain and b.kind != "table":
            return
        was_title = self.title_block
        self.title_block = False

        # ---- the version of a question printed for visually impaired candidates: teacher reference, never a question
        if self.cur is not None and self.cur.vi_lines is not None:
            ends = (b.style in ("qnum", "group_instruction") or (b.kind == "heading" and SECTION_HEADING.match(plain))
                    or self._is_teacher_heading(b, plain) or self._question_start(b) is not None)
            if not ends:
                self.cur.vi_lines.append(_table_html(b) if b.kind == "table" else b.text)
                self._mark(b, "visually_impaired_alternative")
                return
            self._end_vi(self.cur)
        if self.cur is not None and b.kind != "table" and VISUALLY_IMPAIRED.match(plain) and self.mode != "answer_key":
            self.cur.vi_lines = []
            self._mark(b, "visually_impaired_alternative")
            return

        # ---- a grid row shared by the questions that follow it ("The following two questions consist of …
        # A. Both A and R are true …"): instructions and the common options of those questions
        if b.style == "group_instruction" and self.mode != "answer_key":
            self._close_question()
            if not self.group_open:
                self.group_stem, self.group_options = [], []
            self.group_open = True
            om = OPT_START.match(plain)
            if om and (self.group_options or len(om.group(4)) > 3):
                self.group_options.append(((om.group(1) or om.group(2) or om.group(3)).upper(),
                                           _strip_prefix_rich(b.text, plain[: len(plain) - len(om.group(4))])))
            elif self.group_options and not om:
                lab, txt = self.group_options[-1]
                self.group_options[-1] = (lab, f"{txt} {b.text}")
            else:
                self.group_stem.append(b.text)
            self._mark(b, "group_instruction")
            return
        self.group_open = False

        # ---- "(OR)": an internal choice inside a question, never a section heading -------
        if OR_LINE.match(plain) and self.mode != "answer_key":
            self._mark(b, "alternative_separator")
            qb = self.cur
            if qb is not None:
                if not qb.text_mode and qb.q.options and not qb.parts and not qb.q.assertion:
                    if len(qb.q.options) == 1:
                        # "A. … OR B. …": two lettered alternatives (upper-case letters, as in CBSE papers)
                        self._options_to_parts(qb, "alternatives")
                    else:
                        # "A. … B. … C. … OR D. …": a choice inside the sub-parts, which one part list cannot express
                        self._to_text_mode(qb, "nested_choice", "This question has an internal choice between some of its "
                                           "sub-parts (for example “C or D”). The sub-parts are kept as printed text; check "
                                           "the student paper and the marks.")
                if qb.text_mode:
                    qb.text_parts.append("<br><b>OR</b>")
                    return
                qb.or_pending = True
                qb.q.part_mode = "alternatives"
            return

        # ---- printed column headers ("CO RBT" / "LEVEL" / "Marks CO RBT"): layout, not content ----
        if self.mode != "answer_key" and b.kind != "table" and len(plain) <= 60 and COLUMN_HEADER.match(plain) and _COL_KEY.search(plain):
            self._mark(b, "column_header")
            self.columns.update(w.lower() for w in re.findall(r"[A-Za-z]+", plain))
            return

        # ---- teacher-only material / answer-key section -------------
        if self._is_teacher_heading(b, plain):
            self._close_question()
            self.mode = "answer_key"
            self.key_section = None
            self._mark(b, "answer_key_heading")
            self._teacher_note(b, kind="answer_key" if re.search(r"key|answer|scheme|solution", plain, re.I) else "teacher_note", heading=True)
            return
        if self.mode == "answer_key":
            if self._consume_key(b):
                self._mark(b, "answer_key_entry")
                self._teacher_note(b, kind="answer_key")  # keep the key as teacher reference too
                return
            # a heading that is not key-like ends the key section
            if b.kind == "heading" and not SECTION_HEADING.match(plain):
                self.mode = "questions"
            elif b.kind != "heading":
                # explanatory text and marking notes inside the teacher section stay teacher-only
                self._mark(b, "teacher_note")
                self._teacher_note(b, kind="marking_note" if re.match(r"\s*marking|\s*mark\s+scheme|\s*award|\s*accept", plain, re.I) else "teacher_note")
                return

        # ---- structured question tables -----------------------------
        if b.kind == "table" and self._table_is_question_bank(b):
            self._close_question()
            if self._table_is_answer_key(b):
                # "Question | Answer" with only numbers in the question column: a key, not questions
                self.mode = "answer_key"
                self._consume_key(b)
                self._mark(b, "answer_key_entry")
                self._teacher_note(b, kind="answer_key")
                return
            self._mark(b, "question_table")
            self._consume_question_table(b)
            return

        # ---- paper header: institution, title, metadata, candidate fields
        if self.mode == "preamble" and self.cur is None and not self.built and self.section is None:
            if self._consume_header(b, plain, was_title):
                return

        # ---- "Instructions" heading (before the questions, or later for a section / a second paper)
        if INSTRUCTIONS_HEADING.match(plain) and (b.kind == "heading" or b.emphasis or (self.cur is None and not self.built)):
            self._close_question()
            self.mode = "instructions"
            self.instr_to_section = bool(self.built) and self.section is not None
            self._mark(b, "instructions_heading")
            return

        # ---- numbered instructions are not questions -------------------
        if self.mode == "instructions" and self.cur is None and b.kind in ("para", "list_item") and not SECTION_HEADING.match(plain):
            if self._consume_instruction(b, plain):
                return

        # ---- section headings ----------------------------------------
        sec = SECTION_HEADING.match(plain)
        hint_type = self._type_hint(plain)
        is_heading_like = (
            b.kind == "heading"
            or (sec is not None and len(plain) < 120)
            # a short type line ("Multiple Choice Questions") is a heading only between questions:
            # inside a question, "Choose the correct option:" is part of that question
            or (hint_type is not None and self.cur is None and b.kind == "para" and len(plain) < 70 and "?" not in plain
                and not OPT_START.match(plain) and not ANSWER_LINE.match(plain)
                and not ASSERTION_LINE.match(plain) and not REASON_LINE.match(plain))
        )
        if self.mode == "instructions" and b.kind != "heading" and not sec:
            is_heading_like = False  # e.g. "Section A carries 1 mark" inside the instructions
        if is_heading_like and not self._question_start(b):
            if sec or hint_type or self.mode in ("questions",) or b.kind == "heading" and self.res.title:
                self._mark(b, "section_heading")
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

    # ================================================== paper header ==
    def _is_teacher_heading(self, b: Block, plain: str) -> bool:
        """A heading (or short emphasised line) that opens teacher-only material such as an answer key."""
        if b.kind in ("list_item", "table") or Q_START.match(plain):
            return False
        if (b.kind == "heading" or len(plain) < 40) and ANSWER_KEY_HEADING.match(plain):
            return True
        if not self.built and self.cur is None and PAPER_KIND.search(plain) and not re.search(r"do\s+not|not\s+for|teacher", plain, re.I):
            return False  # "Practice Assessment | Answer-key extraction test" is the paper's subtitle
        heading_like = b.kind == "heading" or (
            b.kind == "para" and len(plain) <= 100 and not plain.endswith((".", "?"))
            and (b.emphasis or (plain.upper() == plain and any(c.isalpha() for c in plain))))
        return heading_like and bool(TEACHER_HEADING.search(plain))

    def _teacher_note(self, b: Block, kind: str, heading: bool = False) -> None:
        tm = self.res.teacher_material
        if heading:
            tm.append(TeacherMaterial(kind=kind, title=b.plain.strip()[:160], locator=self._loc(b)))
            return
        content = _table_html(b) if b.kind == "table" else b.text
        if tm and (tm[-1].kind == kind or kind == "teacher_note" or b.kind == "table"):
            tm[-1].text = (tm[-1].text + ("" if b.kind == "table" else "<br>") + content) if tm[-1].text else content
            if b.kind == "table" and tm[-1].kind == "teacher_note":
                tm[-1].kind = "answer_key"
        else:
            tm.append(TeacherMaterial(kind=kind, text=content, locator=self._loc(b)))

    def _table_is_answer_key(self, b: Block) -> bool:
        """'Question | Answer' tables whose question column holds only numbers are a consolidated key."""
        header = [c.strip() for c in b.rows_plain[0]]
        qi = next((i for i, h in enumerate(header) if self._QCOL.match(h)), None)
        if qi is None or len(header) < 2:
            return False
        vals = [r[qi].strip() for r in b.rows_plain[1:] if qi < len(r) and r[qi].strip()]
        return bool(vals) and all(re.fullmatch(r"(?:Q\.?\s*)?\d{1,3}[.)]?", v, re.I) for v in vals)

    @staticmethod
    def _label_kind(m: re.Match) -> str:
        return next(k for k, v in m.groupdict().items() if v).rstrip("0123456789")

    def _meta_pairs(self, plain: str) -> list[tuple[str, str, str]]:
        """'Label: value' pairs in a header line -> [(kind, label, value)].

        Handles "Subject: Physics", "Candidate name: ____ Candidate ID: ____" and the
        colon-less upper-case form "SUBJECT Physics LEVEL Grade 12" (PDF tables)."""
        hits = []
        for m in _META_LABEL_RE.finditer(plain):
            label = m.group(0)
            colon = re.match(r"\s*[:：]\s*|\s+[-–]\s+", plain[m.end():])
            upper_form = label.isupper() and len(label) > 2
            if not colon and not upper_form:
                continue
            hits.append((m, self._label_kind(m), colon.end() if colon else 0))
        if not hits or hits[0][0].start() > 0:
            return []
        out = []
        for i, (m, kind, skip) in enumerate(hits):
            end = hits[i + 1][0].start() if i + 1 < len(hits) else len(plain)
            value = plain[m.end() + skip:end].strip(" |;,")
            out.append((kind, m.group(0).strip(), value))
        return out

    def _apply_meta(self, kind: str, label: str, value: str) -> None:
        r = self.res
        blank = not value or bool(re.fullmatch(r"[_.…\s-]*", value))
        if kind == "candidate" or (blank and kind not in ("subject", "duration", "total_marks")):
            r.metadata.candidate_fields.append(label[:60])
            return
        if kind == "subject" and not r.subject:
            r.subject = value[:80]
        elif kind == "academic_level" and not r.academic_level:
            r.academic_level = value[:80]
        elif kind == "duration" and not r.duration_minutes:
            m = re.search(r"(\d+(?:\.\d+)?)\s*(hours?|hrs?|h\b|minutes?|mins?|m\b)?", value, re.I)
            if m:
                v = float(m.group(1))
                r.duration_minutes = int(v * 60 if (m.group(2) or "").lower().startswith("h") else v)
                h2 = re.search(r"(\d+)\s*(?:minutes?|mins?)", value[m.end():], re.I)
                if h2 and (m.group(2) or "").lower().startswith("h"):
                    r.duration_minutes += int(h2.group(1))
            else:
                r.metadata.fields[label] = value
        elif kind == "total_marks" and not r.total_marks:
            m = re.search(r"\d+(?:\.\d+)?", value)
            if m:
                r.total_marks = float(m.group(0))
            else:
                r.metadata.fields[label] = value
        elif kind == "institution" and not r.institution:
            r.institution = value[:160]
        else:
            if re.fullmatch(r"q(?:uestion)?\.?\s*(?:paper\s+)?code|qp\s*code", label.strip(), re.I):
                label = "Question code"
            r.metadata.fields[label[:60]] = value[:200]

    def _consume_header(self, b: Block, plain: str, was_title: bool) -> bool:
        """Paper header before the instructions / first section. Returns True when consumed."""
        r = self.res
        if INSTRUCTIONS_HEADING.match(plain) or SECTION_HEADING.match(plain) or PASSAGE_HEADING.match(plain):
            return False
        if b.kind == "table":
            # metadata grid: SUBJECT | Physics | LEVEL | Grade 12  (label cell followed by value cell)
            pairs, n_cells = [], 0
            for row in b.rows_plain:
                cells = [c.strip() for c in row if c.strip()]
                n_cells += len(cells)
                i = 0
                while i < len(cells):
                    lab = cells[i].rstrip(":： ")
                    m = _META_LABEL_RE.fullmatch(lab)
                    if m and i + 1 < len(cells):
                        pairs.append((self._label_kind(m), lab, cells[i + 1]))
                        i += 2
                    else:
                        pairs.extend(self._meta_pairs(cells[i]))
                        i += 1
            if pairs and len(pairs) * 2 >= n_cells - 1:
                for kind, label, value in pairs:
                    self._apply_meta(kind, label, value)
                self._mark(b, "exam_metadata")
                self.title_locked = True
                return True
            return False
        qs = Q_START.match(plain)
        if qs or (b.kind == "list_item" and b.ordered):
            # numbered lines before any section: instructions unless they read like a question
            if self._looks_like_question(b, plain):
                return False
            if INSTRUCTION_TEXT.match(qs.group(4) if qs else plain):
                self.mode = "instructions"
                return self._consume_instruction(b, plain)
            return False
        # a label printed on its own ("Reg. No." above the register-number boxes) is a form field, never a title or a value
        lab = _META_LABEL_RE.fullmatch(plain.rstrip(":：._ ").strip())
        if lab:
            kind = self._label_kind(lab)
            if kind == "candidate":
                r.metadata.candidate_fields.append(re.sub(r"[\s:：_…-]+$", "", plain)[:60])  # "Reg. No." / "Candidate name"
                self._mark(b, "candidate_field")
            else:
                self._mark(b, "header_label")
            return True
        if self._consume_university_header(b, plain):
            return True
        # course-outcome table: "CO 1 The students will … on   3" and its wrapped line "mechanical systems."
        was_outcome, self.outcome_open = self.outcome_open, False
        om = COURSE_OUTCOME.match(plain)
        if om:
            r.metadata.header_lines.append(f"CO{om.group(1)}: {om.group(2).strip()}"[:300])
            self.outcome_open = True
            self._mark(b, "course_outcome")
            return True
        # a wrapped outcome row continues in lower case ("problems."), or after a row cut mid-sentence ("… in the field of" / "Engineering.")
        if was_outcome and b.kind != "heading" and len(plain) <= 120 and r.metadata.header_lines and (
                plain[:1].islower() or (not r.metadata.header_lines[-1].rstrip().endswith((".", "?", "!", ")", ":"))
                                        and len(plain) <= 60 and not INSTRUCTION_TEXT.match(plain) and not META_PATTERNS["duration"].search(plain))):
            r.metadata.header_lines[-1] = f"{r.metadata.header_lines[-1]} {plain}"[:300]
            self.outcome_open = True
            self._mark(b, "course_outcome")
            return True
        pairs = self._meta_pairs(plain)
        if pairs:
            for kind, label, value in pairs:
                self._apply_meta(kind, label, value)
            self._mark(b, "candidate_field" if all(k == "candidate" or not v.strip("_.… ") for k, _, v in pairs) else "exam_metadata")
            self.title_locked = True
            return True
        for key, pat in META_PATTERNS.items():  # "Time: 3 hours   Max. Marks: 80" written inline
            if pat.search(plain) and len(plain) < 140:
                self._consume_preamble(b, plain)
                self._mark(b, "exam_metadata")
                self.title_locked = True
                return True
        short = len(plain) <= 140 and not plain.endswith((".", "?")) or b.kind == "heading"
        if not short:
            return False
        if INSTITUTION.search(plain) and not r.institution and not r.title and len(plain) <= 120:
            r.institution = plain[:160]
            self._mark(b, "institution")
            return True
        kind_line = bool(PAPER_KIND.search(plain))
        if not r.title:
            r.title = plain[:150]
            self.title_from_kind = kind_line
            self.title_block = True
            self._mark(b, "exam_title")
            return True
        if not getattr(self, "title_locked", False):
            if self.title_from_kind and not kind_line:
                # "PRACTICE ASSESSMENT" above "Grade 12 Physics": the first line was a paper-kind line
                r.metadata.subtitle = r.title
                r.title = plain[:150]
                self.title_from_kind = False
                self.title_block = True
                self._mark(b, "exam_title")
                return True
            if was_title and not kind_line and len(plain) <= 80 and not r.title.endswith(plain):
                # two-line title: "Grade 12 Physics" / "Electricity & Magnetism"
                r.title = f"{r.title} — {plain}"[:150]
                self._mark(b, "exam_title")
                return True
        if kind_line and not r.metadata.subtitle:
            r.metadata.subtitle = plain[:160]
            self._mark(b, "exam_subtitle")
            return True
        if INSTITUTION.search(plain) and not r.institution:
            r.institution = plain[:160]
            self._mark(b, "institution")
            return True
        r.metadata.header_lines.append(plain[:200])
        self._mark(b, "header_text")
        return True

    def _consume_university_header(self, b: Block, plain: str) -> bool:
        """Whole-line header entries of university papers: "Seventh Semester", "ME18701 – FINITE ELEMENT ANALYSIS",
        "(Mechanical Engineering)", "(Regulation 2018/2018A)". Each is metadata, so none of them becomes the title."""
        r = self.res
        if SEMESTER_LINE.match(plain):
            if not r.academic_level:
                r.academic_level = plain.strip()[:80]
            self._mark(b, "exam_metadata")
            return True
        m = COURSE_LINE.match(plain)
        if m and not PAPER_KIND.search(m.group(2)):
            if not r.subject:
                r.subject = re.sub(r"\s+", " ", plain).strip()[:80]
            r.metadata.fields.setdefault("Course code", m.group(1).replace(" ", ""))
            self._mark(b, "exam_metadata")
            return True
        m = REGULATION_LINE.match(plain)
        if m:
            r.metadata.fields.setdefault("Regulation", m.group(1).strip())
            self._mark(b, "exam_metadata")
            return True
        m = DEPARTMENT_LINE.match(plain)
        if m and not INSTITUTION.search(plain):  # "Department of …" lines keep their existing institution handling
            dept = (m.group(1) or m.group(2)).strip()
            r.metadata.fields.setdefault("Department", re.sub(r"\s+", " ", dept)[:120])
            self._mark(b, "exam_metadata")
            return True
        return False

    def _looks_like_question(self, b: Block, plain: str) -> bool:
        """Evidence that a numbered line is a question rather than an instruction."""
        body = plain
        qs = Q_START.match(plain)
        if qs:
            body = qs.group(4)
        if body.rstrip().endswith("?") or BLANK.search(body) or MARKS_TAG.search(body):
            return True
        if ASSERTION_LINE.match(body) or TF_HINTS.search(body) and not INSTRUCTION_TEXT.match(body):
            return True
        return self._options_follow()

    def _options_follow(self) -> bool:
        nxt = self.next
        if nxt is not None and nxt.kind != "table":
            np_ = nxt.plain.strip()
            if OPT_START.match(np_) or (nxt.kind == "list_item" and nxt.level > 0) or (nxt.kind == "list_item" and nxt.checked is not None):
                return True
        return False

    def _consume_instruction(self, b: Block, plain: str) -> bool:
        """A numbered/bulleted line inside the instructions. Returns False if it should be read as a question."""
        qs = Q_START.match(plain)
        num = b.list_label if (b.kind == "list_item" and b.ordered and b.list_label.isdigit()) else (qs.group(1) or qs.group(2) or qs.group(3)) if qs else None
        if self._looks_like_question(b, plain):
            body = qs.group(4) if qs else plain
            strong = self._options_follow() or bool(BLANK.search(body)) or bool(MARKS_TAG.search(body))
            if strong or not INSTRUCTION_TEXT.match(body):
                return False  # the questions start without a section heading
            self.res.warnings.append(f"[{self._loc(b)}] numbered line in the instructions reads partly like a question; "
                                     f"kept as instruction {num or ''}: {plain[:100]}")
        text = plain if not (b.kind == "list_item" and b.ordered) else f"{b.list_label}. {plain}"
        if b.kind == "list_item" and not b.ordered:
            text = f"• {plain}"
        if self.instr_to_section and self.section is not None:
            # an Instructions block after questions belongs to the current section, not to the paper header
            self.section.instructions = (self.section.instructions + "\n" + text).strip()
        else:
            self.preamble_lines.append(text)
        if num:
            self.instruction_numbers.append(int(num))
        self._mark(b, "instruction")
        return True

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
        dm = SECTION_MARKS[0].search(plain)  # "(5 x 14 = 70 Marks)": 5 questions worth 70 marks in all
        if dm:
            self.section.declared_questions = int(dm.group(1))
            tot = re.search(r"=\s*(\d+(?:\.\d+)?)", plain[dm.start():])
            self.section.declared_total = float(tot.group(1)) if tot else None
        self.columns = set()  # each section prints its own column headers
        self.section_hint = hint_type
        self.res.sections.append(self.section)
        self.last_number = None
        if hint_type == "case_based":
            self.passage = Passage(title=plain[:120])
            self.res.passages.append(self.passage)
            self.passage_open = True

    # ====================================================== questions ==
    def _question_start(self, b: Block) -> Optional[tuple[str, str]]:
        if b.style == "qnum":  # the number cell of a question grid (PDF)
            return b.plain.strip().rstrip(".)"), ""
        if b.kind == "list_item" and b.ordered and b.list_label.isdigit() and b.level == 0:
            # numbered list items are questions unless we are clearly inside an option list
            if self.cur is not None and self._looks_like_option_list_item(b):
                return None
            return b.list_label, b.text
        if b.kind not in ("para", "heading", "list_item"):
            return None
        h = QHEAD_ONLY.match(b.plain)
        if h and (b.kind == "heading" or b.emphasis or len(b.plain.strip()) < 20):
            return h.group(1), ""  # "### Question 3": the text follows in the next block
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
        rich = _strip_prefix_rich(b.text, b.plain[: len(b.plain) - len(rest_plain)])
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
        if b.marks is not None:  # the marks column of a question grid
            q.marks = b.marks
            q.metadata["marks_source"] = "marks column"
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
        self._mark(b, "question")
        self._track_ocr(b)
        self._note_math(qb, b)
        if b.page is not None:
            qb.pages.add(b.page)
        # images met before this question started are *candidates* for it, never attached by order alone
        for a in self.pending_assets:
            self.placements.append(figures.Placement(a, "before_question", q, None,
                                                     same_page_text=a.page is None or a.page == b.page))
        self.pending_assets = []
        # "12. (a) A rod subjected to …": the question is made of lettered parts
        pm = PART_START.match(to_plain(rich))
        if pm and (pm.group(1) or pm.group(2)) == "a" and not _split_inline_options(rich)[1]:
            self._start_part(qb, "a", _strip_part_label(rich, "a"), b)
            return
        rich = self._take_column_values(qb, rich)
        head = QHEAD_META.match(to_plain(rich))
        if head and (b.kind == "heading" or b.emphasis or len(to_plain(rich)) < 60) and (head.group(1) or not to_plain(rich).strip()):
            # "Question 6 — 2 marks — Multiple select": a header line, the question text follows
            if head.group(1):
                q.marks = float(head.group(1))
                q.metadata["marks_source"] = "question header"
            if head.group(2):
                q.metadata["declared_type"] = head.group(2).strip()
            return
        self._add_question_text(rich, b)

    def _take_column_values(self, qb: _QBuild, rich: str) -> str:
        """Once the section printed column headers (CO / RBT level / Marks), the first line of each question ends
        with those columns' values. They are question metadata, not question text."""
        if not (self.columns & {"co", "rbt", "level", "bt", "bl"}):
            return rich
        m = QUESTION_COLUMNS_TAIL.search(rich)
        if not m or not to_plain(rich[: m.start()]).strip():
            return rich
        if m.group(1):
            qb.q.marks = float(m.group(1))
            qb.q.metadata["marks_source"] = "marks column"
        qb.q.metadata["course_outcome"] = f"CO{m.group(2)}"
        qb.q.metadata["rbt_level"] = m.group(3)
        return re.sub(r"<(b|strong|i|em|u|span)>\s*</\1>", "", rich[: m.start()]).strip()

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
            self.cur.in_assertion = True
            return
        # inline options "... (a) x (b) y (c) z (d) w"
        stem, opts = _split_inline_options(rich)
        if opts:
            self.cur.text_parts.append(stem)
            for label, txt in opts:
                self._add_option(label, txt, b)
            return
        self.cur.text_parts.append(rich)

    # ------------------------------------------------ question parts --
    def _start_part(self, qb: _QBuild, label: str, rich: str, b: Block, inferred: bool = False) -> None:
        """Open part `label` of the current question; its first line may end with "(14) 2 3" (marks, outcome columns)."""
        part = QuestionPart(label=label, source=SourceRef(document=self.document, format=self.fmt, page=b.page,
                                                          locator=self._loc(b), excerpt=b.plain[:200]))
        m = PART_MARKS_TAIL.search(rich)
        if m and to_plain(rich[: m.start()]).strip():
            part.marks = float(m.group(1))
            nums = re.findall(r"\d+(?:\.\d+)?", to_plain(rich[m.start():]))
            if len(nums) == 3 and self.columns & {"co", "rbt", "level", "bt", "bl"}:
                # "(14) 2 3": marks, course outcome and RBT level columns
                qb.q.metadata.setdefault("course_outcome", f"CO{nums[1]}")
                qb.q.metadata.setdefault("rbt_level", nums[2])
            rich = rich[: m.start()].rstrip()
        pb = _PartBuild(part=part)
        if rich and to_plain(rich).strip():
            pb.text_parts.append(rich)
        if b.page is not None:
            pb.pages.add(b.page)
        qb.parts.append(pb)
        qb.q.parts.append(part)
        qb.or_pending = False
        qb.opt_open = qb.in_reason = qb.in_assertion = False
        if inferred:
            qb.q.metadata["part_labels_inferred"] = True
        self._mark(b, "question_part")

    def _convert_to_parts(self, qb: _QBuild) -> None:
        """An "(OR)" inside a question that had no lettered parts: what was read so far is the first alternative."""
        pb = _PartBuild(part=QuestionPart(label="a", source=qb.q.source.model_copy()), text_parts=qb.text_parts, pages=set(qb.pages))
        qb.text_parts = []
        qb.parts.append(pb)
        qb.q.parts.append(pb.part)
        qb.q.metadata["part_labels_inferred"] = True
        for p in self.placements:  # images already placed in the question now belong to that first alternative
            if p.question is qb.q and p.part is None:
                p.part = pb.part

    def _next_part_label(self, qb: _QBuild) -> str:
        if not qb.parts:
            return "a"
        last = qb.parts[-1].part.label.lower()
        i = "abcdefgh".find(last)
        return "abcdefgh"[i + 1] if 0 <= i < 7 else ""

    def _open_alternative(self, qb: _QBuild, label: Optional[str], rich: str, b: Block) -> None:
        if not qb.parts:
            self._convert_to_parts(qb)
        nxt = self._next_part_label(qb)
        self._start_part(qb, label or nxt, rich, b, inferred=label is None)

    def _options_to_parts(self, qb: _QBuild, mode: str) -> None:
        """Lettered items read as options were sub-questions ("A. State Snell's law. B. Define …"): make them parts."""
        for o in qb.q.options:
            part = QuestionPart(label=o.label, source=qb.q.source.model_copy())
            txt = o.text
            m = PART_MARKS_TAIL.search(txt)  # "… experiment one? (1)"
            if m and to_plain(txt[: m.start()]).strip():
                part.marks = float(m.group(1))
                txt = txt[: m.start()].rstrip()
            qb.parts.append(_PartBuild(part=part, text_parts=[txt] if to_plain(txt).strip() else [], pages=set(qb.pages)))
            qb.q.parts.append(part)
        qb.q.options = []
        qb.marked_options, qb.emphasised_options = [], []
        qb.opt_open = False
        qb.q.part_mode = mode  # type: ignore[assignment]
        qb.q.metadata["parts_from_lettered_items"] = True
        qb.q.metadata.pop("option_labels_inferred", None)

    def _to_text_mode(self, qb: _QBuild, code: str, message: str) -> None:
        """Keep lettered items (and what follows) as printed text, flagged for the teacher."""
        for o in qb.q.options:
            qb.text_parts.append(f"<br>{o.label}. {o.text}".rstrip())
        qb.q.options = []
        qb.marked_options, qb.emphasised_options = [], []
        qb.opt_open = False
        qb.text_mode = True
        qb.issues.append((code, "warning", message))

    @staticmethod
    def _end_vi(qb: _QBuild) -> None:
        if qb.vi_lines:
            qb.vi_texts.append(" <br>".join(x for x in qb.vi_lines if x))
        qb.vi_lines = None

    def _consume_part_text(self, qb: _QBuild, b: Block, plain: str) -> None:
        pm = PART_START.match(plain)
        label = (pm.group(1) or pm.group(2)) if pm else None
        lm = LETTER_LABEL.match(plain) if qb.q.metadata.get("parts_from_lettered_items") and not pm else None
        if lm and (lm.group(1) or lm.group(2)).lower() == self._next_part_label(qb):
            # "B. How is the information …" after "A. … OR": the next lettered alternative, label kept as printed
            lab = lm.group(1) or lm.group(2)
            body = _strip_prefix_rich(b.text, plain[: len(plain) - len(lm.group(3))]) if lm.group(3) else ""
            if qb.or_pending:
                self._open_alternative(qb, lab, body, b)
            else:
                self._start_part(qb, lab, body, b)
            return
        if pm and label == self._next_part_label(qb):
            body = _strip_part_label(b.text, label)
            if qb.or_pending:
                self._open_alternative(qb, label, body, b)
            else:
                self._start_part(qb, label, body, b)
            return
        if qb.or_pending:
            # the alternative after "(OR)" is not lettered: it starts here
            self._open_alternative(qb, None, b.text, b)
            return
        self._mark(b, "question_text")
        pb = qb.parts[-1]
        rich = b.text
        tail = PART_MARKS_TAIL.search(rich)
        if (tail and pb.part.marks is not None and to_plain(rich[: tail.start()]).strip()
                and self.columns & {"co", "rbt", "level", "marks", "bt", "bl"}):
            # "(ii) Realize the following system …   (7)   2   3": a sub-division of the part with its own marks (7 + 7)
            sub = float(tail.group(1))
            br = qb.q.metadata.setdefault("part_marks_breakdown", {})
            br[pb.part.label] = f"{br.get(pb.part.label, f'{pb.part.marks:g}')} + {sub:g}"
            pb.part.marks += sub
            rich = rich[: tail.start()].rstrip()
        pt = pb.text_parts
        sub_item = SUBITEM_START.match(plain) and (qb.q.metadata.get("parts_from_lettered_items") or re.match(r"\s*\(\s*[ivx]{1,4}\s*\)", plain))
        pt.append(("<br>" + rich) if pt and sub_item else rich)

    @staticmethod
    def _note_math(qb: _QBuild, b: Block) -> None:
        """Remember equation-editor content (PDF): it is checked by the teacher before the paper can be published."""
        if b.style in ("math", "math_bar", "math_lost"):
            qb.math_pages.add(b.page or 0)
        if b.style == "math_bar":
            qb.q.metadata["overbars_recovered"] = True
        if b.style == "math_lost":
            qb.symbol_lost_pages.add(b.page or 0)

    def _consume_in_question(self, b: Block, plain: str) -> None:
        qb = self.cur
        assert qb is not None
        self._track_ocr(b)
        self._note_math(qb, b)
        self._consume_in_question_body(qb, b, plain)
        # remember on which pages the current question / part has text (used to judge image positions)
        if b.page is not None and self.cur is qb:
            (qb.parts[-1].pages if qb.parts else qb.pages).add(b.page)

    def _consume_in_question_body(self, qb: _QBuild, b: Block, plain: str) -> None:
        if (qb.parts or qb.or_pending) and b.kind in ("table", "code"):
            content = _table_html(b) if b.kind == "table" else f"<pre><code>{b.text}</code></pre>"
            if qb.or_pending:
                self._open_alternative(qb, None, content, b)
            else:
                qb.parts[-1].text_parts.append(content)
            return
        if b.kind == "table":
            self._question_table(b)
            return
        if b.kind == "code":
            qb.text_parts.append(f"<pre><code>{b.text}</code></pre>")
            return

        # answer space printed for the candidate ("Answer: ______", "Working: ....", "Answer: True / False")
        am = ANSWER_LINE.match(plain)
        if RESPONSE_AREA.match(plain) or (am and (RESPONSE_AREA.match(am.group(1)) or ANSWER_TEMPLATE.match(am.group(1)))):
            qb.response_areas += 1
            qb.opt_open = qb.in_reason = qb.in_assertion = False
            self._mark(b, "response_area")
            return
        m = EXPECTED_LINE.match(plain)
        if m:
            qb.expected_tokens.append(m.group(1).strip())
            qb.expected_source = f"expected-answer line ({self._loc(b)})"
            qb.opt_open = qb.in_reason = qb.in_assertion = False
            self._mark(b, "expected_answer")
            return
        if am:
            qb.answer_tokens.append(am.group(1).strip())
            qb.answer_source = f"inline answer line ({self._loc(b)})"
            qb.opt_open = qb.in_reason = qb.in_assertion = False
            self._mark(b, "answer_line")
            return
        m = EXPLANATION_LINE.match(plain)
        if m:
            qb.q.explanation = (qb.q.explanation + " " + escape(m.group(1))).strip()
            qb.opt_open = qb.in_reason = qb.in_assertion = False
            self._mark(b, "explanation")
            return
        if qb.parts or qb.or_pending:
            self._consume_part_text(qb, b, plain)
            return
        m = ASSERTION_LINE.match(plain)
        if m:
            qb.q.assertion = escape(m.group(1)).strip()
            qb.in_reason = False
            qb.in_assertion = True
            self._mark(b, "assertion")
            return
        m = REASON_LINE.match(plain)
        if m and (qb.q.assertion or "assertion" in " ".join(qb.text_parts).lower()):
            qb.q.reason = escape(m.group(1)).strip()
            qb.in_reason = True
            qb.in_assertion = False
            self._mark(b, "reason")
            return
        if (qb.in_reason or qb.in_assertion) and (CHOOSE_LINE.match(plain) or (plain.endswith(":") and len(plain) < 80)):
            # "Choose the correct option:" after the reason belongs to the question stem
            qb.in_reason = qb.in_assertion = False
            qb.text_parts.append(b.text)
            self._mark(b, "question_text")
            return
        if not qb.text_mode and CHOICE_LINE.match(plain) and qb.q.options:
            # "Attempt either sub-part C or D." after sub-parts A and B: a choice inside the sub-parts
            self._to_text_mode(qb, "nested_choice", "This question has an internal choice between some of its sub-parts "
                               "(for example “C or D”). The sub-parts are kept as printed text; check the student paper and the marks.")
        if qb.text_mode:
            qb.text_parts.append(("<br>" if SUBITEM_START.match(plain) or CHOICE_LINE.match(plain) else " ") + b.text)
            self._mark(b, "question_text")
            return
        lone = LONE_OPTION_LABEL.match(plain)
        prev_text = to_plain(" ".join(qb.text_parts)).rstrip()
        if lone and qb.q.match is None and (qb.q.options or not prev_text or prev_text[-1] in "?:.)" or not prev_text[-1].isalnum()):
            # "A." printed alone: its content follows (sub-items, or a picture)
            self._add_option(lone.group(1) or lone.group(2), "", b)
            self._mark(b, "option")
            return
        self._mark(b, "option" if OPT_START.match(plain) or b.kind == "list_item" else "question_text")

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
            body = _strip_prefix_rich(b.text, plain[: len(plain) - len(om.group(4))])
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
        if qb.in_assertion:
            qb.q.assertion += " " + b.text
        elif qb.in_reason:
            qb.q.reason += " " + b.text
        elif qb.opt_open and qb.q.options and self.fmt == "pdf":
            # wrapped option line in a PDF (a sub-item "I. …" / "(i) …" of a lettered item keeps its own line)
            sep = "<br>" if SUBITEM_START.match(plain) and qb.q.options[-1].text else " "
            qb.q.options[-1].text = (qb.q.options[-1].text + sep + b.text).strip() if qb.q.options[-1].text else b.text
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
        qb.in_reason = qb.in_assertion = False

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
                body = _strip_prefix_rich(rc, c[: len(c) - len(om.group(4))])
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
        """Record where the image met the reading order; `figures.associate` decides where it belongs."""
        a = b.asset
        if a is None:
            return
        if self.cur is not None:
            qb = self.cur
            if qb.opt_open and qb.q.options and not to_plain(qb.q.options[-1].text).strip() and not a.caption:
                # "A." printed beside a picture: the picture is that option (labelled from the source, in order)
                a.caption = f"Option {qb.q.options[-1].label}"
                qb.q.metadata["picture_options"] = True
            part = qb.parts[-1].part if qb.parts else None
            pages = qb.parts[-1].pages if qb.parts else qb.pages
            kind = "between_parts" if qb.or_pending else "inside"
            self.placements.append(figures.Placement(a, kind, qb.q, part, same_page_text=a.page is None or a.page in pages))
        elif self.passage_open and self.passage is not None:
            a.association = AssetAssociation(confidence="medium", method="layout", evidence="inside the passage text", target="passage")
            self.passage.assets.append(a)
        else:
            self.pending_assets.append(a)

    def _close_question(self) -> None:
        if self.cur is None:
            return
        qb = self.cur
        self.cur = None
        self._end_vi(qb)
        q0 = qb.q
        # shared assertion–reason options printed once above a group of questions
        if self.group_options or self.group_stem:
            if q0.assertion and not q0.options and self.group_options:
                if self.group_stem:
                    qb.text_parts.insert(0, " ".join(self.group_stem))
                    self.group_stem = []
                for lab, txt in self.group_options:
                    q0.options.append(Option(label=lab, text=txt.strip()))
                q0.metadata["options_source"] = "shared instructions above the question group"
            elif not q0.assertion:
                if self.group_stem:  # shared text that is not for a group of assertion–reason questions: keep it here
                    qb.text_parts.insert(0, " ".join(self.group_stem))
                self.group_stem, self.group_options = [], []
        if not qb.parts and not qb.text_mode and len(q0.options) >= 2 and self._options_are_subparts(qb):
            self._options_to_parts(qb, "all")
        text = " ".join(p for p in qb.text_parts if p).strip()
        text = re.sub(r"(<br>\s*){3,}", "<br><br>", text)
        if self.fmt == "pdf":
            # a word hyphenated at a line end: "current- carrying" -> "current-carrying"
            text = re.sub(r"(?<=[A-Za-z])-((?:\s*</?\w+>)*)\s+(?=(?:<\w+>)*[a-z])", r"-\1", text)
            text = re.sub(r"(?<=[A-Z]{2})-\s+(?=[A-Z]{2,}\b)", "-", text)  # an acronym split at a line end: "DIT- FFT"
            qb.q.assertion = re.sub(r"(?<=[A-Za-z])- (?=[a-z])", "-", qb.q.assertion)
            qb.q.reason = re.sub(r"(?<=[A-Za-z])- (?=[a-z])", "-", qb.q.reason)
        # "[2 marks | Select all that apply]" at the start or end of the question (or of the reason line)
        for attr in ("text", "reason", "assertion"):
            val = text if attr == "text" else getattr(qb.q, attr)
            new, found = _take_marks_tag(val)
            if found:
                marks, declared = found
                if "marks_source" not in qb.q.metadata:
                    qb.q.marks = marks
                    qb.q.metadata["marks_source"] = "marks tag"
                if declared and not qb.q.metadata.get("declared_type"):
                    qb.q.metadata["declared_type"] = declared
                if attr == "text":
                    text = new
                else:
                    setattr(qb.q, attr, new)
                break
        if qb.response_areas:
            qb.q.metadata["response_lines"] = qb.response_areas
        if qb.parts:
            self._close_parts(qb)
        elif qb.or_pending or qb.q.part_mode == "alternatives":
            # "(OR)" followed by the next numbered question: the paper offers two numbered alternatives
            qb.q.part_mode = "all"
            qb.issues.append(("or_between_questions", "info", "An “OR” separates this question from the next one; "
                                                              "the paper may offer them as alternatives."))
        qb.q.text = sanitize(text)
        qb.q.assertion = sanitize(qb.q.assertion.strip())
        qb.q.reason = sanitize(qb.q.reason.strip())
        for o in qb.q.options:
            o.text = sanitize(o.text)
        if qb.ocr_conf:
            qb.q.metadata["ocr_confidence"] = round(min(qb.ocr_conf), 3)
        if qb.vi_texts:
            vi = sanitize("<br><br>".join(qb.vi_texts))
            qb.q.metadata["visually_impaired_alternative"] = vi
            self.res.teacher_material.append(TeacherMaterial(
                kind="teacher_note", title=f"Question {qb.q.number}: version for visually impaired students", text=vi,
                locator=qb.q.source.locator))
            qb.issues.append(("visually_impaired_version", "info", "The paper prints a replacement version of this question for "
                                                                   "visually impaired students. It is kept as teacher reference, "
                                                                   "not imported as a separate question."))
        if self.fmt == "pdf":
            texts = [qb.q.text, qb.q.assertion, qb.q.reason] + [p.text for p in qb.q.parts] + [o.text for o in qb.q.options]
            # each text on its own: short options side by side ("6 J", "12 J", "24 J") are not a broken equation
            if any(GARBLED_MATH.search(to_plain(re.sub(r"<table.*?</table>", " ", t, flags=re.S))) for t in texts if t):
                qb.issues.append(("equation_unreadable", "warning", "An equation in this question did not come through the PDF text "
                                  f"layer cleanly (stacked fractions, exponents or equation-editor symbols). Compare it with page "
                                  f"{qb.q.source.page or '?'} of the source and correct it in the editor."))
            elif qb.math_pages:
                pages = ", ".join(str(p) for p in sorted(qb.math_pages) if p)
                note = (" Overbars drawn above letters (for example X̄, R̄) were recovered from the page drawing; check they are on "
                        "the right letters." if qb.q.metadata.get("overbars_recovered") else "")
                qb.issues.append(("equation_check", "warning", "This question contains equations set with an equation editor "
                                  f"(page {pages or '?'}). Their symbols were read from the PDF, but fractions, bars and stacked "
                                  "layouts may be flattened; check them against the source." + note))
            if qb.symbol_lost_pages:
                pages = ", ".join(str(p) for p in sorted(qb.symbol_lost_pages) if p)
                qb.issues.append(("symbol_lost", "warning", f"A drawn mathematical symbol (such as a bar over a letter) on page "
                                  f"{pages or '?'} could not be placed in the text, so a symbol is missing here. Add it in the "
                                  "editor (for example X̄ for the mean)."))
        self.built.append(qb)

    def _options_are_subparts(self, qb: _QBuild) -> bool:
        """Lettered items that are sub-questions, not answer options: no stem before them, items that are themselves
        questions, or a marks column giving the question more than one mark."""
        if qb.q.assertion or qb.q.reason or qb.q.match is not None or qb.marked_options:
            return False
        plains = [to_plain(o.text).strip() for o in qb.q.options]
        if not all(plains):
            return False
        if not to_plain(" ".join(qb.text_parts)).strip():
            return True
        if sum(p.endswith("?") for p in plains) * 2 > len(plains):
            return True
        return qb.q.metadata.get("marks_source") == "marks column" and qb.q.marks >= 2

    def _close_parts(self, qb: _QBuild) -> None:
        q = qb.q
        for pb in qb.parts:
            t = " ".join(x for x in pb.text_parts if x).strip()
            t = re.sub(r"(<br>\s*){3,}", "<br><br>", t)
            if self.fmt == "pdf":
                t = re.sub(r"(?<=[A-Za-z])-((?:\s*</?\w+>)*)\s+(?=(?:<\w+>)*[a-z])", r"-\1", t)
                t = re.sub(r"(?<=[A-Z]{2})-\s+(?=[A-Z]{2,}\b)", "-", t)
            pb.part.text = sanitize(t)
            if not to_plain(pb.part.text).strip():
                qb.issues.append(("empty_part", "warning", f"Part ({pb.part.label}) has no text."))
        if qb.or_pending:
            qb.issues.append(("or_without_alternative", "warning", "An “OR” ends this question but no alternative follows it."))
        marks = [pb.part.marks for pb in qb.parts]
        if all(m is not None for m in marks):
            total = max(marks) if q.part_mode == "alternatives" else sum(marks)  # type: ignore[arg-type,type-var]
            if q.part_mode == "alternatives" and len(set(marks)) > 1:
                qb.issues.append(("alternative_marks", "warning", f"The alternatives carry different marks ({', '.join(f'{m:g}' for m in marks)})."))
            if "marks_source" not in q.metadata or q.metadata.get("marks_source") == "section":
                if self.section and self.section.marks_per_question and abs(self.section.marks_per_question - total) > 1e-9:
                    qb.issues.append(("marks_section_mismatch", "info", f"The parts carry {total:g} marks; the section heading says "
                                                                         f"{self.section.marks_per_question:g} per question."))
                q.marks = float(total)
                q.metadata["marks_source"] = "part marks"

    # ======================================================== finalise ==
    def _finalise(self) -> None:
        r = self.res
        # decide which question/part every extracted image belongs to (captions, references, layout)
        unassigned, issues, notes = figures.associate([qb.q for qb in self.built], self.placements, self.pending_assets, self.document)
        for qb in self.built:
            qb.issues.extend(issues.get(qb.q.id, []))
        r.unassigned_assets = unassigned
        r.warnings.extend(notes)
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

            # ---- answer evidence from the consolidated answer key (Pattern C / D)
            kk = (section_key, q.number)
            key_hit = self.key.get(kk)
            ambiguous = False
            if key_hit is None and (None, q.number) in self.key:
                kk = (None, q.number)
                key_hit = self.key[kk]
                ambiguous = numbers_seen.get(q.number, 0) > 1
            inline = bool(qb.answer_tokens or qb.marked_options)
            if key_hit:
                self.key_used.add(kk)
            if key_hit and not inline:
                qb.answer_tokens.append(key_hit[0])
                qb.answer_source = f"answer key ({key_hit[1]})"
                if ambiguous:
                    qb.q.metadata["key_ambiguous"] = True

            self._classify(qb, hint)
            self._resolve_answer(qb)
            if key_hit and inline:
                self._cross_check(qb, key_hit)
            if qb.expected_tokens:
                # Pattern B: "Expected answer:" is the model answer / worked solution (teacher-only)
                exp = " ".join(qb.expected_tokens)
                q.metadata["expected_answer"] = exp
                q.explanation = (q.explanation + " " if q.explanation else "") + escape(exp)
            self._score(qb)
            r.questions.append(q)

        if self.key:
            unused = [k for k in self.key if k not in self.key_used]
            if unused:
                r.warnings.append(f"Answer key has {len(self.key)} entries but {len(unused)} could not be matched to a question: "
                                  + ", ".join(f"{s + ' ' if s else ''}{n}" for s, n in unused[:12]))
        missing = [q.number for q in r.questions if q.answer.status == "missing" and q.type not in ("short_answer", "long_answer", "case_based")]
        if missing:
            r.warnings.append(f"No answer found in the source for question(s) {', '.join(missing[:30])}; none was invented. Set them in the editor.")
        written = [q.number for q in r.questions if q.answer.status == "missing" and q.type in ("short_answer", "long_answer", "case_based")]
        if written:
            r.warnings.append(f"No model answer in the source for written question(s) {', '.join(written[:30])}; none was invented "
                              "(they are marked by the teacher).")
        r.content_counts = dict(self.counts)
        r.content_map = self.cmap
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
        plain = " ".join([to_plain(q.text)] + [to_plain(p.text) for p in q.parts]).strip()
        has_assets = bool(q.assets or any(p.assets for p in q.parts))
        opts_plain = [to_plain(o.text).strip().lower().rstrip(".") for o in q.options]
        tc = 0.95
        declared = str(q.metadata.get("declared_type", "")).lower()
        d_multi = bool(MULTI_HINTS.search(declared)) or "multi" in declared
        d_tf = bool(TF_HINTS.search(declared)) or ("true" in declared and "false" in declared)
        d_fill = "fill" in declared or "blank" in declared
        d_num = "numer" in declared or "calculat" in declared
        if q.assertion or (q.reason and "assertion" in plain.lower()) or ("assertion" in declared and (q.reason or q.options)):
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
            elif MULTI_HINTS.search(plain) or d_multi or len(set(qb.marked_options)) > 1 or _multi_answer(qb.answer_tokens):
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
        elif q.parts:
            # lettered parts / alternatives are answered in writing and marked by the teacher
            t = "long_answer"
            tc = 0.9
        elif TF_HINTS.search(plain) or hint == "true_false" or d_tf:
            t = "true_false"
        elif BLANK.search(plain) or hint == "fill_blank" or d_fill:
            t = "fill_blank"
            if not BLANK.search(plain):
                tc = 0.75
        elif not q.passage_id and not LONG_HINTS.search(plain) and len(plain) >= 8 and (
                d_num or hint == "numerical" or CALC_HINTS.search(plain)):
            t = "numerical"
            tc = 0.9 if (d_num or hint == "numerical") else 0.8
        elif q.passage_id and hint in (None, "case_based"):
            t = "case_based"
        elif has_assets and len(plain) < 200 and not q.parts:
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
            if qb.expected_tokens and not q.options and q.type in ("numerical", "short_answer", "long_answer", "fill_blank", "case_based", "image_based"):
                # Pattern B alone: "Expected answer: 5 A" is the answer for a written / numerical question
                q.answer = self._answer_from(q, qb.expected_tokens[-1], qb.expected_source)
                return
            if qb.emphasised_options and len(qb.emphasised_options) == 1 and q.options:
                i = qb.emphasised_options[0]
                a.option_ids = [q.options[i].id]
                a.status = "uncertain"
                a.raw = q.options[i].label
                a.note = "only formatting suggests this answer (highlight/bold); teacher must confirm"
            q.answer = a
            return
        q.answer = self._answer_from(q, qb.answer_tokens[-1], qb.answer_source)

    def _cross_check(self, qb: _QBuild, key_hit: tuple[str, str]) -> None:
        """Inline answer (Pattern A) and consolidated key (Pattern C) both exist: they must agree."""
        q = qb.q
        k = self._answer_from(q, key_hit[0], f"answer key ({key_hit[1]})")
        a = q.answer
        if k.status != "extracted" or a.status != "extracted":
            q.answer.note += f"; consolidated key ({key_hit[1]}) also lists: {to_plain(key_hit[0])[:60]}"
            return
        if q.type in ("numerical", "short_answer", "long_answer", "fill_blank", "case_based", "image_based"):
            n = lambda s: re.sub(r"[\s.]+", " ", to_plain(s).lower()).strip()  # noqa: E731
            ka, kb = n(" ".join(a.text)), n(" ".join(k.text))
            same = ka == kb or (kb and kb in ka) or (ka and ka in kb)
            if not same and q.type == "numerical":
                from ..generator import _final_number  # value after the last "=", e.g. "I = 12/4 = 3 A" -> 3
                va, vk = _final_number(" ".join(a.text)), _final_number(" ".join(k.text))
                same = va is not None and vk is not None and abs(va - vk) <= 1e-9 + 0.01 * abs(vk)
            if same:
                q.answer.note += f"; agrees with the consolidated key ({key_hit[1]})"
            else:
                q.answer.note += f"; consolidated key wording differs: {to_plain(key_hit[0])[:80]}"
                q.metadata["key_text_variant"] = to_plain(key_hit[0])
            return
        same = sorted(a.option_ids) == sorted(k.option_ids) and a.pairs == k.pairs
        if same:
            q.answer.note += f"; agrees with the consolidated key ({key_hit[1]})"
        else:
            q.answer.status = "uncertain"
            q.answer.note += f"; CONFLICT: the consolidated key ({key_hit[1]}) says {to_plain(key_hit[0])[:40]}"
            qb.issues.append(("key_conflict", "warning", "The inline answer and the consolidated answer key disagree; confirm the correct answer."))

    def _answer_from(self, q: Question, raw: str, source: str) -> Answer:
        a = Answer()
        a.raw = raw
        a.note = source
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
            # "A-2, B-1" or "1-c, 2-b": the first token names the left item, the second the right item
            pairs = re.findall(r"(?<![\w])(\d{1,2}|[A-Ha-h]|i{1,3}|iv|vi{0,3})\s*[-–→:=)]\s*\(?(\d{1,2}|[A-Ha-h]|[ivx]{1,4}|[p-sP-S])(?![\w])", rawp)
            if pairs:
                for l, rgt in pairs:
                    li = _any_index(l)
                    ri = _any_index(rgt)
                    if li is not None and ri is not None and li < len(q.match.left) and ri < len(q.match.right):
                        a.pairs[str(li)] = ri
                ok = len(a.pairs) == len(q.match.left) and len(set(a.pairs.values())) == len(a.pairs)
                a.status = "extracted" if ok else "uncertain"
                if not ok:
                    a.note += "; the pairs do not cover every item exactly once"
            else:
                a.status = "uncertain"
        else:
            # fill in the blank / numerical / short / long answer: model answer text
            a.text = [t.strip() for t in re.split(r"\s*/\s*|\s+or\s+", rawp) if t.strip()] if q.type == "fill_blank" else [rawp.strip()]
            a.status = "extracted"
        if q.metadata.get("key_ambiguous") and a.status == "extracted":
            a.status = "uncertain"
        return a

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
def _take_marks_tag(rich: str) -> tuple[str, Optional[tuple[float, str]]]:
    """Remove a leading or trailing marks tag from rich text -> (text, (marks, declared type))."""
    plain = to_plain(rich)
    for m in MARKS_TAG.finditer(plain):
        before, after = plain[: m.start()].strip(), plain[m.end():].strip()
        if before and after:
            continue  # "(2 m) long" in the middle of a sentence is not a marks tag
        tag_plain = m.group(0)
        # remove the tag from the rich text (tags such as <b> may wrap it)
        pat = r"\s*".join(re.escape(ch) for ch in re.sub(r"\s+", "", tag_plain))
        pat = pat.replace(r"\s*", r"(?:\s|<[^>]{0,40}>|&nbsp;)*")
        new = re.sub(pat, "", rich, count=1)
        new = re.sub(r"<(b|strong|i|em|u|span)>\s*</\1>", "", new).strip()
        return new, (float(m.group(1)), (m.group(2) or "").strip())
    return rich, None


def _norm_section(title: str) -> Optional[str]:
    m = SECTION_HEADING.match(title or "")
    return m.group(1).upper() if m else None


def _is_match_header(row: list[str]) -> bool:
    j = " ".join(row).lower()
    return bool(re.search(r"column|list|set|group|\bi\b|\bii\b", j))


def _strip_label(rich: str) -> str:
    return re.sub(r"^\s*\(?[A-Za-z0-9]{1,3}\)?[.)]\s+", "", rich).strip()


def _strip_part_label(rich: str, label: str) -> str:
    """Remove a leading "(b)" / "b)" part label from rich text, keeping (and then tidying) formatting tags."""
    m = re.match(rf"^((?:\s|<[a-z][^>]*>)*)\s*(?:\(\s*{re.escape(label)}\s*\)|{re.escape(label)}\))", rich, re.I)
    if not m:
        return rich
    out = (m.group(1) + rich[m.end():]).strip()
    return re.sub(r"<(b|strong|i|em|u|span)>\s*</\1>", "", out).strip()


def _strip_prefix_rich(rich: str, prefix_plain: str) -> str:
    """Remove the plain-text prefix `prefix_plain` (e.g. "16. ") from rich text, keeping tags.

    Only non-whitespace characters are counted: the plain text has its whitespace collapsed and stripped,
    while the rich text may keep it ("    <b>16.</b>   Discuss …")."""
    n = sum(1 for ch in prefix_plain if not ch.isspace())
    if n <= 0:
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
        if removed < n:
            if rich[i].isspace():
                i += 1
                continue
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
