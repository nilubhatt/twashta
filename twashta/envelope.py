"""The normalized document envelope — every source becomes one of these.

raw_text is TRANSIENT BY CONTRACT: it exists only in memory during the sync
run and is never persisted or logged as part of the envelope. Every persisted
copy of document text has a named home covered by the deletion cascades
(source file, chunk files, evidence quotes). to_persistable() enforces this.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, asdict
from typing import Any

DOC_TYPES = {"meeting_transcript", "email", "slide_deck", "doc", "snippet", "prompt"}
CAPTURE_METHODS = {
    "drive_native", "fathom_api", "graph_api",
    "pasted_snippet", "claude_session", "agent_generated",
}
# Conversation-originated content never auto-promotes DECIDED/ACTION facts.
NEEDS_REVIEW_CAPTURE = {"pasted_snippet", "claude_session", "agent_generated"}


@dataclass
class Envelope:
    source_doc_id: str
    source_revision_id: str
    source_fingerprint: str
    doc_type: str
    project: str
    source_capture_method: str
    source_authenticity: str  # verified | asserted | unverified
    author_role: str = "unknown"
    processing_order_date: str = ""
    processing_order_source: str = ""
    processing_order_confidence: str = "LOW"
    document_event_date: str = ""
    document_event_source: str = ""
    document_event_confidence: str = "LOW"
    date_note: str = ""
    raw_text: str = ""  # TRANSIENT — stripped by to_persistable()
    participants: list[str] = field(default_factory=list)
    subject: str = ""
    tags: list[str] = field(default_factory=list)
    source_folder: str = ""

    def __post_init__(self) -> None:
        if self.doc_type not in DOC_TYPES:
            raise ValueError(f"unknown doc_type {self.doc_type!r}")
        if self.source_capture_method not in CAPTURE_METHODS:
            raise ValueError(f"unknown source_capture_method {self.source_capture_method!r}")

    @property
    def authority_capped_to_review(self) -> bool:
        return self.source_capture_method in NEEDS_REVIEW_CAPTURE

    @property
    def text_hash(self) -> str:
        return hashlib.sha256(self.raw_text.encode("utf-8", errors="replace")).hexdigest()

    def to_persistable(self) -> dict[str, Any]:
        """The envelope minus raw_text — the ONLY form that may be written
        anywhere. A debug dump that includes raw_text would give kb forget an
        unreachable copy."""
        data = asdict(self)
        data.pop("raw_text")
        return data
