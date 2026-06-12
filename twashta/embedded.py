"""Embedded file metadata and office-format text extraction.

Non-transcript files order by file-created metadata — embedded (PDF
/CreationDate, OOXML core.xml dcterms:created) before Drive createdTime,
which for backfilled uploads is upload time, not creation. DOCX/PPTX are
zip+XML; parsed with the stdlib, no heavyweight dependencies.
"""

from __future__ import annotations

import io
import re
import zipfile
from xml.etree import ElementTree

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
PDF_MIME = "application/pdf"

_NS = {
    "dcterms": "http://purl.org/dc/terms/",
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
}


# ---- embedded created date ----

def embedded_created(data: bytes, mime_type: str) -> str | None:
    """ISO date (YYYY-MM-DD) from the file's own metadata, or None."""
    try:
        if mime_type == PDF_MIME:
            return _pdf_created(data)
        if mime_type in (DOCX_MIME, PPTX_MIME):
            return _ooxml_created(data)
    except Exception:
        return None  # malformed metadata never blocks ingestion
    return None


def _pdf_created(data: bytes) -> str | None:
    from pypdf import PdfReader
    meta = PdfReader(io.BytesIO(data)).metadata
    raw = str(meta.get("/CreationDate", "")) if meta else ""
    # PDF date form: D:YYYYMMDDHHmmSS...
    m = re.match(r"D:(\d{4})(\d{2})(\d{2})", raw)
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None


def _ooxml_created(data: bytes) -> str | None:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if "docProps/core.xml" not in z.namelist():
            return None
        root = ElementTree.fromstring(z.read("docProps/core.xml"))
    node = root.find("dcterms:created", _NS)
    if node is None or not (node.text or "").strip():
        return None
    m = re.match(r"(\d{4}-\d{2}-\d{2})", node.text.strip())
    return m.group(1) if m else None


# ---- text extraction ----

def extract_text(data: bytes, mime_type: str) -> str | None:
    try:
        if mime_type == PDF_MIME:
            return _pdf_text(data)
        if mime_type == DOCX_MIME:
            return _docx_text(data)
        if mime_type == PPTX_MIME:
            return _pptx_text(data)
    except Exception:
        return None  # corrupt file → unextractable, reported upstream
    return None


def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    return "\n".join((page.extract_text() or "") for page in reader.pages)


def _docx_text(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        root = ElementTree.fromstring(z.read("word/document.xml"))
    paragraphs = []
    for para in root.iter(f"{{{_NS['w']}}}p"):
        runs = [t.text or "" for t in para.iter(f"{{{_NS['w']}}}t")]
        if runs:
            paragraphs.append("".join(runs))
    return "\n\n".join(paragraphs)


def _pptx_text(data: bytes) -> str:
    slides: list[tuple[int, str]] = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for name in z.namelist():
            m = re.match(r"ppt/slides/slide(\d+)\.xml$", name)
            if not m:
                continue
            root = ElementTree.fromstring(z.read(name))
            texts = [t.text or "" for t in root.iter(f"{{{_NS['a']}}}t")]
            slides.append((int(m.group(1)), "\n".join(filter(None, texts))))
    slides.sort()
    return "\n\n".join(f"[slide {n}]\n{text}" for n, text in slides if text)
