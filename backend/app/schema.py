"""Unified examination data model.

Every importer (HTML, PDF, DOCX, Markdown) produces these structures, and the
editor, validator and exam generator only ever see these structures. There is
exactly one rendering system for all source formats.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal, Optional
from uuid import uuid4

from pydantic import BaseModel, Field

QuestionType = Literal[
    "mcq_single",
    "mcq_multi",
    "true_false",
    "fill_blank",
    "numerical",
    "short_answer",
    "long_answer",
    "match_following",
    "assertion_reason",
    "image_based",
    "case_based",
    "unclassified",
]

QUESTION_TYPES: list[str] = list(QuestionType.__args__)  # type: ignore[attr-defined]

# Types that can be scored automatically when an answer key is present.
OBJECTIVE_TYPES = {"mcq_single", "mcq_multi", "true_false", "assertion_reason", "match_following", "fill_blank", "numerical"}

# Where the answer key came from. The system never fabricates an answer:
#   extracted          - read directly from the source document
#   teacher_confirmed  - set or confirmed by the teacher in the editor
#   missing            - the source has no answer for this question
#   uncertain          - something answer-like was found but could not be trusted
AnswerStatus = Literal["extracted", "teacher_confirmed", "missing", "uncertain"]

ValidationStatus = Literal["ok", "needs_review", "error"]


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:10]}"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Option(BaseModel):
    id: str = Field(default_factory=lambda: new_id("opt"))
    label: str = ""  # label as printed in the source, e.g. "a", "B", "iii"
    text: str = ""  # sanitized rich text (limited HTML)
    translations: dict[str, str] = Field(default_factory=dict)  # lang -> text


class Answer(BaseModel):
    status: AnswerStatus = "missing"
    # For choice questions: list of option ids. For true/false: ["true"] / ["false"].
    option_ids: list[str] = Field(default_factory=list)
    # For fill-in-the-blank / short answer: accepted text answers / model answer.
    text: list[str] = Field(default_factory=list)
    # For match-the-following without code options: left index -> right index.
    pairs: dict[str, int] = Field(default_factory=dict)
    raw: str = ""  # the raw answer token found in the source (e.g. "(b)", "2")
    note: str = ""  # how it was derived


class MatchSpec(BaseModel):
    left: list[str] = Field(default_factory=list)
    right: list[str] = Field(default_factory=list)
    left_translations: dict[str, list[str]] = Field(default_factory=dict)
    right_translations: dict[str, list[str]] = Field(default_factory=dict)


class Asset(BaseModel):
    id: str = Field(default_factory=lambda: new_id("img"))
    kind: Literal["image", "external_image"] = "image"
    url: str = ""  # served URL for extracted assets, original reference for external ones
    caption: str = ""
    page: Optional[int] = None
    width: Optional[int] = None
    height: Optional[int] = None


class SourceRef(BaseModel):
    document: str = ""
    format: str = ""
    page: Optional[int] = None
    locator: str = ""  # e.g. "bank Q3 #12", "paragraph 41", "line 88"
    excerpt: str = ""  # short raw excerpt from the source, for traceability


class ValidationIssue(BaseModel):
    code: str
    severity: Literal["info", "warning", "error"] = "warning"
    message: str


class Validation(BaseModel):
    status: ValidationStatus = "ok"
    issues: list[ValidationIssue] = Field(default_factory=list)


class Question(BaseModel):
    id: str = Field(default_factory=lambda: new_id("q"))
    number: str = ""  # number as printed in the source
    type: QuestionType = "unclassified"
    text: str = ""  # sanitized rich text
    translations: dict[str, str] = Field(default_factory=dict)
    options: list[Option] = Field(default_factory=list)
    answer: Answer = Field(default_factory=Answer)
    match: Optional[MatchSpec] = None
    assertion: str = ""
    reason: str = ""
    passage_id: Optional[str] = None
    marks: float = 1.0
    negative_marks: Optional[float] = None
    section_id: Optional[str] = None
    assets: list[Asset] = Field(default_factory=list)
    explanation: str = ""
    source: SourceRef = Field(default_factory=SourceRef)
    confidence: float = 1.0
    type_confidence: float = 1.0
    validation: Validation = Field(default_factory=Validation)
    metadata: dict[str, Any] = Field(default_factory=dict)


class Section(BaseModel):
    id: str = Field(default_factory=lambda: new_id("sec"))
    title: str = ""
    instructions: str = ""
    marks_per_question: Optional[float] = None


class Passage(BaseModel):
    id: str = Field(default_factory=lambda: new_id("psg"))
    title: str = ""
    text: str = ""
    assets: list[Asset] = Field(default_factory=list)


class ExamMetadata(BaseModel):
    """Document information that is not a question (paper header, form fields)."""

    subtitle: str = ""  # e.g. "Practice Assessment", "Half-yearly examination 2024"
    fields: dict[str, str] = Field(default_factory=dict)  # other "Label: value" header lines (paper code, date, ...)
    candidate_fields: list[str] = Field(default_factory=list)  # blanks for the candidate, e.g. "Candidate name"
    header_lines: list[str] = Field(default_factory=list)  # other header text that is not an instruction


class TeacherMaterial(BaseModel):
    """Teacher-only content found in the source. Never part of a generated student paper."""

    kind: Literal["answer_key", "marking_note", "teacher_note"] = "teacher_note"
    title: str = ""
    text: str = ""  # sanitized rich text
    locator: str = ""


class NegativeMarking(BaseModel):
    enabled: bool = False
    per_wrong: float = 0.25  # marks deducted per wrong objective answer


class ExamSettings(BaseModel):
    shuffle_questions: bool = False
    shuffle_options: bool = False
    question_limit: Optional[int] = None  # pick N questions (randomly if shuffle) from included sections
    included_sections: list[str] = Field(default_factory=list)  # empty = all
    negative_marking: NegativeMarking = Field(default_factory=NegativeMarking)
    show_results_to_student: bool = True
    default_language: str = "en"
    allow_language_switch: bool = True


class ExtractionStage(BaseModel):
    name: str
    status: Literal["pending", "running", "done", "failed", "skipped"] = "pending"
    detail: str = ""
    started_at: Optional[str] = None
    finished_at: Optional[str] = None


class ImportReport(BaseModel):
    filename: str
    format: str
    size_bytes: int
    importer: str = ""
    strategy: str = ""  # which extraction strategy succeeded
    pages: Optional[int] = None
    ocr_used: bool = False
    ocr_engine: str = ""
    ocr_pages: int = 0
    stages: list[ExtractionStage] = Field(default_factory=list)
    # how every source block was classified (institution, instructions, section heading, question, ...)
    content_counts: dict[str, int] = Field(default_factory=dict)
    content_map: list[dict[str, Any]] = Field(default_factory=list)
    processing: dict[str, Any] = Field(default_factory=dict)  # duration, peak memory, pages
    warnings: list[str] = Field(default_factory=list)
    unrecognised: list[str] = Field(default_factory=list)  # content that could not be placed
    stats: dict[str, Any] = Field(default_factory=dict)
    started_at: str = Field(default_factory=now_iso)
    finished_at: Optional[str] = None


class Exam(BaseModel):
    id: str = Field(default_factory=lambda: new_id("exam"))
    title: str = "Untitled examination"
    institution: str = ""
    subject: str = ""
    academic_level: str = ""  # class / grade / standard / semester
    instructions: str = ""
    duration_minutes: int = 60
    total_marks: Optional[float] = None  # teacher-declared; computed total is derived
    languages: list[str] = Field(default_factory=lambda: ["en"])
    metadata: ExamMetadata = Field(default_factory=ExamMetadata)
    sections: list[Section] = Field(default_factory=list)
    passages: list[Passage] = Field(default_factory=list)
    questions: list[Question] = Field(default_factory=list)
    # teacher-only material from the source (answer-key tables, marking notes); never sent to students
    teacher_material: list[TeacherMaterial] = Field(default_factory=list)
    settings: ExamSettings = Field(default_factory=ExamSettings)
    import_report: Optional[ImportReport] = None
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)
    status: Literal["draft", "generated"] = "draft"


class ImportResult(BaseModel):
    """What a format-specific importer hands to the common pipeline."""

    title: str = ""
    institution: str = ""
    subject: str = ""
    academic_level: str = ""
    instructions: str = ""
    duration_minutes: Optional[int] = None
    total_marks: Optional[float] = None
    languages: list[str] = Field(default_factory=lambda: ["en"])
    metadata: ExamMetadata = Field(default_factory=ExamMetadata)
    sections: list[Section] = Field(default_factory=list)
    passages: list[Passage] = Field(default_factory=list)
    questions: list[Question] = Field(default_factory=list)
    teacher_material: list[TeacherMaterial] = Field(default_factory=list)
    content_counts: dict[str, int] = Field(default_factory=dict)
    content_map: list[dict[str, Any]] = Field(default_factory=list)
    strategy: str = ""
    pages: Optional[int] = None
    ocr_used: bool = False
    ocr_engine: str = ""
    ocr_pages: int = 0
    warnings: list[str] = Field(default_factory=list)
    unrecognised: list[str] = Field(default_factory=list)
