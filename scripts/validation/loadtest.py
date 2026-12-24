"""Backend behaviour with the three validation PDFs, through the real HTTP API (uvicorn in-process).

1. sequential: one upload at a time -> time, CPU, peak RSS per document (from the job's processing report)
2. concurrent: the three uploaded at once in one request, plus three parallel requests
3. responsiveness: /api/health latency sampled every 100 ms while documents are processed
4. end to end via the API: generate, fetch the student paper, submit blank answers
5. files left behind: system temp dir and the data dir before / after

Usage: python loadtest.py <pdf dir> <out file> [workers]
"""
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

pdfs, out = Path(sys.argv[1]), Path(sys.argv[2])
workers = sys.argv[3] if len(sys.argv) > 3 else "1"
data_dir = tempfile.mkdtemp(prefix="examforge-load-")
os.environ["EXAMFORGE_DATA"] = data_dir
os.environ["EXAMFORGE_WORKERS"] = workers
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

import urllib.request  # noqa: E402
import uuid  # noqa: E402

import psutil  # noqa: E402


class _Resp:
    def __init__(self, code, body):
        self.status_code, self.text = code, body.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.text)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}: {self.text[:300]}")


class _Client:
    """Tiny stdlib HTTP client (httpx is not a dependency of the project)."""

    def __init__(self, base_url, timeout=120):
        self.base, self.timeout = base_url, timeout

    def _do(self, method, path, data=None, headers=None):
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return _Resp(r.status, r.read())
        except urllib.error.HTTPError as e:
            return _Resp(e.code, e.read())

    def get(self, path):
        return self._do("GET", path)

    def post(self, path, files=None, json=None):
        if files is not None:
            b = uuid.uuid4().hex
            body = b""
            for field, (name, content, ctype) in files:
                body += (f"--{b}\r\nContent-Disposition: form-data; name=\"{field}\"; filename=\"{name}\"\r\n"
                         f"Content-Type: {ctype}\r\n\r\n").encode() + content + b"\r\n"
            body += f"--{b}--\r\n".encode()
            return self._do("POST", path, body, {"Content-Type": f"multipart/form-data; boundary={b}"})
        payload = (__import__("json").dumps(json) if json is not None else "").encode()
        return self._do("POST", path, payload, {"Content-Type": "application/json"})

    def put(self, path, json=None):
        return self._do("PUT", path, __import__("json").dumps(json).encode(), {"Content-Type": "application/json"})


class httpx:  # noqa: N801
    Client = _Client
import uvicorn  # noqa: E402

from app.main import app  # noqa: E402

PORT = 8799
BASE = f"http://127.0.0.1:{PORT}"
NAMES = ["Science-SQP.pdf", "EC18502.pdf", "OM22001-25211048.pdf"]
lines: list[str] = []


def log(s=""):
    print(s)
    lines.append(str(s))


def tmp_snapshot():
    t = Path(tempfile.gettempdir())
    try:
        return {p.name for p in t.iterdir()}
    except OSError:
        return set()


def tree(d):
    return sorted(str(p.relative_to(d)) for p in Path(d).rglob("*") if p.is_file())


server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning"))
threading.Thread(target=server.run, daemon=True).start()
while not server.started:
    time.sleep(0.05)
c = httpx.Client(base_url=BASE, timeout=120)
proc = psutil.Process()

tmp_before = tmp_snapshot()
log(f"workers={workers} data_dir={data_dir} cpus={psutil.cpu_count()} rss_idle_mb={proc.memory_info().rss / 1e6:.0f}")
log(f"health: {c.get('/api/health').json()}")


