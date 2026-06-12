"""Date resolution — two distinct dates per document, never conflated.

processing_order_date — where the doc sits in the ingestion queue.
  Transcripts: extracted from content (the meeting date).
  Everything else: file-creation metadata — embedded (PDF/DOCX) before Drive
  createdTime, which for backfilled uploads reflects upload time, not creation.

document_event_date — when the events the doc describes happened. Feeds fact
  valid_from and the replay watermark. Best-effort content extraction for every
  type; falls back to processing_order_date.

Confidence gates participation: LOW event-confidence docs are excluded from
conflict-resolution ordering — a wrong event date must not pick the wrong
winner.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from enum import Enum
from functools import total_ordering
from typing import Callable

# Types whose queue position comes from their CONTENT date: transcripts (the
# meeting date) and pasted emails/snippets (the header/body date — a pasted
# email has no meaningful file-creation metadata; ingestion time would order a
# months-old email as if it happened today).
CONTENT_ORDERED_TYPES = {"meeting_transcript", "email", "snippet", "prompt"}
ContentDateExtractor = Callable[[str, str], tuple[str | None, str, str]]
# (raw_text, doc_type) -> (iso_date | None, confidence, note)


_CONF_ORDER = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}


@total_ordering
class Confidence(Enum):
    # A plain Enum, deliberately NOT `str, Enum`: subclassing str would carry
    # str's own comparison operators, which total_ordering won't override —
    # leaving "HIGH" < "LOW" True alphabetically. Plain Enum has no comparison
    # ops, so total_ordering supplies a correct, complete set from __lt__.
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"

    def __lt__(self, other: "Confidence") -> bool:
        if not isinstance(other, Confidence):
            return NotImplemented
        return _CONF_ORDER[self.value] < _CONF_ORDER[other.value]


@dataclass(frozen=True)
class ResolvedDates:
    processing_order_date: str
    processing_order_source: str
    processing_order_confidence: Confidence
    document_event_date: str
    document_event_source: str
    document_event_confidence: Confidence
    date_note: str = ""


def _valid_iso(date: str | None) -> bool:
    if not date:
        return False
    try:
        dt.date.fromisoformat(date)
        return True
    except ValueError:
        return False


def resolve(
    *,
    doc_type: str,
    raw_text: str,
    embedded_created: str | None,
    drive_created: str | None,
    bulk_import: bool,
    extract_content_date: ContentDateExtractor,
    today: str | None = None,
) -> ResolvedDates:
    """Resolve both dates per the stated requirement: transcripts order by
    content date; other files order by file-created metadata."""
    today = today or dt.date.today().isoformat()

    content_date, content_conf, note = extract_content_date(raw_text, doc_type)
    if not _valid_iso(content_date):
        content_date, content_conf = None, Confidence.LOW.value

    # --- processing_order_date ---
    if doc_type in CONTENT_ORDERED_TYPES:
        if content_date:
            po = (content_date, "content_extracted", Confidence(content_conf))
        elif _valid_iso(drive_created):
            po = (drive_created, "drive_created_time", Confidence.LOW)
        else:
            po = (today, "ingestion_time", Confidence.LOW)
    else:
        if _valid_iso(embedded_created):
            po = (embedded_created, "file_metadata", Confidence.HIGH)
        elif _valid_iso(drive_created):
            # Bulk imports share an upload day — strong signal it's not creation time.
            conf = Confidence.LOW if bulk_import else Confidence.MEDIUM
            po = (drive_created, "drive_created_time", conf)
        else:
            po = (today, "ingestion_time", Confidence.LOW)

    # --- document_event_date ---
    if content_date:
        ev = (content_date, "content_extracted", Confidence(content_conf))
    else:
        ev = (po[0], "fallback_processing_order", min_conf(po[2], Confidence.LOW))

    return ResolvedDates(
        processing_order_date=po[0],
        processing_order_source=po[1],
        processing_order_confidence=po[2],
        document_event_date=ev[0],
        document_event_source=ev[1],
        document_event_confidence=ev[2],
        date_note=note,
    )


def min_conf(a: Confidence, b: Confidence) -> Confidence:
    return min(a, b)


CONTENT_DATE_SYSTEM_PROMPT = """\
You extract the primary date of a document. Output ONLY JSON:
{"date": "YYYY-MM-DD" or null, "confidence": "HIGH"|"MEDIUM"|"LOW", "note": "<where you found it>"}

Rules:
1. The primary date is the meeting/event/authorship date of THIS document —
   not dates mentioned in passing ("the contract signed on April 3" in a June
   transcript means June, not April).
2. HIGH only for an explicit, unambiguous document date (header, title, footer).
3. MEDIUM when inferred or hedged ("around", "possibly").
4. null + LOW when no document date is determinable. Do not guess.
"""


def llm_content_date_extractor(llm_call) -> ContentDateExtractor:
    """Wrap an llm.call-compatible callable into a ContentDateExtractor.
    Only the first ~6k chars are sent — document dates live near the top."""

    def extract(raw_text: str, doc_type: str) -> tuple[str | None, str, str]:
        result = llm_call(CONTENT_DATE_SYSTEM_PROMPT, raw_text[:6000])
        data = result.json()
        if not isinstance(data, dict):
            return None, Confidence.LOW.value, "extractor returned non-object"
        date = data.get("date")
        conf = data.get("confidence", "LOW")
        if conf not in Confidence.__members__:
            conf = Confidence.LOW.value
        return date, conf, str(data.get("note", ""))[:200]

    return extract
