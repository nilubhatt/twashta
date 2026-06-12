"""Chunk text storage — Pinecone holds no document text, ever.

Chunk text lives in Drive under a per-doc directory:
_compiled/chunks/{sha256(source_doc_id)[:16]}/{sha256(revision)[:12]}.jsonl
(filesystem-safe hash slugs — source_doc_id is a drive:// URI). One line per
chunk, keyed by chunk_id.

Chunk files are **revision-addressed**: the manifest entry points at a specific
revision's file. This is what keeps readers consistent during sync — a
SOURCE_REPLACED writes a NEW revision's file in pass 1, and the OLD revision's
file is retired only AFTER pass 2 has advanced the manifest pointer (and that
pointer is persisted). So a concurrent reader holding any manifest snapshot
reads the chunk text matching that snapshot — it never sees new-revision text
under an old manifest entry, nor a manifest entry pointing at a just-deleted
file. `kb forget` wipes the whole per-doc directory, so every revision's text
(and any orphan left by a crashed sync) is a reachable deletion surface.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

DEFAULT_CHUNK_CHARS = 4000
DEFAULT_OVERLAP = 400


class ChunkError(Exception):
    """A chunk file line is malformed (truncated JSON from a crash mid-write, a
    missing field, or a non-integer offset). Raised by from_jsonl so corruption
    surfaces as a diagnosable, typed error a caller can recover from (re-spool)
    instead of an opaque KeyError/ValueError. The message identifies the line by
    NUMBER only — never echoes its content, which is raw document text."""


def chunk_dir(source_doc_id: str) -> str:
    """Per-doc chunk directory — forget wipes it to catch every revision file
    plus any orphan a crashed sync left behind (the path is deterministic from
    the doc id alone, so it's reachable without knowing which revisions exist)."""
    slug = hashlib.sha256(source_doc_id.encode()).hexdigest()[:16]
    return f"_compiled/chunks/{slug}"


def chunk_file_name(source_doc_id: str, revision: str) -> str:
    """Revision-addressed chunk file path inside the per-doc directory."""
    rev = hashlib.sha256(revision.encode()).hexdigest()[:12]
    return f"{chunk_dir(source_doc_id)}/{rev}.jsonl"


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    source_doc_id: str
    char_start: int
    char_end: int
    text: str


def split(
    source_doc_id: str,
    text: str,
    *,
    chunk_chars: int = DEFAULT_CHUNK_CHARS,
    overlap: int = DEFAULT_OVERLAP,
) -> list[Chunk]:
    """Deterministic character-window chunking with paragraph-boundary snapping.
    Determinism matters: chunk ids feed evidence text_refs and Pinecone ids,
    and re-chunking unchanged text must produce identical ids."""
    if not text:
        return []
    chunks: list[Chunk] = []
    start = 0
    n = len(text)
    while start < n:
        end = min(start + chunk_chars, n)
        if end < n:
            # Snap to the last paragraph break inside the window, if it isn't
            # so early that chunks would degenerate.
            cut = text.rfind("\n\n", start, end)
            if cut > start + chunk_chars // 2:
                end = cut
        chunk_text = text[start:end]
        seq = len(chunks)
        chunks.append(Chunk(
            chunk_id=f"chunk_{seq:04d}",
            source_doc_id=source_doc_id,
            char_start=start,
            char_end=end,
            text=chunk_text,
        ))
        if end >= n:
            break
        start = max(end - overlap, start + 1)
    return chunks


def to_jsonl(chunks: list[Chunk]) -> str:
    return "\n".join(json.dumps({
        "chunk_id": c.chunk_id,
        "source_doc_id": c.source_doc_id,
        "char_start": c.char_start,
        "char_end": c.char_end,
        "text": c.text,
    }) for c in chunks)


def from_jsonl(text: str) -> dict[str, Chunk]:
    out: dict[str, Chunk] = {}
    for n, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        # A crash mid-write can truncate the last line (invalid JSON) and a
        # corrupted file can drop a field or mangle an offset. Convert either
        # into a typed ChunkError naming the line NUMBER only (never the text,
        # which is raw document content) so the caller can recover loudly.
        try:
            d = json.loads(line)
            out[d["chunk_id"]] = Chunk(
                chunk_id=d["chunk_id"],
                source_doc_id=d["source_doc_id"],
                char_start=int(d["char_start"]),
                char_end=int(d["char_end"]),
                text=d["text"],
            )
        except (json.JSONDecodeError, KeyError, ValueError, TypeError) as e:
            kind = type(e).__name__
            raise ChunkError(f"malformed chunk line {n}: {kind}") from e
    return out