class Sampler:
    def __init__(self):
        self.stop = False
        self.health_ms: list[float] = []
        self.peak = 0.0
        self.t = threading.Thread(target=self.run, daemon=True)
        self.t.start()

    def run(self):
        h = httpx.Client(base_url=BASE, timeout=30)
        while not self.stop:
            t0 = time.perf_counter()
            try:
                h.get("/api/health")
                self.health_ms.append((time.perf_counter() - t0) * 1000)
            except Exception:
                self.health_ms.append(float("inf"))
            self.peak = max(self.peak, proc.memory_info().rss / 1e6)
            time.sleep(0.1)

    def done(self):
        self.stop = True
        self.t.join()
        hs = sorted(self.health_ms)
        return {"health_samples": len(hs), "health_p50_ms": round(hs[len(hs) // 2], 1) if hs else None,
                "health_max_ms": round(hs[-1], 1) if hs else None, "process_peak_rss_mb": round(self.peak)}


def wait(job_ids):
    t0 = time.time()
    res = {}
    while len(res) < len(job_ids):
        for j in job_ids:
            if j in res:
                continue
            d = c.get(f"/api/jobs/{j}").json()
            if d["status"] not in ("queued", "running"):
                res[j] = d
        time.sleep(0.1)
        assert time.time() - t0 < 600
    return res


def upload(names):
    files = [("files", (n, (pdfs / n).read_bytes(), "application/pdf")) for n in names]
    t0 = time.perf_counter()
    r = c.post("/api/upload", files=files)
    ms = (time.perf_counter() - t0) * 1000
    r.raise_for_status()
    return [j["id"] for j in r.json()["jobs"]], ms


def summary(d):
    p = d.get("metrics") or {}
    st = d.get("stats") or {}
    return (f"{d['filename']}: status={d['status']} error={d.get('error')} questions={st.get('questions', st)} "
            f"metrics={json.dumps(p)}")


# ------------------------------------------------------------ 1. sequential
log("\n== 1. sequential (one document at a time)")
exam_ids = {}
for n in NAMES:
    s = Sampler()
    ids, ms = upload([n])
    t0 = time.perf_counter()
    d = wait(ids)[ids[0]]
    wall = time.perf_counter() - t0
    log(f"upload_response_ms={ms:.0f} wall_s={wall:.2f} {summary(d)} {s.done()}")
    exam_ids[n] = d.get("exam_id")

# ------------------------------------------------------------ 2. concurrent
log("\n== 2a. all three in one upload request")
s = Sampler()
t0 = time.perf_counter()
ids, ms = upload(NAMES)
res = wait(ids)
log(f"upload_response_ms={ms:.0f} all_done_s={time.perf_counter() - t0:.2f} {s.done()}")
for j in ids:
    log("  " + summary(res[j]))

log("\n== 2b. three parallel upload requests")
s = Sampler()
t0 = time.perf_counter()
got: list = []
ths = [threading.Thread(target=lambda n=n: got.append(upload([n]))) for n in NAMES]
[t.start() for t in ths]
[t.join() for t in ths]
ids = [i for g in got for i in g[0]]
res = wait(ids)
log(f"upload_response_ms={[round(g[1]) for g in got]} all_done_s={time.perf_counter() - t0:.2f} {s.done()}")
for j in ids:
    log("  " + summary(res[j]))

# ------------------------------------------------------------ 4. generate + student paper + submit through the API
log("\n== 4. generate -> student paper -> submit (API)")
for n, eid in exam_ids.items():
    g = c.post(f"/api/exams/{eid}/generate")
    if g.status_code == 409:
        # the content review gate: record a teacher decision (here: publish as extracted) for each blocked question
        log(f"{n}: generate HTTP 409 (review gate): {g.json()['detail'][:160]}")
        ex = c.get(f"/api/exams/{eid}").json()
        ex.pop("stats", None)
        for q in ex["questions"]:
            if any(i.get("blocking") for i in q["validation"]["issues"]):
                q["metadata"]["content_review"] = {"status": "override"}
        c.put(f"/api/exams/{eid}", json=ex)
        g = c.post(f"/api/exams/{eid}/generate")
        log(f"{n}: after recording the teacher's decisions: generate HTTP {g.status_code}")
    if g.status_code != 200:
        log(f"{n}: generate HTTP {g.status_code} {g.text[:300]}")
        continue
    pid = g.json()["paper_id"]
    paper = c.get(f"/api/papers/{pid}").json()
    raw = json.dumps(paper)
    leaks = [k for k in ('"answer":', '"option_ids":', '"teacher_material":', '"explanation":') if k in raw]
    sub = c.post(f"/api/papers/{pid}/submit", json={"responses": {}})
    body = sub.json() if sub.status_code == 200 else sub.text[:300]
    log(f"{n}: paper questions={len(paper['questions'])} total={paper['total_marks']} leaks={leaks} "
        f"submit HTTP {sub.status_code} -> {json.dumps(body)[:400] if isinstance(body, dict) else body}")

# ------------------------------------------------------------ 5. files left behind
server.should_exit = True
time.sleep(0.5)
new_tmp = sorted(tmp_snapshot() - tmp_before)
log("\n== 5. files")
log(f"new entries in system temp dir: {new_tmp}")
files = tree(data_dir)
log(f"data dir files: {len(files)}; top-level dirs: {sorted({f.split(os.sep)[0] for f in files})}")
log(f"uploads kept: {[f for f in files if f.startswith('uploads')]}")
log(f"rss_end_mb={proc.memory_info().rss / 1e6:.0f}")
out.write_text("\n".join(lines), encoding="utf-8")
