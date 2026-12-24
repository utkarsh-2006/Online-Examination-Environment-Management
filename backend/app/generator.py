"""Examination generation and evaluation.

`generate()` freezes a reviewed draft into a student paper: question selection,
randomisation and option shuffling are applied, and the answer key is stored
separately so it never reaches the student's browser. `grade()` scores a
submission server-side: objective questions with a trusted key are scored
automatically; everything else is recorded for teacher evaluation.
"""
from __future__ import annotations

import random
import re
import unicodedata

from .richtext import to_plain
from .schema import OBJECTIVE_TYPES, Exam, new_id, now_iso
from .storage import ATTEMPTS, GENERATED, load_json, save_json

TRUSTED = ("extracted", "teacher_confirmed")


class ReviewRequiredError(ValueError):
    """Generation refused: questions in the selection may carry corrupted content the teacher has not reviewed."""

    def __init__(self, numbers: list[str]):
        self.numbers = numbers
        super().__init__(
            f"The examination cannot be generated yet: question(s) {', '.join(numbers)} contain equations or symbols that "
            "may not have been extracted correctly. Open each one in the review editor, correct it and confirm, or "
            "explicitly choose “Publish as extracted”. You can also leave their section out of the examination.")


def generate(exam: Exam) -> dict:
    from .validation import blocking_questions  # local import: validation imports the importers package

    s = exam.settings
    seed = random.randrange(1 << 30)
    rng = random.Random(seed)
    pool = [q for q in exam.questions if not s.included_sections or q.section_id in s.included_sections]
    excluded = [q for q in pool if q.validation.status == "error"]
    pool = [q for q in pool if q.validation.status != "error"]
    # the gate is recomputed from the content and the teacher's decisions, never taken from a stored status, and covers
    # every question that could be drawn (before any random selection), so the result never depends on luck
    blocked = blocking_questions(exam, pool)
    if blocked:
        raise ReviewRequiredError([q.number or str(exam.questions.index(q) + 1) for q in blocked])
    if s.shuffle_questions:
        rng.shuffle(pool)
    if s.question_limit and s.question_limit < len(pool):
        pool = pool[: s.question_limit]
        if not s.shuffle_questions:
            pass
    if not pool:
        raise ValueError("No valid questions are selected for the examination." + (f" {len(excluded)} question(s) were excluded because of validation errors." if excluded else ""))
    # keep section grouping when not shuffling
    if not s.shuffle_questions:
        order = {q.id: i for i, q in enumerate(exam.questions)}
        pool.sort(key=lambda q: order[q.id])

    paper_id = new_id("paper")
    questions, key = [], {}
    for n, q in enumerate(pool, start=1):
        opts = [o.model_dump() for o in q.options]
        if s.shuffle_options and q.type in ("mcq_single", "mcq_multi") and len(opts) > 1:
            rng.shuffle(opts)
        right = None
        if q.match:
            right = list(range(len(q.match.right)))
            if s.shuffle_options:
                rng.shuffle(right)
        questions.append({
            "id": q.id, "seq": n, "number": q.number, "type": q.type, "text": q.text, "translations": q.translations,
            "options": [{"id": o["id"], "text": o["text"], "translations": o["translations"]} for o in opts],
            "match": ({"left": q.match.left, "right": [q.match.right[i] for i in right], "right_index": right,
                       "left_translations": q.match.left_translations,
                       "right_translations": {k: [v[i] for i in right if i < len(v)] for k, v in q.match.right_translations.items()}}
                      if q.match else None),
            "assertion": q.assertion, "reason": q.reason, "passage_id": q.passage_id, "marks": q.marks,
            "section_id": q.section_id, "assets": [_public_asset(a) for a in q.assets],
            # lettered parts with their own figures; "alternatives" = the student answers one of them
            "parts": [{"id": p.id, "label": p.label, "text": p.text, "marks": p.marks, "assets": [_public_asset(a) for a in p.assets]}
                      for p in q.parts],
            "part_mode": q.part_mode,
            "source": {"document": q.source.document, "format": q.source.format, "page": q.source.page, "locator": q.source.locator},
            "auto_gradable": q.type in OBJECTIVE_TYPES and q.answer.status in TRUSTED and bool(q.answer.option_ids or q.answer.text or q.answer.pairs),
        })
        key[q.id] = {"type": q.type, "marks": q.marks, "answer": q.answer.model_dump(), "explanation": q.explanation,
                     "options": {o.id: o.label for o in q.options}}
    used_secs = {q.section_id for q in pool}
    used_psg = {q.passage_id for q in pool}
    paper = {
        # candidate-facing header only: teacher_material, metadata.candidate_fields and answers are never copied here
        "paper_id": paper_id, "exam_id": exam.id, "title": exam.title, "subject": exam.subject, "instructions": exam.instructions,
        "institution": exam.institution, "academic_level": exam.academic_level,
        "duration_minutes": exam.duration_minutes, "languages": exam.languages,
        "default_language": s.default_language, "allow_language_switch": s.allow_language_switch,
        "total_marks": sum(q["marks"] for q in questions),
        "declared_total_marks": exam.total_marks,
        "negative_marking": s.negative_marking.model_dump(),
        "sections": [sec.model_dump() for sec in exam.sections if sec.id in used_secs],
        "passages": [{**p.model_dump(exclude={"assets"}), "assets": [_public_asset(a) for a in p.assets]} for p in exam.passages if p.id in used_psg],
        "questions": questions, "generated_at": now_iso(), "seed": seed,
        "source_document": exam.import_report.filename if exam.import_report else "",
        "source_format": exam.import_report.format if exam.import_report else "",
        "excluded_invalid": len(excluded),
        "show_results": s.show_results_to_student,
    }
    save_json(GENERATED, paper_id, {"paper": paper, "key": key})
    return paper


