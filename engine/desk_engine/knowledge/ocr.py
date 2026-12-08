"""Local OCR with the Tesseract command-line tool, plus image preparation for vision models.

Tesseract (Apache-2.0) is an optional system package (``tesseract-ocr`` plus language packs such as ``-ara``, ``-spa``,
``-fra``); the Team Server image installs it. Pillow reads and normalises images for both OCR and vision-capable LLMs.
DESK_OCR=off turns local OCR off; DESK_OCR_LANGS chooses languages (default: every installed one of eng, ara, spa, fra).
"""

from __future__ import annotations

import base64
import functools
import importlib.util
import io
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from ..errors import Invalid
from ..llm.base import ImageInput

WANTED = ["eng", "ara", "spa", "fra"]
MAX_OCR_PAGES = 200
MAX_VISION_SIDE = 2048
MAX_VISION_PAGES = 4


@functools.lru_cache(maxsize=1)
def tesseract() -> str | None:
    if os.environ.get("DESK_OCR", "auto").lower() in {"off", "0", "false", "no"}:
        return None
    return shutil.which(os.environ.get("DESK_TESSERACT", "tesseract"))


@functools.lru_cache(maxsize=1)
def languages() -> str:
    exe = tesseract()
    if not exe:
        return ""
    wanted = [x for x in os.environ.get("DESK_OCR_LANGS", "+".join(WANTED)).split("+") if x]
    try:
        out = subprocess.run([exe, "--list-langs"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    have = {line.strip() for line in out.splitlines()[1:]}
    langs = [x for x in wanted if x in have] or (["eng"] if "eng" in have else [])
    return "+".join(langs)


@functools.lru_cache(maxsize=1)
def pillow() -> bool:
    """Every image is normalised with Pillow before OCR or vision encoding."""
    return importlib.util.find_spec("PIL") is not None


def available() -> bool:
    return bool(tesseract() and languages()) and pillow()


def image_text(data: bytes) -> str:
    """Text of one image (PNG, JPEG, TIFF…). Images are normalised with Pillow first, which also refuses non-images."""
    from ..files.limits import open_image

    exe = tesseract()
    if not exe:
        return ""
    with open_image(data) as im:
        im.load()
        frame = im.convert("L")
        if max(frame.size) < 1200:
            scale = 1200 / max(frame.size)
            frame = frame.resize((int(frame.width * scale), int(frame.height * scale)))
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "page.png"
            frame.save(src)
            result = subprocess.run([exe, str(src), "stdout", "-l", languages(), "--psm", "3"], capture_output=True,
                                    text=True, timeout=120)
    return result.stdout if result.returncode == 0 else ""


def vision_image(data: bytes, *, max_side: int = MAX_VISION_SIDE) -> ImageInput:
    """Normalise an image file into a PNG/JPEG ``ImageInput`` safe for multimodal model APIs."""
    from PIL import Image

    from ..files.limits import open_image

    try:
        with open_image(data) as im:
            im.load()
            fmt = (im.format or "").upper()
            if fmt in ("PNG", "JPEG") and max(im.size) <= max_side and im.mode in ("RGB", "L"):
                return ImageInput(f"image/{fmt.lower()}", base64.b64encode(data).decode("ascii"))
            frame = im if im.mode in ("RGB", "L") else im.convert("RGB")
            if max(frame.size) > max_side:
                scale = max_side / max(frame.size)
                frame = frame.resize((max(1, int(frame.width * scale)), max(1, int(frame.height * scale))),
                                     Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            frame.save(buf, format="PNG")
            return ImageInput("image/png", base64.b64encode(buf.getvalue()).decode("ascii"))
    except ValueError as exc:
        raise Invalid("This image could not be read.", code="unreadable_document") from exc


def pdf_page_images(data: bytes) -> list[list[bytes]]:
    """The embedded images of each page (a scanned PDF has one image per page)."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    pages: list[list[bytes]] = []
    for page in reader.pages[:MAX_OCR_PAGES]:
        imgs = []
        try:
            for img in page.images:
                imgs.append(img.data)
        except Exception:
            pass
        pages.append(imgs)
    return pages


def pdf_vision_images(data: bytes, *, page_from: int | None = None, page_to: int | None = None,
                      max_pages: int = MAX_VISION_PAGES) -> list[ImageInput]:
    """Extract up to ``max_pages`` page images from a PDF for visual reading."""
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            reader.decrypt("")
    except (PdfReadError, Exception) as exc:
        raise Invalid("This file could not be read as a PDF.", code="unreadable_document") from exc

    start = max(1, page_from or 1)
    end = min(len(reader.pages), page_to or len(reader.pages))
    out: list[ImageInput] = []
    for idx in range(start - 1, end):
        if len(out) >= max_pages:
            break
        page = reader.pages[idx]
        try:
            page_imgs = list(page.images)
        except Exception:  # noqa: S112 -- skip damaged embedded image on one page
            continue
        for img in page_imgs[:2]:
            if len(out) >= max_pages:
                break
            try:
                out.append(vision_image(img.data))
            except Invalid:
                continue
    return out
