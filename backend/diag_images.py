"""Debug helper: show where each PDF image lands in the reading order, and which question gets it.

Usage:  .venv\\Scripts\\python.exe backend\\diag_images.py <file.pdf> <out.txt>
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import pymupdf as fitz  # noqa: E402

from app.importers import pdf_importer  # noqa: E402
from app.importers.assets import AssetStore  # noqa: E402
from app.richtext import to_plain  # noqa: E402


def main() -> None:
    src, out = Path(sys.argv[1]), Path(sys.argv[2])
    lines: list[str] = []
    doc = fitz.open(src)
    for page in doc:
        lines.append(f"===== page {page.number + 1}  size={page.rect}")
        for info in page.get_image_info(xrefs=True):
            lines.append(f"  raw image xref={info.get('xref')} bbox={[round(v, 1) for v in info['bbox']]}")
        drawings = page.get_drawings()
        lines.append(f"  vector drawings: {len(drawings)}")
        for it in pdf_importer._layout(pdf_importer._page_lines(page) + [
            pdf_importer.Item(*i["bbox"], kind="image") for i in page.get_image_info(xrefs=True)], page.rect.width):
            lines.append(f"  {it.kind:5} y={it.y0:6.1f}-{it.y1:6.1f} x={it.x0:6.1f}-{it.x1:6.1f}  {(it.plain or '')[:90]}")
    assets = AssetStore(Path(tempfile.mkdtemp()), "diag")
    res = pdf_importer.import_pdf(src.read_bytes(), src.name, assets)
    lines.append("===== questions")
    def fmt(assets):
        return ", ".join(f"{x.figure or 'nocap'}@p{x.page}:{x.association.confidence}/{x.association.method}" for x in assets)

    for q in res.questions:
        lines.append(f"Q{q.number} [{q.type}] marks={q.marks} mode={q.part_mode} {to_plain(q.text)[:60]!r}  assets=[{fmt(q.assets)}]")
        for p in q.parts:
            lines.append(f"    ({p.label}) marks={p.marks} {to_plain(p.text)[:70]!r}  assets=[{fmt(p.assets)}]")
            for x in p.assets:
                lines.append(f"        evidence: {x.association.evidence}")
        lines.append(f"    issues: {[i['code'] for i in q.metadata.get('extraction_issues', [])]}")
    for x in res.unassigned_assets:
        lines.append(f"UNASSIGNED {x.figure or 'nocap'}@p{x.page} -> {x.association.suggested_target}: {x.association.evidence}")
    lines.append("warnings: " + " | ".join(res.warnings))
    lines.append("unrecognised: " + " | ".join(res.unrecognised))
    out.write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    main()
