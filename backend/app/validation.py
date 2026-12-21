"""Validation and statistics over the unified exam model.

Run after import and again every time the teacher saves, so the review screen
always reflects the current state of the content.
"""
from __future__ import annotations

from collections import Counter

from .richtext import to_plain
from .schema import OBJECTIVE_TYPES, Exam, Question, Validation, ValidationIssue


def validate_question(q: Question) -> Validation:
    issues: list[ValidationIssue] = []
    reviewed = bool(q.metadata.get("reviewed"))
    for i in q.metadata.get("extraction_issues", []):
        sev = i.get("severity", "warning")
        if reviewed and sev != "error":
            sev = "info"
        issues.append(ValidationIssue(code=i.get("code", "extraction"), severity=sev, message=i.get("message", "")))

    def add(code: str, sev: str, msg: str) -> None:
        issues.append(ValidationIssue(code=code, severity=sev, message=msg))  # type: ignore[arg-type]

    text = to_plain(q.text)
    if not text and q.type != "assertion_reason" and not q.assets:
        add("empty_text", "error", "Question text is empty.")
    if q.type == "assertion_reason" and not (q.assertion or text):
        add("empty_text", "error", "Assertion text is empty.")

    if q.type in ("mcq_single", "mcq_multi"):
        if len(q.options) < 2:
            add("too_few_options", "error", "A multiple-choice question needs at least two options.")
        empties = [o.label for o in q.options if not to_plain(o.text) and not o.translations]
        if empties:
            add("empty_option", "error", f"Option(s) {', '.join(empties)} are empty.")
        texts = [to_plain(o.text).lower() for o in q.options if to_plain(o.text)]
        if len(texts) != len(set(texts)):
            add("duplicate_options", "warning", "Two or more options have identical text.")
    if q.type == "match_following":
        m = q.match
        if (not m or not m.left or not m.right) and not q.options:
            add("match_incomplete", "error", "Matching lists are missing.")
    if q.type == "assertion_reason" and not q.options:
        add("ar_no_options", "error", "Assertion–reason question has no options to choose from.")
    if q.type == "unclassified":
        add("unclassified", "warning", "Question type could not be determined; choose the type.")
    if q.type == "true_false" and q.answer.option_ids and q.answer.option_ids[0] not in ("true", "false"):
        add("tf_answer", "error", "True/false answer must be True or False.")

    # answer key checks — the system never fills these in by itself
    objective = q.type in OBJECTIVE_TYPES
    st = q.answer.status
    has_answer = bool(q.answer.option_ids or q.answer.text or q.answer.pairs)
    if st == "uncertain":
        add("answer_uncertain", "warning", f"Answer is uncertain ({q.answer.note or 'unclear source'}). Confirm or correct it.")
    elif objective and (st == "missing" or not has_answer):
        add("answer_missing", "warning", "No answer key in the source. Set it, or the question will be marked manually.")
    if q.answer.option_ids and q.options:
        ids = {o.id for o in q.options}
        if any(i not in ids for i in q.answer.option_ids):
            add("answer_dangling", "error", "The answer points to an option that no longer exists.")
    if q.type == "mcq_single" and len(q.answer.option_ids) > 1:
        add("single_multi", "warning", "Single-choice question has more than one correct option; change the type to multiple-select?")

    if q.confidence < 0.7 and not reviewed:
        add("low_confidence", "warning", f"Extraction confidence is low ({q.confidence:.0%}).")
    if any(a.kind == "external_image" for a in q.assets):
        add("external_image", "warning", "An image is referenced but was not included in the upload.")
    if q.marks <= 0:
        add("marks", "warning", "Marks must be greater than zero.")

    status = "ok"
    if any(i.severity == "error" for i in issues):
        status = "error"
    elif any(i.severity == "warning" for i in issues):
        status = "needs_review"
    return Validation(status=status, issues=issues)  # type: ignore[arg-type]


def validate_exam(exam: Exam) -> Exam:
    sec_ids = {s.id for s in exam.sections}
    for q in exam.questions:
        if q.section_id and q.section_id not in sec_ids:
            q.section_id = None
        q.validation = validate_question(q)
    return exam


def exam_stats(exam: Exam) -> dict:
    qs = exam.questions
    by_type = Counter(q.type for q in qs)
    answers = Counter(q.answer.status for q in qs)
    objective = [q for q in qs if q.type in OBJECTIVE_TYPES]
    val = Counter(q.validation.status for q in qs)
    conf = [q.confidence for q in qs]
    issue_counts = Counter(i.code for q in qs for i in q.validation.issues if i.severity != "info")
    computed_total = sum(q.marks for q in qs)
    return {
        "total_questions": len(qs),
        "by_type": dict(by_type),
        "answers": {k: answers.get(k, 0) for k in ("extracted", "teacher_confirmed", "missing", "uncertain")},
        "objective_questions": len(objective),
        "objective_with_key": sum(1 for q in objective if q.answer.status in ("extracted", "teacher_confirmed") and (q.answer.option_ids or q.answer.text or q.answer.pairs)),
        "validation": {k: val.get(k, 0) for k in ("ok", "needs_review", "error")},
        "avg_confidence": round(sum(conf) / len(conf), 3) if conf else None,
        "low_confidence": sum(1 for c in conf if c < 0.7),
        "with_images": sum(1 for q in qs if q.assets),
        "with_translations": sum(1 for q in qs if q.translations),
        "passage_linked": sum(1 for q in qs if q.passage_id),
        "sections": len(exam.sections),
        "computed_total_marks": computed_total,
        "issue_counts": dict(issue_counts.most_common()),
    }