def _public_asset(a) -> dict:
    """What a student paper needs of an image: no source positions, page previews or association notes."""
    return {"id": a.id, "kind": a.kind, "url": a.url, "caption": a.caption, "width": a.width, "height": a.height}


def _norm(t: str) -> str:
    t = unicodedata.normalize("NFKC", to_plain(t)).lower()
    t = re.sub(r"[\s\u200b]+", " ", t)
    return re.sub(r"[^\w\s+\-−.]", "", t).strip(" .")


_NUM = re.compile(r"[-+−]?\d+(?:[.,]\d+)?(?:\s*[x×]\s*10\s*\^?\s*[-+−]?\d+|[eE][-+]?\d+)?")


def _number(t: str):
    """First number in a response such as '3 A', '3.0A', '2.5 x 10^-3'."""
    s = unicodedata.normalize("NFKC", to_plain(str(t or "")))
    m = _NUM.search(s)
    if not m:
        return None
    tok = m.group(0).replace("−", "-").replace(",", ".").replace(" ", "")
    e = re.search(r"[x×]10\^?([-+]?\d+)$", tok)
    try:
        if e:
            return float(tok[: e.start()]) * 10 ** int(e.group(1))
        return float(tok)
    except ValueError:
        return None


def _final_number(key_text: str):
    """The final value of a key such as 'I = V/R = 12/4 = 3 A' (the part after the last '=')."""
    s = unicodedata.normalize("NFKC", to_plain(str(key_text or "")))
    return _number(s.rsplit("=", 1)[-1])


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= max(1e-9, 0.01 * abs(b))


