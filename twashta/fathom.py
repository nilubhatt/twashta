"""Fathom transcript intake.

Pulls meeting transcripts from the Fathom API into the KB-owned intake area
(_raw/transcripts/), where the unified ingestion queue picks them up as
meeting_transcript docs (capture: fathom_api, authenticity: verified —
API-fetched, not pasted). Content-hash dedupe and tombstones apply exactly
as for snippets.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass

from .kbstore import KBStore, forgotten_in_any_manifest
from .manifest import Manifest

TRANSCRIPTS_DIR = "_raw/transcripts"
FATHOM_API_BASE = os.environ.get("FATHOM_API_BASE", "https://api.fathom.ai/external/v1")


class FathomError(Exception):
    pass


@dataclass(frozen=True)
class FathomCapture:
    status: str  # captured | duplicate | tombstoned
    path: str = ""
    title: str = ""
    rolled_back: bool = False  # write-then-delete due to a concurrent forget


def _api_key() -> str:
    key = os.environ.get("FATHOM_API_KEY", "")
    if not key:
        raise FathomError("FATHOM_API_KEY is not set — create one in Fathom settings")
    return key


def _get(path: str) -> dict:
    """GET one Fathom endpoint, normalizing every transport/decoding failure
    into FathomError so callers (capture_transcript, the CLI) handle one
    exception type — an unwrapped HTTPError/URLError/timeout would otherwise
    escape as a raw urllib/socket error and bypass the FathomError handling."""
    url = f"{FATHOM_API_BASE}{path}"
    req = urllib.request.Request(
        url, headers={"X-Api-Key": _api_key(), "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode()
    except urllib.error.HTTPError as e:
        # 4xx/5xx. NEVER echo the response body — a 5xx can stream a partial
        # transcript and this message reaches stderr. Status + path is enough to
        # diagnose; drain the body so the socket closes cleanly but discard it.
        try:
            e.read()
        except Exception:
            pass
        if e.code in (401, 403):
            raise FathomError(
                f"Fathom auth failed ({e.code}) — check FATHOM_API_KEY"
            ) from e
        raise FathomError(f"Fathom HTTP {e.code} for {path}") from e
    except urllib.error.URLError as e:
        # DNS/connection refused/TLS, and socket.timeout surfaces here too.
        raise FathomError(f"Fathom request to {url} failed: {e.reason}") from e
    except TimeoutError as e:
        raise FathomError(f"Fathom request to {url} timed out") from e
    try:
        return json.loads(raw)
    except (ValueError, json.JSONDecodeError) as e:
        # NEVER echo the body — it may carry transcript text, and FathomError
        # surfaces to stderr (cli.cmd_fathom). Identify it by length + hash only.
        digest = hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:12]
        raise FathomError(
            f"Fathom returned non-JSON for {path} "
            f"({len(raw)} bytes, sha256:{digest}): {e}") from e


def _meeting_date(data: dict) -> str | None:
    """Best-effort meeting date (YYYY-MM-DD) from the Fathom response. This is the
    AUTHORITATIVE chronology signal for a backfilled transcript whose meeting date
    may not appear anywhere in the title/body — without it, date resolution would
    fall back to ingestion day and break the design requirement that transcripts
    order by meeting date. Tries common field names at the top level and under a
    nested `meeting` object; tolerant of date or datetime forms.

    Only fields that UNAMBIGUOUSLY denote the meeting occurrence are accepted.
    `created_at` (an object/record creation timestamp) and a bare `date` (which
    could be a record date) are deliberately excluded — promoting an uncertain
    field to a HIGH-confidence meeting date is exactly the chronology error the
    design guards against. If none of these fields is present, return None and
    let date resolution fall back (content extraction → ingestion day)."""
    keys = ("scheduled_start_time", "started_at", "recording_start_time",
            "start_time", "meeting_date")
    sources = [data]
    nested = data.get("meeting")
    if isinstance(nested, dict):
        sources.append(nested)
    for src in sources:
        for key in keys:
            val = src.get(key)
            if isinstance(val, str) and len(val) >= 10:
                day = val[:10]
                try:
                    dt.date.fromisoformat(day)
                    return day
                except ValueError:
                    continue
    return None


def fetch_transcript(meeting_id: str) -> tuple[str, str, str | None]:
    """(title, transcript_text, meeting_date) for one meeting. meeting_date is the
    Fathom-known meeting day (YYYY-MM-DD) or None if the API didn't supply one."""
    data = _get(f"/meetings/{meeting_id}/transcript")
    title = str(data.get("title") or data.get("meeting_title") or meeting_id)
    segments = data.get("transcript") or data.get("segments") or []
    if isinstance(segments, str):
        text = segments
    else:
        lines = []
        for seg in segments:
            if not isinstance(seg, dict):
                # Tolerate a legacy/mixed shape where a segment is a bare string
                # — don't let seg.get(...) raise AttributeError past FathomError.
                lines.append(str(seg))
                continue
            speaker = seg.get("speaker", {})
            name = speaker.get("display_name") if isinstance(speaker, dict) else str(speaker)
            lines.append(f"{name or 'Unknown'}: {seg.get('text', '')}")
        text = "\n".join(lines)
    if not text.strip():
        raise FathomError(f"meeting {meeting_id}: empty transcript")
    return title, text, _meeting_date(data)


