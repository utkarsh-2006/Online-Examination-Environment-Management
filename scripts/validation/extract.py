"""Run one PDF through the real pipeline and dump everything the teacher would review, plus time / memory.

usage: python scripts/validation/extract.py <pdf> <out.txt>
"""
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
os.environ.setdefault("EXAMFORGE_DATA", tempfile.mkdtemp(prefix="val-"))
sys.path.insert(0, str(ROOT / "backend"))

import psutil  # noqa: E402

from app import generator, pipeline  # noqa: E402
from app.richtext import to_plain  # noqa: E402
from app.storage import load_exam  # noqa: E402
from app.validation import exam_stats  # noqa: E402

src, out = Path(sys.argv[1]), Path(sys.argv[2])
proc = psutil.Process()
peak = {"rss": proc.memory_info().rss, "cpu": 0.0}
stop = False


def sampler():
    while not stop:
        peak["rss"] = max(peak["rss"], proc.memory_info().rss)
        time.sleep(0.02)


rss0 = proc.memory_info().rss
cpu0 = proc.cpu_times()
th = threading.Thread(target=sampler, daemon=True)
th.start()
t0 = time.perf_counter()
job = pipeline.submit(src.name, src.read_bytes())
while job.status in ("queued", "running"):
    time.sleep(0.02)
elapsed = time.perf_counter() - t0
stop = True
th.join()
cpu1 = proc.cpu_times()
L = [f"FILE {src.name}  status={job.status} error={job.error}",
     f"time_s={elapsed:.2f} cpu_s={(cpu1.user - cpu0.user) + (cpu1.system - cpu0.system):.2f} "
     f"rss_start_mb={rss0 / 2**20:.0f} rss_peak_mb={peak['rss'] / 2**20:.0f} delta_mb={(peak['rss'] - rss0) / 2**20:.0f}"]
if job.status != "done":
    out.write_text("\n".join(L), encoding="utf-8")
    sys.exit(1)
ex = load_exam(job.exam_id)
st = exam_stats(ex)
rep = ex.import_report
L += [f"exam_id={ex.id}", f"title={ex.title!r}", f"subject={ex.subject!r} level={ex.academic_level!r} institution={ex.institution!r}",
      f"duration={ex.duration_minutes} declared_total={ex.total_marks} computed_total={st['computed_total_marks']}",
      f"fields={ex.metadata.fields} candidate={ex.metadata.candidate_fields} subtitle={ex.metadata.subtitle!r}",
      f"instructions={to_plain(ex.instructions)[:1500]!r}",
      f"header_lines={ex.metadata.header_lines}",
      f"ocr_used={rep.ocr_used} ocr_pages={rep.ocr_pages} pages={rep.pages} strategy={rep.strategy}",
      "WARNINGS:"] + [f"  - {w}" for w in rep.warnings] + ["UNRECOGNISED:"] + [f"  - {u}" for u in rep.unrecognised]
L.append("SECTIONS:")
for s in st["section_marks"]:
    L.append(f"  {s['title']!r} q={s['questions']} computed={s['computed_marks']} declared_q={s['declared_questions']} declared={s['declared_marks']}")
for s in ex.sections:
    if s.instructions:
        L.append(f"  [instr {s.title[:20]!r}] {to_plain(s.instructions)[:300]!r}")
L.append(f"QUESTIONS ({len(ex.questions)}): numbers={[q.number for q in ex.questions]}")
sec = {s.id: s.title[:14] for s in ex.sections}


def assets_desc(assets):
    return [f"[p{a.page} y={a.bbox[1] if a.bbox else None} {a.width}x{a.height} fig={a.figure!r} cap={a.caption[:30]!r} "
            f"{a.association.confidence if a.association else '-'}/{a.association.method if a.association else '-'}]" for a in assets]


for q in ex.questions:
    issues = [f"{i.severity[0]}:{i.code}" for i in q.validation.issues]
    L.append(f"\n## Q{q.number} [{sec.get(q.section_id, '-')}] type={q.type} marks={q.marks} mode={q.part_mode} p{q.source.page} "
             f"conf={q.confidence} status={q.validation.status} issues={issues} meta={ {k: v for k, v in q.metadata.items() if k in ('course_outcome', 'rbt_level', 'marks_source')} }")
    if q.text:
        L.append(f"   TEXT: {q.text[:1800]}")
    for o in q.options:
        L.append(f"   OPT {o.label}: {o.text[:200]}")
    if q.assets:
        L.append(f"   IMG: {assets_desc(q.assets)}")
    for p in q.parts:
        L.append(f"   ({p.label}) marks={p.marks}: {p.text[:1500]}")
        if p.assets:
            L.append(f"       IMG: {assets_desc(p.assets)}")
    if q.answer and (q.answer.text or q.answer.option_ids):
        L.append(f"   ANSWER: {q.answer.status} {q.answer.text[:100]!r} {q.answer.option_ids}")
L.append(f"\nUNASSIGNED: {assets_desc(ex.unassigned_assets)}")
L.append("TEACHER MATERIAL: " + str([(t.kind, t.title[:60]) for t in ex.teacher_material]))
try:
    paper = generator.generate(ex)
    L.append(f"PAPER: questions={len(paper['questions'])} total={paper['total_marks']} excluded={paper['excluded_invalid']} paper_id={paper['paper_id']}")
except Exception as e:  # noqa: BLE001
    L.append(f"PAPER GENERATION FAILED: {e}")
L.append("CONTENT MAP CLASSES: " + str(rep.content_counts))
L.append("CONTENT MAP:")
L += [f"  {c['loc']:9} {c['class']:22} {c['text'][:100]}" for c in rep.content_map]
out.write_text("\n".join(L), encoding="utf-8")
