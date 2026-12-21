"""Resource / stress measurements for the ingestion pipeline.

Usage:
    .venv\\Scripts\\python.exe backend\\stress_test.py            # run every scenario, write logs/perf.json + logs/perf.md
    .venv\\Scripts\\python.exe backend\\stress_test.py <name> ... # only these scenarios

Every scenario runs in a fresh child process so that peak memory is that
scenario's own. A child can:
  * cap its own memory (Windows job object, --limit-mb) to imitate the 512 MB
    host, and
  * re-create the behaviour before the fix (--old-tables: PyMuPDF find_tables
    with its default ONNX layout model, on every page).
Peak memory is the process peak working set (Windows) / VmHWM (Linux). CPU is
process CPU time, which matters on a host that grants 0.1 CPU.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "fixtures" / "user_samples"
FIX = ROOT / "fixtures" / "generated"
GEN = ROOT / "logs" / "stress_inputs"
LOGS = ROOT / "logs"

# name: (files, env, options)
SCENARIOS: dict[str, dict] = {
    "pdf_sample": {"files": [SAMPLES / "Sample_Physics_Exam.pdf"]},
    "pdf_sample_OLD": {"files": [SAMPLES / "Sample_Physics_Exam.pdf"], "old": True},
    "pdf_40_pages": {"files": [GEN / "physics_x10_40p.pdf"]},
    "pdf_40_pages_OLD": {"files": [GEN / "physics_x10_40p.pdf"], "old": True},
    "pdf_biology_fixture": {"files": [FIX / "biology_model_paper.pdf"]},
    "scanned_1_page": {"files": [FIX / "scanned_physics_test.pdf"]},
    "scanned_4_pages": {"files": [GEN / "physics_scanned_4p.pdf"]},
    "docx_tables": {"files": [SAMPLES / "Sample_Physics_Exam.docx", FIX / "science_half_yearly.docx"]},
    "markdown_samples": {"files": [SAMPLES / "Sample_Physics_Exam.md", SAMPLES / "Sample_Physics_Exam_With_Answers.md"]},
    "ambiguous_doc": {"files": [FIX / "ambiguous_no_answer_key.md"]},
    "bad_files": {"files": [FIX / "corrupted.pdf", FIX / "unsupported.txt", FIX / "renamed_image.docx"]},
    "multi_upload_w1": {"files": [SAMPLES / f for f in ("Sample_Physics_Exam.md", "Sample_Physics_Exam.pdf", "Sample_Physics_Exam.docx",
                                                         "Sample_Physics_Exam_With_Answers.md")] + [FIX / "scanned_physics_test.pdf"],
                        "env": {"EXAMFORGE_WORKERS": "1"}, "concurrent": True},
    "repeat_pdf_x25": {"files": [SAMPLES / "Sample_Physics_Exam.pdf"] * 25, "trace": True},
    "repeat_scanned_x6": {"files": [FIX / "scanned_physics_test.pdf"] * 6, "trace": True},
    "concurrent_scanned_w1": {"files": [GEN / "physics_scanned_4p.pdf"] * 3, "env": {"EXAMFORGE_WORKERS": "1"}, "concurrent": True},
    "concurrent_scanned_w2": {"files": [GEN / "physics_scanned_4p.pdf"] * 3, "env": {"EXAMFORGE_WORKERS": "2"}, "concurrent": True},
    "cap512_pdf_40_pages_OLD": {"files": [GEN / "physics_x10_40p.pdf"], "old": True, "limit_mb": 512},
    "cap512_pdf_40_pages": {"files": [GEN / "physics_x10_40p.pdf"], "limit_mb": 512},
    "cap512_scanned_w2": {"files": [GEN / "physics_scanned_4p.pdf"] * 2, "env": {"EXAMFORGE_WORKERS": "2"}, "concurrent": True, "limit_mb": 512},
    "guard_memory_limit": {"files": [GEN / "physics_scanned_4p.pdf"], "env": {"EXAMFORGE_MEMORY_LIMIT_MB": "160"}},
    "guard_page_limit": {"files": [GEN / "physics_x10_40p.pdf"], "env": {"EXAMFORGE_MAX_PDF_PAGES": "30"}},
    "guard_ocr_page_limit": {"files": [GEN / "physics_scanned_4p.pdf"], "env": {"EXAMFORGE_MAX_OCR_PAGES": "2"}},
    "guard_timeout": {"files": [GEN / "physics_scanned_4p.pdf"], "env": {"EXAMFORGE_MAX_PROCESS_SECONDS": "2"}},
    "ocr_engine_loaded_only": {"files": [], "load_ocr": True},
    "scanned_1_page_t1": {"files": [FIX / "scanned_physics_test.pdf"], "env": {"EXAMFORGE_OCR_THREADS": "1"}},
    "scanned_4_pages_t1": {"files": [GEN / "physics_scanned_4p.pdf"], "env": {"EXAMFORGE_OCR_THREADS": "1"}},
    "cap512_scanned_w1_t1": {"files": [GEN / "physics_scanned_4p.pdf"] * 2, "env": {"EXAMFORGE_WORKERS": "1", "EXAMFORGE_OCR_THREADS": "1"},
                             "concurrent": True, "limit_mb": 512},
}


def make_inputs() -> None:
    import pymupdf as fitz
    GEN.mkdir(parents=True, exist_ok=True)
    src = fitz.open(SAMPLES / "Sample_Physics_Exam.pdf")
    p40 = GEN / "physics_x10_40p.pdf"
    if not p40.exists():
        out = fitz.open()
        for _ in range(10):
            out.insert_pdf(src)
        out.save(p40)
    p4 = GEN / "physics_scanned_4p.pdf"
    if not p4.exists():
        out = fitz.open()
        for page in src:  # image-only pages, like a phone scan of the paper
            pix = page.get_pixmap(dpi=150, colorspace=fitz.csGRAY)
            np_ = out.new_page(width=page.rect.width, height=page.rect.height)
            np_.insert_image(np_.rect, stream=pix.tobytes("png"))
        out.save(p4)


# ------------------------------------------------------------------ child --
def _cap_memory(mb: int) -> None:
    import ctypes
    from ctypes import wintypes

    class IO(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rb", "wb", "ob")]

    class BASIC(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64), ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t), ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

    class EXT(ctypes.Structure):
        _fields_ = [("Basic", BASIC), ("Io", IO), ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    h = k32.CreateJobObjectW(None, None)
    info = EXT()
    info.Basic.LimitFlags = 0x100  # JOB_OBJECT_LIMIT_PROCESS_MEMORY (committed private memory)
    info.ProcessMemoryLimit = mb * 1024 * 1024
    ok1 = k32.SetInformationJobObject(h, 9, ctypes.byref(info), ctypes.sizeof(info))
    ok2 = k32.AssignProcessToJobObject(h, k32.GetCurrentProcess())
    if not (ok1 and ok2):
        raise SystemExit(f"could not cap memory (err {ctypes.get_last_error()})")


def child(name: str) -> None:
    sc = SCENARIOS[name]
    os.environ["EXAMFORGE_DATA"] = tempfile.mkdtemp(prefix="examforge-stress-")
    sys.path.insert(0, str(ROOT / "backend"))
    if sc.get("limit_mb"):
        _cap_memory(sc["limit_mb"])
    from app import pipeline, resources
    from app.importers import pdf_importer
    if sc.get("old"):
        # behaviour before the fix: default find_tables (ONNX layout model) on every digital page
        pdf_importer._FIND_TABLES_KW = {}
        pdf_importer._has_rulings = lambda page: True
    rss_ready = resources.rss_mb()
    cpu0, t0 = time.process_time(), time.time()
    if sc.get("load_ocr"):
        from app.importers import ocr
        ocr.engine_name()
    trace, results = [], []
    jobs = []
    for i, f in enumerate(sc["files"]):
        data = Path(f).read_bytes()
        job = pipeline.submit(Path(f).name, data)
        jobs.append((f, job, len(data)))
        if not sc.get("concurrent"):
            while job.status in ("queued", "running"):
                time.sleep(0.02)
            if sc.get("trace"):
                import gc
                gc.collect()
                trace.append(round(resources.rss_mb() or 0, 1))
    while any(j.status in ("queued", "running") for _, j, _ in jobs):
        time.sleep(0.02)
    for f, j, size in jobs:
        d = j.to_dict()
        results.append({"file": Path(f).name, "size": size, "status": j.status, "error_code": j.error_code, "error": (j.error or "")[:160],
                        "seconds": j.metrics.get("seconds"), "questions": (j.stats or {}).get("total_questions"),
                        "phase": d["phase"]})
    out = {"scenario": name, "wall_s": round(time.time() - t0, 2), "cpu_s": round(time.process_time() - cpu0, 2),
           "rss_ready_mb": round(rss_ready or 0, 1), "peak_mb": round(resources.peak_rss_mb() or 0, 1),
           "rss_end_mb": round(resources.rss_mb() or 0, 1), "trace_mb": trace, "results": results,
           "limit_mb": sc.get("limit_mb"), "old_behaviour": bool(sc.get("old")), "env": sc.get("env", {})}
    print("RESULT " + json.dumps(out, ensure_ascii=False))


# ----------------------------------------------------------------- driver --
def main(names: list[str]) -> None:
    make_inputs()
    names = names or list(SCENARIOS)
    rows = []
    for n in names:
        sc = SCENARIOS[n]
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", **sc.get("env", {})}
        t0 = time.time()
        p = subprocess.run([sys.executable, "-X", "faulthandler", __file__, "--child", n], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=env, timeout=900)
        line = next((l for l in p.stdout.splitlines() if l.startswith("RESULT ")), None)
        if line:
            r = json.loads(line[7:])
        else:
            tail = (p.stderr or "").strip().splitlines()[-6:]
            r = {"scenario": n, "crashed": True, "exit_code": p.returncode, "wall_s": round(time.time() - t0, 2),
                 "stderr_tail": tail, "old_behaviour": bool(sc.get("old")), "limit_mb": sc.get("limit_mb")}
        r["exit_code"] = p.returncode
        rows.append(r)
        print(n, "exit", p.returncode, r.get("peak_mb"), r.get("wall_s"), flush=True)
    prev = []
    pj = LOGS / "perf.json"
    if names != list(SCENARIOS) and pj.exists():
        prev = [r for r in json.loads(pj.read_text(encoding="utf-8")) if r["scenario"] not in names]
    allrows = prev + rows
    allrows.sort(key=lambda r: list(SCENARIOS).index(r["scenario"]))
    pj.write_text(json.dumps(allrows, indent=2, ensure_ascii=False), encoding="utf-8")
    md = ["| Scenario | Files (size) | Pages/OCR | Wall s | CPU s | Peak MB | Result |", "|---|---|---|---|---|---|---|"]
    for r in allrows:
        if r.get("crashed"):
            md.append(f"| {r['scenario']} | | | {r['wall_s']} | | | **process crashed, exit {r['exit_code']}**: {' / '.join(r['stderr_tail'][-2:])[:160]} |")
            continue
        res = r["results"]
        sizes = ", ".join(sorted({f"{x['file']} ({x['size'] // 1024} KB)" for x in res}))
        outcome = "; ".join(sorted({f"{x['status']}{'/' + x['error_code'] if x['error_code'] else ''}"
                                    f"{' ' + str(x['questions']) + 'q' if x['questions'] else ''}" for x in res}))
        md.append(f"| {r['scenario']} | {len(res)}× {sizes[:90]} | | {r['wall_s']} | {r['cpu_s']} | {r['peak_mb']} | {outcome} |")
    (LOGS / "perf.md").write_text("\n".join(md), encoding="utf-8")


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--child":
        child(sys.argv[2])
    else:
        main(sys.argv[1:])
