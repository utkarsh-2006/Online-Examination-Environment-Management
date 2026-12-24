"""Validation and statistics over the unified exam model.

Run after import and again every time the teacher saves, so the review screen
always reflects the current state of the content.
"""
from __future__ import annotations

from collections import Counter
from typing import Optional

from .importers.figures import references
from .richtext import to_plain
from .schema import OBJECTIVE_TYPES, AssetAssociation, Exam, Question, Validation, ValidationIssue


# Extraction issues that mean the content itself may be wrong. Ticking "extraction warnings reviewed" does not clear
# them: the teacher must record a decision for the question (metadata["content_review"]):
#   {"status": "corrected"}  - the teacher fixed the content in the editor (re-checked: unreadable glyphs must be gone)
#   {"status": "override"}   - the teacher explicitly publishes the content exactly as extracted
CONTENT_REVIEW_CODES = {
    "equation_unreadable": "unreadable equation",
    "equation_check": "equation to check",
    "symbol_lost": "missing symbol",
}
REVIEW_STATUSES = ("corrected", "override")


def _question_texts(q: Question) -> list[str]:
    return [q.text, q.assertion, q.reason, *[p.text for p in q.parts], *[o.text for o in q.options]]


def still_garbled(q: Question) -> bool:
    """The fallback glyphs of an unreadable equation (∨, ¿, runs of one-letter fragments) are still in the text."""
    import re

    from .importers.segmenter import GARBLED_MATH  # local import: the importers package imports this module's peers

    return any(GARBLED_MATH.search(to_plain(re.sub(r"<table.*?</table>", " ", t or "", flags=re.S))) for t in _question_texts(q) if t)


def content_review_issues(q: Question) -> list[ValidationIssue]:
    """The review gate of one question, computed from its extraction issues and the teacher's recorded decision."""
    codes = [i for i in q.metadata.get("extraction_issues", []) if i.get("code") in CONTENT_REVIEW_CODES]
    if not codes:
        return []
    review = q.metadata.get("content_review") or {}
    status = review.get("status") if isinstance(review, dict) else None
    out: list[ValidationIssue] = []
    for i in codes:
        code, msg = i.get("code", ""), i.get("message", "")
        if status == "override":
            out.append(ValidationIssue(code=code, severity="info", message=f"{msg} — The teacher chose to publish this content "
                                                                           "exactly as extracted (override)."))
        elif status == "corrected" and code == "equation_unreadable" and still_garbled(q):
            out.append(ValidationIssue(code=code, severity="warning", blocking=True, message=(
                "Marked as corrected, but the text still contains unreadable equation symbols (such as ∨ or ¿). Correct the "
                "equation, or choose “Publish as extracted” to override. The examination cannot be generated until then.")))
        elif status == "corrected":
            out.append(ValidationIssue(code=code, severity="info", message=f"{msg} — Checked and corrected by the teacher."))
        else:
            out.append(ValidationIssue(code=code, severity="warning", blocking=True, message=(
                f"{msg} This question blocks generation: correct it and confirm “I have corrected this”, or choose "
                "“Publish as extracted” to override.")))
    return out


def blocking_questions(exam: Exam, questions: Optional[list] = None) -> list[Question]:
    """Questions whose content must be reviewed before a student paper may be generated (recomputed, never cached)."""
    return [q for q in (questions if questions is not None else exam.questions)
            if any(i.blocking for i in content_review_issues(q))]


def validate_question(q: Question) -> Validation:
    issues: list[ValidationIssue] = []
    reviewed = bool(q.metadata.get("reviewed"))
    issues.extend(content_review_issues(q))
    for i in q.metadata.get("extraction_issues", []):
        if i.get("code") in ("figure_missing", "image_unassigned") or i.get("code") in CONTENT_REVIEW_CODES:
            continue  # recomputed live below / in validate_exam; content-review codes are handled by the gate above
        sev = i.get("severity", "warning")
        if reviewed and sev != "error":
            sev = "info"
        issues.append(ValidationIssue(code=i.get("code", "extraction"), severity=sev, message=i.get("message", "")))

    def add(code: str, sev: str, msg: str) -> None:
        issues.append(ValidationIssue(code=code, severity=sev, message=msg))  # type: ignore[arg-type]

    text = to_plain(q.text)
    part_text = any(to_plain(p.text) for p in q.parts)
    all_assets = list(q.assets) + [a for p in q.parts for a in p.assets]
    if not text and not part_text and q.type != "assertion_reason" and not all_assets:
        add("empty_text", "error", "Question text is empty.")
    for p in q.parts:
        if not to_plain(p.text) and not p.assets:
            add("empty_part", "error", f"Part ({p.label or '?'}) is empty.")
    labels = [p.label for p in q.parts if p.label]
    if len(labels) != len(set(labels)):
        add("duplicate_part", "warning", "Two parts have the same label.")
    # a question (or part) that talks about a figure but shows no image: live check, clears once an image is attached
    for label, t, assets in [("", q.text, q.assets), *[(f"({p.label})", p.text, p.assets) for p in q.parts]]:
        refs = references(to_plain(t))
        if refs and not assets and not (label == "" and any(p.assets for p in q.parts)):
            add("figure_missing", "warning", f"{'Part ' + label if label else 'The question'} refers to figure {', '.join(refs)}, "
                                             "but no image is attached. Check 'Images to assign' or the source page.")
    if any((a.association and a.association.confidence == "medium" and a.association.method != "teacher") for a in all_assets) and not reviewed:
        add("image_layout_only", "info", "An image was placed by page layout only (no matching figure caption); check it is the right one.")
    if q.type == "assertion_reason" and not (q.assertion or text):
        add("empty_text", "error", "Assertion text is empty.")

    if q.type in ("mcq_single", "mcq_multi"):
        if len(q.options) < 2:
            add("too_few_options", "error", "A multiple-choice question needs at least two options.")
        empties = [o.label for o in q.options if not to_plain(o.text) and not o.translations]
        pictured = {a.caption for a in all_assets if a.caption}
        if empties and all(f"Option {lab}" in pictured for lab in empties):
            # the source prints these options as pictures: each is shown with the question, captioned "Option A", …
            add("picture_options", "warning", f"Option(s) {', '.join(empties)} are pictures, shown with the question and captioned "
                                              "by option; check their order against the source.")
        elif empties:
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
    if any(a.kind == "external_image" for a in all_assets):
        add("external_image", "warning", "An image is referenced but was not included in the upload.")
    if q.marks <= 0:
        add("marks", "warning", "Marks must be greater than zero.")

    status = "ok"
    if any(i.severity == "error" for i in issues):
        status = "error"
    elif any(i.severity == "warning" for i in issues):
        status = "needs_review"
    return Validation(status=status, issues=issues)  # type: ignore[arg-type]


