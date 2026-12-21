"""Debug helper: print the block stream an importer hands to the segmenter.

Usage:  .venv\\Scripts\\python.exe backend\\dump_blocks.py <file> <out.txt>
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from app.importers import segmenter  # noqa: E402

captured = []
_orig = segmenter.segment


def _spy(blocks, document, fmt):
    captured.extend(blocks)
    return _orig(blocks, document, fmt)


def main() -> None:
    src, out = Path(sys.argv[1]), Path(sys.argv[2])
    ext = src.suffix.lower()
    import tempfile

    from app.importers.assets import AssetStore
    if ext == ".pdf":
        from app.importers import pdf_importer as m
        fn = m.import_pdf
    elif ext == ".docx":
        from app.importers import docx_importer as m
        fn = m.import_docx
    else:
        from app.importers import md_importer as m
        fn = m.import_markdown
    m.segment = _spy
    assets = AssetStore(Path(tempfile.mkdtemp()), "dump")
    fn(src.read_bytes(), src.name, assets)
    lines = []
    for b in captured:
        extra = f" L{b.list_label}/lvl{b.level}" if b.kind == "list_item" else ""
        extra += f" emph" if b.emphasis else ""
        if b.kind == "table":
            lines.append(f"[{b.locator}] TABLE {b.rows_plain}")
        else:
            lines.append(f"[{b.locator}] {b.kind}{extra}: {b.plain[:160]}")
    out.write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    main()