def capture_transcript(
    *,
    meeting_id: str,
    project: str,
    store: KBStore,
    manifest: Manifest,
    dynamo=None,
) -> FathomCapture:
    """Fetch + write into _raw/transcripts/ for the unified queue, and register
    pending-sync work (idempotently) so kb status / staleness guardrails see it.
    The file leads with header lines — including the Fathom-known MEETING DATE
    when available — so content-date extraction has an explicit anchor and a
    backfilled transcript orders by its meeting date, not the ingestion day."""
    title, text, meeting_date = fetch_transcript(meeting_id)
    header = f"Meeting transcript: {title}\nFathom meeting id: {meeting_id}"
    if meeting_date:
        # Explicit header date → content extraction resolves it HIGH-confidence,
        # the authoritative chronology signal for the transcript.
        header += f"\nMeeting date: {meeting_date}"
    body = f"{header}\n\n{text}"
    # IDENTITY is the MEETING — stable per meeting_id, NOT per content. A Fathom
    # correction/edit must REPLACE the prior transcript (the replacement cascade
    # retires its derived facts/chunks at the next sync), not fork a new immutable
    # doc that leaves stale facts live; and forgetting the meeting must block
    # EVERY future version, not just one text snapshot. So the path is keyed on
    # meeting_id alone; the transcript CONTENT is the revision (the body hash),
    # which drives 'replaced' classification at staging.
    meeting_key = hashlib.sha256(
        f"fathom:{meeting_id}".encode("utf-8", errors="replace")).hexdigest()
    body_hash = hashlib.sha256(body.encode("utf-8", errors="replace")).hexdigest()
    path = f"{TRANSCRIPTS_DIR}/{meeting_key[:16]}.txt"
    source_doc_id = f"kb://{path}"

    # Refuse a forgotten meeting BEFORE writing — the forgotten ENTRY on the
    # meeting-stable source_doc_id catches re-capture of this meeting regardless
    # of content edits; the content-tombstone is the generic secondary guard.
    if manifest.is_content_tombstoned(body_hash) or (
            (e := manifest.get(source_doc_id)) is not None and e.state == "forgotten"):
        return FathomCapture(status="tombstoned", title=title)

    def _register_pending() -> None:
        # Register unless THIS content is already processed. A correction (same
        # meeting, new body) leaves the entry `processed` but with a different
        # content_hash — it still needs a pending row so the replacement is
        # picked up. Idempotent; also recovers the write-but-no-pending crash.
        if dynamo is None:
            return
        entry = manifest.get(source_doc_id)
        if (entry is not None and entry.state == "processed"
                and entry.content_hash == f"sha256:{body_hash}"):
            return  # this exact content already ingested — no pending work
        dynamo.pending_add(
            project, source_doc_id,
            dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        )

    if store.read_text(path) == body:
        # Identical content already on disk → idempotent no-op.
        _register_pending()
        result = FathomCapture(status="duplicate", path=path, title=title)
    else:
        # New meeting OR a correction — overwrite the meeting's stable file; the
        # content change classifies as 'replaced' at the next sync.
        store.write_text(path, body)
        _register_pending()
        result = FathomCapture(status="captured", path=path, title=title)

    # Compare-after-write vs a concurrent `kb forget` (capture is lock-free):
    # reload the manifest and, if this content was tombstoned in the meantime,
    # undo our write so a late capture can't defeat the erasure. forget always
    # tombstones before deleting, so a reloaded tombstone means the file is ours.
    # Read EVERY manifest copy, NOT the lenient write-convergent one: under
    # divergent _manifest/ folders (the case the strict/lenient split exists for)
    # a racing forget's tombstone can live in a copy the lenient read skips.
    # Treat forgotten-in-ANY-copy as forgotten — the fail-safe direction for
    # erasure (roll back rather than risk resurrecting forgotten content).
    if forgotten_in_any_manifest(store, source_doc_id, body_hash):
        deleted = store.delete(path)
        if dynamo is not None:
            dynamo.pending_consume(project, source_doc_id)
            # Best-effort: consume only decrements the count; recompute fixes
            # oldest_detected. A transient failure is self-healing (next sync's
            # recompute reconciles), so don't let it error a lock-free capture.
            try:
                dynamo.pending_recompute_cursor(project)
            except Exception:
                pass
        return FathomCapture(status="tombstoned", title=title, path=path,
                             rolled_back=deleted)
    return result
