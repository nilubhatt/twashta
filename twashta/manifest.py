"""Processed-docs manifest — idempotency ledger and doc-entity index.

Lives at twashta-kb/_manifest/processed_docs.json in Drive, written only by
the lock-holding sync. Each entry carries:

- Idempotency: source_fingerprint plus TWO revision fields. Conflating them
  breaks cleanup: last_seen_drive_revision_id advances on metadata-only edits
  (rename, permissions, comments); processed_content_revision_id is the
  revision facts/chunks/signals were extracted from and advances ONLY when a
  replacement cascade completes.
- Doc-entity index: entities/participants/topics + both dates — what backs
  the investigation date-window sweep without inventing a query layer.
- Tombstones: state=forgotten entries (keyed by content hash for pre-ingest
  forgets) so re-detection or re-paste cannot resurrect forgotten content.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, asdict
from typing import Any

SCHEMA_VERSION = 6


def content_fingerprint(source_doc_id: str, content_hash: str) -> str:
    return "sha256:" + hashlib.sha256(f"{source_doc_id}:{content_hash}".encode()).hexdigest()


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


@dataclass
class ManifestEntry:
    source_doc_id: str
    state: str = "processed"  # processed | forgotten
    source_fingerprint: str = ""
    # The raw content hash in the form classify_content/is_content_tombstoned
    # check (md5:/sha256: for Drive, sha256:<hex> for KB intake). Retained
    # SEPARATELY from source_fingerprint (which folds in the doc id and is not
    # reversible) so `kb forget` can content-tombstone the doc — blocking the
    # SAME content re-entering under a new doc id (e.g. a re-upload).
    content_hash: str = ""
    last_seen_drive_revision_id: str = ""
    processed_content_revision_id: str = ""
    processing_order_date: str = ""
    processing_order_confidence: str = "LOW"
    processing_order_source: str = ""   # content_extracted | file_metadata | drive_created_time | ingestion_time
    document_event_date: str = ""
    document_event_confidence: str = "LOW"
    document_event_source: str = ""     # content_extracted | fallback_processing_order
    # Why these dates were chosen (e.g. the extractor's note on where it found
    # the date) — provenance for chronology and conflict decisions, so review can
    # see the basis without re-extracting.
    date_note: str = ""
    doc_type: str = ""
    project: str = ""
    entities: list[str] = field(default_factory=list)
    participants: list[str] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)
    chunk_file: str = ""
    chunk_ids: list[str] = field(default_factory=list)  # direct index into the jsonl
    pinecone_chunk_ids: list[str] = field(default_factory=list)
    summary_path: str = ""
    processed_at: str = ""


class Manifest:
    def __init__(self, data: dict[str, Any] | None = None):
        data = data or {}
        self.version: int = int(data.get("version", SCHEMA_VERSION))
        self._entries: dict[str, ManifestEntry] = {
            doc_id: ManifestEntry(**{**{"source_doc_id": doc_id}, **fields})
            for doc_id, fields in data.get("files", {}).items()
        }
        # Pre-ingest forget tombstones, keyed by raw content hash (no doc id yet).
        self._content_tombstones: set[str] = set(data.get("content_tombstones", []))
        # Old-revision chunk files awaiting retirement. Queued (and persisted
        # atomically with the pointer advance) when a replacement supersedes a
        # revision, drained after the manifest save. Surviving a crash here is
        # the whole point: the cheap guard skips an advanced doc forever, so a
        # retirement that isn't durably queued would orphan prior-revision raw
        # text permanently — this list makes the next sync reclaim it.
        self._pending_chunk_gc: list[str] = list(data.get("pending_chunk_gc", []))
        # Raw files DELETED out-of-band (a capture rollback or sync self-heal of a
        # tombstoned orphan) on a revision-retaining backend (Drive). The bytes
        # are gone from the live tree but survive in Drive revisions/trash until
        # the owner purges them — recorded so `kb status` can surface the manual
        # purge obligation the design promises (forget prints its own checklist;
        # these deletes happen outside forget and would otherwise be silent).
        self._pending_manual_purge: list[str] = list(data.get("pending_manual_purge", []))

    # ---- serialization ----
    @classmethod
    def loads(cls, text: str) -> "Manifest":
        return cls(json.loads(text) if text.strip() else {})

    def dumps(self) -> str:
        return json.dumps(
            {
                "version": self.version,
                "files": {
                    doc_id: {k: v for k, v in asdict(e).items() if k != "source_doc_id"}
                    for doc_id, e in sorted(self._entries.items())
                },
                "content_tombstones": sorted(self._content_tombstones),
                # Sorted, not insertion-ordered: these are dedup'd work queues
                # with no order semantics, and canonical (sorted) serialization
                # means two semantically-equal manifests are BYTE-equal — so the
                # Drive divergence check never false-positives on mere ordering.
                "pending_chunk_gc": sorted(set(self._pending_chunk_gc)),
                "pending_manual_purge": sorted(set(self._pending_manual_purge)),
            },
            indent=1,
        )

    @classmethod
    def reconcile(cls, copies: list["Manifest"]) -> "Manifest":
        """Conservative UNION merge of divergent duplicate manifests (the Drive
        `--no-lock` race). The invariant is erasure must never REGRESS: union all
        content tombstones, and `forgotten` always wins over `processed` for a
        doc id — so no merge can resurrect content that any copy forgot. Work
        queues (`pending_chunk_gc`, `pending_manual_purge`) union too. For two
        `processed` entries of the same doc, keep the later `processed_at` (the
        idempotency ledger re-converges on the next sync via the content hash
        regardless, so this only affects which cheap-guard revision is recorded)."""
        merged = cls()
        for m in copies:
            merged._content_tombstones |= m._content_tombstones
            for p in m._pending_chunk_gc:
                if p not in merged._pending_chunk_gc:
                    merged._pending_chunk_gc.append(p)
            for p in m._pending_manual_purge:
                if p not in merged._pending_manual_purge:
                    merged._pending_manual_purge.append(p)
            for doc_id, e in m._entries.items():
                cur = merged._entries.get(doc_id)
                if cur is None:
                    merged._entries[doc_id] = e
                elif cur.state == "forgotten":
                    continue  # forgotten is sticky — never overwrite with processed
                elif e.state == "forgotten":
                    merged._entries[doc_id] = e  # forgotten wins
                elif (e.processed_at or "") > (cur.processed_at or ""):
                    merged._entries[doc_id] = e
        return merged

    # ---- idempotency decisions (the two-tier check) ----
    def cheap_guard_skip(self, source_doc_id: str, drive_revision_id: str) -> bool:
        """Tier 1: skip without export when Drive's revision matches last-seen."""
        e = self._entries.get(source_doc_id)
        return bool(e) and e.state == "processed" and e.last_seen_drive_revision_id == drive_revision_id

    def classify_content(self, source_doc_id: str, content_hash: str, drive_revision_id: str) -> str:
        """Tier 2, after export. Returns one of:
        'new'            — never processed
        'forgotten'      — tombstoned; must not be (re)ingested
        'metadata_only'  — content unchanged; advance last_seen and skip
        'replaced'       — genuine content change; run the replacement cascade
        'unchanged'      — fingerprint matches and revision already current
        """
        if content_hash in self._content_tombstones:
            return "forgotten"
        e = self._entries.get(source_doc_id)
        if e is None:
            return "new"
        if e.state == "forgotten":
            return "forgotten"
        fp = content_fingerprint(source_doc_id, content_hash)
        if fp == e.source_fingerprint:
            if e.last_seen_drive_revision_id == drive_revision_id:
                return "unchanged"
            return "metadata_only"
        return "replaced"

    def advance_last_seen(self, source_doc_id: str, drive_revision_id: str) -> None:
        self._entries[source_doc_id].last_seen_drive_revision_id = drive_revision_id

    def old_content_revision(self, source_doc_id: str) -> str:
        """What the replacement cascade sweeps — never last_seen."""
        return self._entries[source_doc_id].processed_content_revision_id

    # ---- entry lifecycle ----
    def record_processed(self, entry: ManifestEntry) -> None:
        self._entries[entry.source_doc_id] = entry

    def complete_replacement(self, source_doc_id: str, new_revision_id: str) -> None:
        """Called only when the replacement cascade's run item is complete."""
        e = self._entries[source_doc_id]
        e.processed_content_revision_id = new_revision_id
        e.last_seen_drive_revision_id = new_revision_id

    def queue_chunk_gc(self, chunk_file: str) -> None:
        """Mark an old-revision chunk file for retirement. Persisted with the
        manifest (atomically with the pointer advance), drained after the save."""
        if chunk_file and chunk_file not in self._pending_chunk_gc:
            self._pending_chunk_gc.append(chunk_file)

    def pending_chunk_gc(self) -> list[str]:
        return list(self._pending_chunk_gc)

    def clear_chunk_gc(self) -> None:
        self._pending_chunk_gc.clear()

    def queue_manual_purge(self, path: str) -> None:
        """Record a raw file deleted out-of-band on a revision-retaining backend,
        so `kb status` can surface the manual Drive revision/trash purge."""
        if path and path not in self._pending_manual_purge:
            self._pending_manual_purge.append(path)

    def pending_manual_purge(self) -> list[str]:
        return list(self._pending_manual_purge)

    def ack_manual_purge(self, path: str | None = None) -> None:
        """Drop a manual-purge obligation the operator has completed — one path,
        or all when path is None."""
        if path is None:
            self._pending_manual_purge.clear()
        elif path in self._pending_manual_purge:
            self._pending_manual_purge.remove(path)

    def mark_forgotten(self, source_doc_id: str) -> None:
        e = self._entries.get(source_doc_id) or ManifestEntry(source_doc_id=source_doc_id)
        forgotten = ManifestEntry(source_doc_id=source_doc_id, state="forgotten",
                                  project=e.project)
        self._entries[source_doc_id] = forgotten

    def tombstone_content(self, content_hash: str) -> None:
        """Pre-ingest forget: block this exact content from future ingestion.
        Callers must pass the same form is_content_tombstoned/classify_content
        will check — bare sha256 hex for snippets, prefixed for Drive docs."""
        self._content_tombstones.add(content_hash)

    def is_content_tombstoned(self, content_hash: str) -> bool:
        return content_hash in self._content_tombstones

    # ---- doc-entity index (investigation date-window sweep) ----
    def get(self, source_doc_id: str) -> ManifestEntry | None:
        return self._entries.get(source_doc_id)

    def entries(self) -> list[ManifestEntry]:
        return [e for e in self._entries.values() if e.state == "processed"]

    def sweep(
        self,
        *,
        entities: set[str],
        date_from: str | None = None,
        date_to: str | None = None,
        project: str | None = None,
    ) -> list[ManifestEntry]:
        """Every processed doc mentioning any of the entities in the window —
        one in-memory filter over the manifest, no query layer."""
        out = []
        for e in self.entries():
            if project and e.project != project:
                continue
            mentioned = entities & (set(e.entities) | set(e.participants) | set(e.topics))
            if not mentioned:
                continue
            d = e.document_event_date or e.processing_order_date
            if date_from and d < date_from:
                continue
            if date_to and d > date_to:
                continue
            out.append(e)
        out.sort(key=lambda e: e.document_event_date or e.processing_order_date)
        return out
