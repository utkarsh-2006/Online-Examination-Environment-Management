"""Extraction audit for real sample papers (no server needed).

Usage:  .venv\\Scripts\\python.exe backend\\audit_samples.py <out.txt> <file> [<file> ...]

Runs each file through the real pipeline (pipeline.submit), then writes a UTF-8
report with: metadata, instructions, sections, every question (type, marks,
options, match lists, answer + where it came from), report warnings, and the
student-facing payload check (no answers / teacher material in the paper).
A JSON summary is written next to the text report.
"""
from __future__ import annotations

import json
import re
import sys
import time
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from app import pipeline  # noqa: E402
from app.generator import generate  # noqa: E402
from app.richtext import to_plain  # noqa: E402
from app.storage import load_exam  # noqa: E402
from app.validation import exam_stats  # noqa: E402


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", s or "")).strip().lower()


def strings(o):
    if isinstance(o, str):
        yield to_plain(o) if "<" in o else o
    elif isinstance(o, dict):
        for v in o.values():
            yield from strings(v)
    elif isinstance(o, list):
        for v in o:
            yield from strings(v)


def answer_view(q) -> str:
    a = q.answer
    if a.option_ids:
        labels = [o.label for o in q.options if o.id in a.option_ids] or a.option_ids
        return ",".join(labels)
    if a.pairs:
        return ", ".join(f"{int(k) + 1}->{chr(97 + v)}" for k, v in sorted(a.pairs.items(), key=lambda x: int(x[0])))
    if a.text:
        return " | ".join(a.text)[:120]
    return "-"


def main() -> None:
    out = Path(sys.argv[1])
    files = [Path(f) for f in sys.argv[2:]]
    lines: list[str] = []
    summary = []
    w = lines.append
    for p in files:
        t0 = time.time()
        job = pipeline.submit(p.name, p.read_bytes())
        while job.status in ("queued", "running"):
            time.sleep(0.05)
        dt = time.time() - t0
        w("=" * 110)
        w(f"FILE {p.name}  status={job.status}  time={dt:.2f}s  format={job.format}  size={p.stat().st_size}")
        for s in job.stages:
            w(f"   [{s.status}] {s.name}: {s.detail}")
        if job.status != "done":
            w(f"   ERROR: {job.error}")
            summary.append({"file": p.name, "status": job.status, "error": job.error})
            continue
        ex = load_exam(job.exam_id)
        st = exam_stats(ex)
        w(f"   exam_id={ex.id}  metrics={job.metrics}")
        w(f"   institution={ex.institution!r} title={ex.title!r}")
        w(f"   subject={ex.subject!r} level={ex.academic_level!r} duration={ex.duration_minutes} total_marks={ex.total_marks} langs={ex.languages}")
        w(f"   metadata={json.dumps(ex.metadata.model_dump(), ensure_ascii=False)}")
        w(f"   instructions={ex.instructions!r}")
        w(f"   sections={[(s.title, s.instructions) for s in ex.sections]}")
        w(f"   content_counts={ex.import_report.content_counts}")
        for m in ex.teacher_material:
            w(f"   teacher_material[{m.kind}] {m.title[:60]!r}: {to_plain(m.text)[:110]!r}")
        w(f"   by_type={st['by_type']}  answers={st['answers']}  validation={st['validation']}")
        marks_sum = sum(q.marks for q in ex.questions)
        w(f"   questions={len(ex.questions)}  sum_of_marks={marks_sum}")
        for wn in ex.import_report.warnings:
            w(f"   warn: {wn}")
        for u in ex.import_report.unrecognised:
            w(f"   unrecognised: {u}")
        secs = {s.id: s.title for s in ex.sections}
        for q in ex.questions:
            w(f"   Q{q.number} [{q.type}] marks={q.marks} conf={q.confidence} sec={secs.get(q.section_id, '-')[:30]!r} "
              f"declared={q.metadata.get('declared_type', '')!r} resp_lines={q.metadata.get('response_lines', 0)}")
            w(f"       text: {to_plain(q.text)[:200]}")
            if q.assertion:
                w(f"       A: {to_plain(q.assertion)[:100]} | R: {to_plain(q.reason)[:100]}")
            for o in q.options:
                w(f"       ({o.label}) {to_plain(o.text)[:90]}")
            if q.match:
                w(f"       match L={[to_plain(x)[:30] for x in q.match.left]} R={[to_plain(x)[:30] for x in q.match.right]}")
            w(f"       answer[{q.answer.status}]: {answer_view(q)}   <- {q.answer.note[:110]}")
            if q.explanation:
                w(f"       explanation: {to_plain(q.explanation)[:120]}")
            issues = [f"{i.severity}:{i.code}" for i in q.validation.issues]
            if issues:
                w(f"       validation: {q.validation.status} {issues}")
        # student payload check
        leak = []
        try:
            paper = generate(ex)
            raw_payload = json.dumps(paper, ensure_ascii=False)
            payload = norm(" ".join(strings(paper)))  # every string value sent to the student
            # 1. structural: no answer / teacher fields anywhere in the student payload
            for key in ("answer", "option_ids", "pairs", "explanation", "model_answer", "teacher_material", "candidate_fields",
                        "expected_answer", "raw", "key"):
                if f'"{key}":' in raw_payload:
                    leak.append(f"field '{key}'")
            # 2. content: teacher-only text must not appear unless it is also candidate-visible text of the paper
            visible = norm(" ".join([paper["title"], paper["subject"], paper["instructions"]]
                                    + [s["title"] + " " + s.get("instructions", "") for s in paper["sections"]]
                                    + [to_plain(p.get("text", "")) for p in paper["passages"]]
                                    + [" ".join([to_plain(q["text"]), to_plain(q["assertion"]), to_plain(q["reason"])]
                                                + [to_plain(o["text"]) for o in q["options"]]
                                                + ([to_plain(x) for x in q["match"]["left"] + q["match"]["right"]] if q["match"] else []))
                                       for q in paper["questions"]]))
            secret: list[tuple[str, str]] = []
            for m in ex.teacher_material:
                for frag in re.split(r"(?<=[.;:])\s+|<br>|</td>|</tr>", m.text):
                    secret.append((f"teacher material ({m.kind})", to_plain(frag)))
            for q in ex.questions:
                secret += [(f"Q{q.number} answer", t) for t in q.answer.text] + [(f"Q{q.number} raw key", q.answer.raw),
                                                                                  (f"Q{q.number} explanation", to_plain(q.explanation))]
            for where, s in secret:
                s = norm(s)
                if len(s) >= 4 and s in payload and s not in visible:
                    leak.append(f"{where}: '{s[:40]}'")
            w(f"   student paper {paper['paper_id']}: {len(paper['questions'])} questions, total {paper['total_marks']} marks; "
              f"instructions={'yes' if paper['instructions'] else 'no'}; teacher material in student payload: {leak or 'none'}")
        except Exception as e:  # report, do not hide
            w(f"   student paper generation FAILED: {type(e).__name__}: {e}")
        summary.append({"file": p.name, "status": "done", "exam_id": ex.id, "time_s": round(dt, 2), "questions": len(ex.questions),
                        "title": ex.title, "subject": ex.subject, "duration": ex.duration_minutes, "total_marks": ex.total_marks,
                        "sum_marks": marks_sum, "by_type": st["by_type"], "answers": st["answers"], "leaks": leak})
    out.write_text("\n".join(lines), encoding="utf-8")
    out.with_suffix(".json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