def grade(paper_id: str, responses: dict, started_at: str | None = None, time_taken_s: int | None = None) -> dict:
    stored = load_json(GENERATED, paper_id)
    if stored is None:
        raise KeyError(paper_id)
    paper, key = stored["paper"], stored["key"]
    neg = paper["negative_marking"]
    score = 0.0
    auto_max = 0.0
    pending_max = 0.0
    details = []
    counts = {"correct": 0, "incorrect": 0, "partial": 0, "unanswered": 0, "pending_manual": 0}
    for q in paper["questions"]:
        k = key[q["id"]]
        ans = k["answer"]
        resp = responses.get(q["id"])
        marks = float(q["marks"])
        d = {"id": q["id"], "seq": q["seq"], "type": q["type"], "marks": marks, "response": resp, "awarded": 0.0,
             "source": q["source"]}
        answered = resp not in (None, "", [], {}) and not (isinstance(resp, dict) and not any(v not in (None, "") for v in resp.values()))
        if not q["auto_gradable"]:
            d["status"] = "pending_manual" if answered else "unanswered"
            d["reason"] = ("no trusted answer key (" + ans["status"] + ")") if q["type"] in OBJECTIVE_TYPES else "subjective answer"
            pending_max += marks
            counts[d["status"]] += 1
            if ans.get("text"):
                d["model_answer"] = ans["text"]
            details.append(d)
            continue
        auto_max += marks
        if not answered:
            d["status"] = "unanswered"
            counts["unanswered"] += 1
            d["correct"] = _correct_view(q, k)
            details.append(d)
            continue
        t = q["type"]
        status = "incorrect"
        if t in ("mcq_single", "mcq_multi", "assertion_reason") or (t == "match_following" and q["options"]):
            chosen = set(resp if isinstance(resp, list) else [resp])
            status = "correct" if chosen == set(ans["option_ids"]) else "incorrect"
        elif t == "true_false":
            status = "correct" if str(resp).lower() == ans["option_ids"][0] else "incorrect"
        elif t == "match_following":
            pairs = ans.get("pairs") or {}
            right_index = q["match"]["right_index"]  # shown position -> original index
            got = 0
            for li, orig_r in pairs.items():
                shown = resp.get(li) if isinstance(resp, dict) else None
                if shown not in (None, "") and right_index[int(shown)] == orig_r:
                    got += 1
            frac = got / max(1, len(pairs))
            status = "correct" if frac == 1 else "partial" if frac > 0 else "incorrect"
            d["awarded"] = round(marks * frac, 2)
        elif t == "fill_blank":
            accepted = [_norm(a) for a in ans.get("text", [])]
            if _norm(str(resp)) in accepted:
                status = "correct"
            else:
                status = "pending_manual"
                d["reason"] = "did not match the key exactly; teacher to check"
                d["model_answer"] = ans.get("text")
        elif t == "numerical":
            final = resp.get("answer", "") if isinstance(resp, dict) else str(resp)
            got, want = _number(final), [n for n in (_final_number(a) for a in ans.get("text", [])) if n is not None]
            if got is not None and any(_close(got, w) for w in want):
                status = "correct"
            else:
                # a different value may still earn method marks: never auto-fail a worked answer
                status = "pending_manual"
                d["reason"] = "final value does not match the key; teacher to check the working" if got is not None else "no numeric value found; teacher to check"
                d["model_answer"] = ans.get("text")
        if status == "correct":
            d["awarded"] = marks
        elif status == "incorrect" and neg.get("enabled"):
            d["awarded"] = -round(float(neg.get("per_wrong", 0)) * marks, 2)
        if status == "pending_manual":
            auto_max -= marks
            pending_max += marks
        d["status"] = status
        counts[status] += 1
        d["correct"] = _correct_view(q, k)
        score += d["awarded"]
        details.append(d)
    attempt_id = new_id("att")
    result = {
        "attempt_id": attempt_id, "paper_id": paper_id, "exam_id": paper["exam_id"], "submitted_at": now_iso(),
        "started_at": started_at, "time_taken_s": time_taken_s,
        "score": round(score, 2), "auto_max": auto_max, "pending_max": pending_max, "total_marks": paper["total_marks"],
        "counts": counts, "details": details, "responses": responses,
    }
    save_json(ATTEMPTS, attempt_id, result)
    if not paper.get("show_results", True):
        return {k: v for k, v in result.items() if k not in ("details",)}
    return result


def _correct_view(q: dict, k: dict):
    a = k["answer"]
    if q["type"] == "true_false":
        return a["option_ids"]
    if q["type"] == "match_following" and not q["options"]:
        return a.get("pairs")
    if q["type"] in ("fill_blank", "numerical"):
        return a.get("text")
    return a.get("option_ids")
