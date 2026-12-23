"""Asset handling for extracted images.

Images taken from uploaded documents are decoded and *re-encoded* with Pillow
before they are stored, so only genuine raster images are ever served back to
the browser (no SVG, no HTML, no polyglot files). Remote images are never
fetched; they are recorded as external references for the teacher to review.
"""
from __future__ import annotations

import base64
import io
import re
from pathlib import Path
from typing import Optional

from PIL import Image

from ..schema import Asset, new_id

MAX_PIXELS = 4096 * 4096
MIN_SIDE = 12  # ignore 1px spacers / bullets


class AssetStore:
    def __init__(self, root: Path, exam_id: str):
        self.dir = root / exam_id
        self.exam_id = exam_id
        self.count = 0
        self.skipped = 0
        self.external = 0

    def save_image_bytes(self, data: bytes, page: Optional[int] = None, caption: str = "") -> Optional[Asset]:
        try:
            Image.MAX_IMAGE_PIXELS = MAX_PIXELS
            with Image.open(io.BytesIO(data)) as im:
                im.load()
                if min(im.size) < MIN_SIDE:
                    self.skipped += 1
                    return None
                if im.mode not in ("RGB", "RGBA", "L", "LA"):
                    im = im.convert("RGBA" if "A" in im.getbands() else "RGB")
                if max(im.size) > 1600:
                    im.thumbnail((1600, 1600))
                buf = io.BytesIO()
                im.save(buf, format="PNG", optimize=True)
                w, h = im.size
        except Exception:
            self.skipped += 1
            return None
        self.dir.mkdir(parents=True, exist_ok=True)
        aid = new_id("img")
        (self.dir / f"{aid}.png").write_bytes(buf.getvalue())
        self.count += 1
        return Asset(id=aid, kind="image", url=f"/api/assets/{self.exam_id}/{aid}.png", caption=caption[:200], page=page, width=w, height=h)

    def save_page_png(self, page_no: int, png: bytes) -> str:
        """Store a rendered preview of a source page (produced by PyMuPDF, not taken from the upload)."""
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / f"page_{int(page_no)}.png").write_bytes(png)
        return f"/api/assets/{self.exam_id}/page_{int(page_no)}.png"

    _data_uri = re.compile(r"^data:image/(png|jpe?g|gif|webp|bmp);base64,(.+)$", re.I | re.S)

    def from_reference(self, src: str, alt: str = "", page: Optional[int] = None) -> Asset:
        src = (src or "").strip()
        m = self._data_uri.match(src)
        if m:
            try:
                a = self.save_image_bytes(base64.b64decode(m.group(2)), page=page, caption=alt)
                if a:
                    return a
            except Exception:
                pass
            return Asset(kind="external_image", url="", caption=f"[undecodable embedded image] {alt}".strip(), page=page)
        self.external += 1
        # never fetch remote or relative resources; keep the reference for review
        return Asset(kind="external_image", url=src[:500], caption=alt[:200] or src.rsplit("/", 1)[-1][:120], page=page)


def decode_text(data: bytes) -> str:
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", errors="replace")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")
