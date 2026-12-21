"""Command-line check of the extraction pipeline (no server needed).

Usage:  .venv\\Scripts\\python.exe backend\\inspect_import.py <file> [<file> ...] [--show N] [--json out.json]
Prints the import report, statistics and the first N questions of each file.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from app import pipeline  # noqa: E402
from app.richtext import to_plain  # noqa: E402
from app.storage import load_exam  # noqa: E402
from app.validation import exam_stats  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("--show", type=int, default=6)
    ap.add_argument("--json")
    args = ap.parse_args()
    summary = []
    for f in args.files:
        p = Path(f)
        t0 = time.time()
        job = pipeline.submit(p.name, p.read_bytes())
        while job.status in ("queued", "running"):
            time.sleep(0.1)
        dt = time.time() - t0
        print("=" * 100)
        print(f"{p.name}  ->  {job.status}  ({dt:.2f}s)  format={job.format}")
        for s in job.stages:
            print(f"   [{s.status:7s}] {s.name}: {s.detail}")
        if job.status != "done":
            print("   ERROR:", job.error)
            summary.append({"file": p.name, "status": job.status, "error": job.error})
            continue
        exam = load_exam(job.exam_id)
        st = exam_stats(exam)
        rep = exam.import_report
        print(f"   title={exam.title!r} subject={exam.subject!r} duration={exam.duration_minutes} total_marks={exam.total_marks} langs={exam.languages}")
        print(f"   strategy: {rep.strategy}")
        print(f"   stats: {json.dumps({k: st[k] for k in ('total_questions', 'by_type', 'answers', 'validation', 'avg_confidence', 'with_images', 'with_translations', 'sections')}, ensure_ascii=False)}")
        for w in rep.warnings[:12]:
            print("   warn:", w)
        for u in rep.unrecognised[:8]:
            print("   unrecognised:", u)
        secs = {s.id: s.title for s in exam.sections}
        for q in exam.questions[: args.show]:
            ans = q.answer
            labels = [o.label for o in q.options if o.id in ans.option_ids] or ans.option_ids or ans.text or ans.pairs
            print(f"   - Q{q.number} [{q.type}] conf={q.confidence} marks={q.marks} sec={secs.get(q.section_id, '-')[:40]!r} page={q.source.page} loc={q.source.locator}")
            print(f"       text: {to_plain(q.text)[:150]}")
            if q.translations:
                print(f"       langs: {', '.join(f'{k}: {to_plain(v)[:60]}' for k, v in q.translations.items())}")
            if q.assertion:
                print(f"       A: {q.assertion[:80]} | R: {to_plain(q.reason)[:80]}")
            for o in q.options:
                tr = f"  [{'/'.join(to_plain(v)[:25] for v in o.translations.values())}]" if o.translations else ""
                print(f"       ({o.label}) {to_plain(o.text)[:80]}{tr}")
            if q.match:
                print(f"       match L={[to_plain(x)[:25] for x in q.match.left]} R={[to_plain(x)[:25] for x in q.match.right]}")
            if q.assets:
                print(f"       assets: {[(a.kind, a.url[:50]) for a in q.assets]}")
            print(f"       answer: {ans.status} -> {labels}  ({ans.note[:90]})")
            issues = [f"{i.severity}:{i.code}" for i in q.validation.issues]
            if issues:
                print(f"       validation: {q.validation.status} {issues}")
        summary.append({"file": p.name, "status": "done", "exam_id": exam.id, "time_s": round(dt, 2), "stats": st,
                        "strategy": rep.strategy, "warnings": rep.warnings})
    if args.json:
        Path(args.json).write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