def sync_associations(exam: Exam) -> None:
    """Keep each image's association record consistent with where it actually is (after teacher edits)."""
    for q in exam.questions:
        for p in [None, *q.parts]:
            for a in (p.assets if p is not None else q.assets):
                if a.association is None:
                    # images from structured sources (e.g. an HTML question bank) are inside their question's markup
                    a.association = AssetAssociation(confidence="high", method="document_structure",
                                                     evidence="the image is part of this question in the source markup")
                a.association.question_id = q.id
                a.association.part_id = p.id if p is not None else None
                a.association.target = (f"Q{q.number}" if q.number else "question") + (f"({p.label})" if p is not None and p.label else "")
                a.association.suggested_question_id = a.association.suggested_part_id = None
                a.association.suggested_target = ""
    qids = {q.id for q in exam.questions}
    for a in exam.unassigned_assets:
        if a.association is None:
            a.association = AssetAssociation(confidence="low", method="teacher", evidence="removed from a question")
        a.association.question_id = a.association.part_id = None
        a.association.target = ""
        if a.association.suggested_question_id not in qids:
            a.association.suggested_question_id = a.association.suggested_part_id = None
            a.association.suggested_target = ""


def part_marks_total(q) -> Optional[float]:
    """The marks a question with parts contributes to the paper: one alternative's marks when the student answers
    either (a) or (b) (the largest, if they differ), the sum when every part is answered. None when a part has no marks."""
    if not q.parts or any(p.marks is None for p in q.parts):
        return None
    marks = [float(p.marks) for p in q.parts]
    return max(marks) if q.part_mode == "alternatives" else sum(marks)


def sync_part_marks(exam: Exam) -> None:
    """A question made of parts carries the marks its parts give it, so OR alternatives are never counted twice."""
    for q in exam.questions:
        total = part_marks_total(q)
        if total is not None:
            q.marks = total


def section_marks(exam: Exam) -> list[dict]:
    """Each section's computed marks next to what its heading declares ("5 x 14 = 70 Marks")."""
    out = []
    for s in exam.sections:
        qs = [q for q in exam.questions if q.section_id == s.id]
        out.append({"id": s.id, "title": s.title, "questions": len(qs), "computed_marks": sum(q.marks for q in qs),
                    "declared_questions": s.declared_questions, "declared_marks": s.declared_total})
    return out


def validate_exam(exam: Exam) -> Exam:
    sec_ids = {s.id for s in exam.sections}
    sync_associations(exam)
    sync_part_marks(exam)
    waiting: dict[str, int] = {}
    for a in exam.unassigned_assets:
        if a.association and a.association.method != "teacher_excluded" and a.association.suggested_question_id:
            waiting[a.association.suggested_question_id] = waiting.get(a.association.suggested_question_id, 0) + 1
    for q in exam.questions:
        if q.section_id and q.section_id not in sec_ids:
            q.section_id = None
        q.validation = validate_question(q)
        if waiting.get(q.id):
            # the extraction-time message is replaced by a live one that disappears once the teacher decides
            q.validation.issues = [i for i in q.validation.issues if i.code != "image_unassigned"]
            q.validation.issues.append(ValidationIssue(code="image_unassigned", severity="warning",
                                                       message=f"{waiting[q.id]} image(s) found next to this question could not be matched "
                                                               "with confidence. Decide under 'Images to assign' at the top of the list."))
        else:
            q.validation.issues = [i for i in q.validation.issues if i.code != "image_unassigned"]
        sev = {i.severity for i in q.validation.issues}
        q.validation.status = "error" if "error" in sev else "needs_review" if "warning" in sev else "ok"  # type: ignore[assignment]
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
        "review_required": [q.number or str(i + 1) for i, q in enumerate(qs) if any(x.blocking for x in q.validation.issues)],
        "avg_confidence": round(sum(conf) / len(conf), 3) if conf else None,
        "low_confidence": sum(1 for c in conf if c < 0.7),
        "with_images": sum(1 for q in qs if q.assets or any(p.assets for p in q.parts)),
        "images": {
            "attached": sum(len(q.assets) + sum(len(p.assets) for p in q.parts) for q in qs),
            "unassigned": sum(1 for a in exam.unassigned_assets if not (a.association and a.association.method == "teacher_excluded")),
            "excluded": sum(1 for a in exam.unassigned_assets if a.association and a.association.method == "teacher_excluded"),
        },
        "with_translations": sum(1 for q in qs if q.translations),
        "passage_linked": sum(1 for q in qs if q.passage_id),
        "sections": len(exam.sections),
        "computed_total_marks": computed_total,
        "section_marks": section_marks(exam),
        "issue_counts": dict(issue_counts.most_common()),
    }
