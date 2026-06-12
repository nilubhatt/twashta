"""Ingestion — idempotent, globally chronological, two-tier change detection.

ALL intake — Drive docs and captured snippets — stages into ONE queue sorted
by processing_order_date before anything is written: entity state must build
up in temporal order regardless of which door a document came through.

Pipeline per doc: cheap revision guard → export → content classification
(new / unchanged / metadata-only / replaced / forgotten) → date resolution
(two dates, two confidences) → envelope → [unified sort] → chunk file →
manifest entry. Re-running on an unchanged corpus performs one Drive listing
plus one snippet listing and nothing else.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable

from . import chunks as chunkmod
from . import embedded as embeddedmod
from . import manifest as manifestmod
from .dates import ContentDateExtractor, resolve
from .drive import DriveClient, DriveFile
from .events import Event, EventSink, NullSink
from .kbstore import KBStore, MANIFEST_PATH
from .manifest import Manifest, ManifestEntry
from .replacement import run_replacement

# More files than this sharing one upload day marks the batch as a bulk import:
# their Drive createdTime reflects upload, not creation — cap the confidence.
BULK_IMPORT_THRESHOLD = 5

SNIPPETS_DIR = "_raw/snippets"

# Folder-path components that mark a transcript folder (exact component match,
# not substring — so "Old-transcript-archive" matters by being a component,
# while a file merely named "non-transcript-notes.txt" does not misfire).
TRANSCRIPT_FOLDER_COMPONENTS = {"transcript", "transcripts", "fathom"}
TRANSCRIPT_NAME_SUFFIXES = (".transcript", ".vtt")

# Persist the manifest every K docs rather than every doc: a crash re-ingests
# at most K docs, which is idempotent (deterministic fingerprints/keys), and on
# a Drive-backed store this turns thousands of full-file writes into hundreds.
MANIFEST_CHECKPOINT_EVERY = 25


def _noop_abort() -> None:
    return None


class SyncLockLost(Exception):
    """Raised mid-sync when the lock heartbeat fails — abort before any further
    write, since another runner may now hold the lock."""


@dataclass
class IngestReport:
    scanned: int = 0
    ingested: list[str] = field(default_factory=list)
    unchanged: int = 0
    metadata_only: int = 0
    replaced: list[str] = field(default_factory=list)  # cascade ran inline
    forgotten_skipped: list[str] = field(default_factory=list)
    unextractable: list[str] = field(default_factory=list)
    # Tombstoned raw files self-healed (deleted) this run on a revision-retaining
    # backend — their bytes survive in Drive revisions/trash pending manual purge.
    manual_purge: list[str] = field(default_factory=list)
    # Docs whose KB state is current after this run — safe to consume from the
    # pending queue. Replaced (cascade not yet run) and unextractable docs are
    # deliberately absent: they remain pending.
    settled_doc_ids: set[str] = field(default_factory=set)

    def summary(self) -> str:
        return (
            f"scanned {self.scanned} · ingested {len(self.ingested)} · "
            f"unchanged {self.unchanged} · metadata-only {self.metadata_only} · "
            f"replaced(cascade run) {len(self.replaced)} · "
            f"tombstoned {len(self.forgotten_skipped)} · "
            f"unextractable {len(self.unextractable)}"
        )


@dataclass
class StagedDoc:
    """The bounded staging unit — metadata ONLY, never raw_text. Pass 1 writes
    each doc's chunk file to the KB store and records this; pass 2 sorts these
    by date and commits manifest + events. Peak memory is one doc's text at a
    time (in pass 1), not the whole corpus — the historical-backfill constraint."""
    source_doc_id: str
    source_revision_id: str
    source_fingerprint: str
    content_hash: str  # raw content hash (md5:/sha256:) — for forget's content tombstone
    doc_type: str
    project: str
    source_capture_method: str
    processing_order_date: str
    processing_order_confidence: str
    processing_order_source: str
    document_event_date: str
    document_event_confidence: str
    document_event_source: str
    date_note: str
    chunk_file: str
    chunk_ids: list[str]
    subject: str
    is_replacement: bool


def classify_doc_type(f: DriveFile, source_folder: str) -> str:
    name = f.name.lower()
    # The file's own folder path inside the source tree is the strong signal:
    # a file under Transcripts/ is a transcript even when its name doesn't say
    # so — and transcript classification decides content-date queue ordering.
    # Match exact path COMPONENTS, never raw substring.
    components = {
        c for c in f"{source_folder}/{getattr(f, 'folder_path', '')}".lower().split("/") if c
    }
    if components & TRANSCRIPT_FOLDER_COMPONENTS:
        return "meeting_transcript"
    if name.endswith(TRANSCRIPT_NAME_SUFFIXES) or "fathom" in name.split():
        return "meeting_transcript"
    if f.mime_type == "application/vnd.google-apps.presentation":
        return "slide_deck"
    return "doc"


def load_manifest(store: KBStore) -> Manifest:
    # STRICT read: the manifest is the one mutable canonical file where duplicate
    # divergence = lost tombstones. Fail closed (→ `kb repair-manifest`) rather
    # than silently pick one copy. (Lenient reads elsewhere — incl. mutable
    # transcripts — resolve to the write-convergent copy instead of bricking.)
    text = store.read_text(MANIFEST_PATH, strict=True)
    return Manifest.loads(text) if text else Manifest()


def save_manifest(store: KBStore, m: Manifest) -> None:
    store.write_text(MANIFEST_PATH, m.dumps())


# ---------------------------------------------------------------- staging

def _stage_drive(
    *,
    project: str,
    drive: DriveClient,
    folder_id: str,
    source_folder_name: str,
    m: Manifest,
    store: KBStore,
    extract_content_date: ContentDateExtractor,
    report: IngestReport,
    abort_check=_noop_abort,
) -> list[StagedDoc]:
    files = drive.list_folder(folder_id)
    report.scanned += len(files)

    day_counts = Counter(f.created_time[:10] for f in files if f.created_time)
    bulk_days = {day for day, n in day_counts.items() if n >= BULK_IMPORT_THRESHOLD}

    # Tier 1: cheap revision guard — no export for unchanged docs.
    candidates: list[DriveFile] = []
    for f in files:
        if m.cheap_guard_skip(f.source_doc_id, f.revision_id):
            report.unchanged += 1
            report.settled_doc_ids.add(f.source_doc_id)
        else:
            candidates.append(f)

    staged: list[StagedDoc] = []
    for f in candidates:
        abort_check()  # stop staging (incl. chunk writes) the moment the lock is lost
        text, raw_bytes = drive.fetch_content(f)
        if text is None:
            report.unextractable.append(f"{f.name} ({f.mime_type})")
            continue
        content_hash = drive.content_hash(f, text)
        classification = m.classify_content(f.source_doc_id, content_hash, f.revision_id)

        if classification == "forgotten":
            report.forgotten_skipped.append(f.name)
            report.settled_doc_ids.add(f.source_doc_id)  # tombstoned = final state
            continue
        if classification == "unchanged":
            report.unchanged += 1
            report.settled_doc_ids.add(f.source_doc_id)
            continue
        if classification == "metadata_only":
            m.advance_last_seen(f.source_doc_id, f.revision_id)
            report.metadata_only += 1
            report.settled_doc_ids.add(f.source_doc_id)
            continue
        doc_type = classify_doc_type(f, source_folder_name)
        dates = resolve(
            doc_type=doc_type,
            raw_text=text,
            embedded_created=(
                embeddedmod.embedded_created(raw_bytes, f.mime_type) if raw_bytes else None
            ),
            drive_created=f.created_time[:10] if f.created_time else None,
            bulk_import=f.created_time[:10] in bulk_days if f.created_time else False,
            extract_content_date=extract_content_date,
        )
        staged.append(_spool(
            store=store, source_doc_id=f.source_doc_id, revision=f.revision_id,
            content_hash=content_hash, doc_type=doc_type, project=project,
            capture_method="drive_native", dates=dates, text=text, subject=f.name,
            is_replacement=(classification == "replaced"), abort_check=abort_check,
        ))
    return staged


def _spool(
    *, store: KBStore, source_doc_id: str, revision: str, content_hash: str,
    doc_type: str, project: str, capture_method: str, dates, text: str,
    subject: str, is_replacement: bool, abort_check=_noop_abort,
) -> StagedDoc:
    """Pass 1: write this doc's revision-addressed chunk file now and return
    metadata only — `text` is dropped when this returns, bounding memory to one
    doc at a time. For a replacement this writes the NEW revision's file (a
    distinct path from the old revision's); the old file is retired by the
    caller only after pass 2 advances + persists the manifest pointer, so a
    concurrent reader never sees new text under an old manifest entry.

    The chunk file is a lock-protected Drive knowledge artifact (design §"Global
    sync lock"), so the write is gated by `abort_check()`: a runner that has lost
    its lease stops here rather than writing chunk files. Because the heartbeat
    detects loss within LEASE/2 (≤30s) and the next runner can only acquire after
    the full 60s lease expiry, a losing runner always aborts staging well before
    the winner writes.

    Crash-window note: the chunk file lands in pass 1 but the manifest entry is
    committed in pass 2, so a crash between them can leave an orphan revision
    file with no manifest entry. It is harmless — the next sync re-detects `new`/
    `replaced` and re-spools the identical (deterministic) chunk, and `kb forget`
    wipes the whole per-doc chunk directory regardless of which revisions exist,
    so no orphan raw text is ever unreachable."""
    abort_check()  # do not write a Drive artifact if the lease was lost
    chunk_file = chunkmod.chunk_file_name(source_doc_id, revision)
    doc_chunks = chunkmod.split(source_doc_id, text)
    store.write_text(chunk_file, chunkmod.to_jsonl(doc_chunks))
    return StagedDoc(
        source_doc_id=source_doc_id,
        source_revision_id=revision,
        source_fingerprint=manifestmod.content_fingerprint(source_doc_id, content_hash),
        content_hash=content_hash,
        doc_type=doc_type,
        project=project,
        source_capture_method=capture_method,
        processing_order_date=dates.processing_order_date,
        processing_order_confidence=dates.processing_order_confidence.value,
        processing_order_source=dates.processing_order_source,
        document_event_date=dates.document_event_date,
        document_event_confidence=dates.document_event_confidence.value,
        document_event_source=dates.document_event_source,
        date_note=dates.date_note,
        chunk_file=chunk_file,
        chunk_ids=[c.chunk_id for c in doc_chunks],
        subject=subject,
        is_replacement=is_replacement,
    )


def _stage_kb_intake(
    *,
    project: str,
    store: KBStore,
    m: Manifest,
    extract_content_date: ContentDateExtractor,
    report: IngestReport,
    today: str,
    intake_dir: str,
    capture_method: str,
    doc_type_for: Callable[[str], str],
    abort_check=_noop_abort,
) -> list[StagedDoc]:
    """Stage one KB-owned intake area (_raw/snippets, _raw/transcripts).

    Snippets are content-addressed (their filename is the content hash), so the
    same source_doc_id never sees changed content — they are effectively
    immutable and never classify as 'replaced'. Fathom transcripts, by contrast,
    are keyed on a STABLE per-meeting path: a Fathom correction overwrites the
    file, so the SAME source_doc_id sees new content → classify_content returns
    'replaced' → the replacement cascade retires the prior revision's
    facts/chunks. The content hash is the content revision for both."""
    names = store.list_names(intake_dir)
    report.scanned += len(names)
    staged: list[StagedDoc] = []

    for name in names:
        abort_check()  # stop staging (incl. chunk writes) the moment the lock is lost
        path = f"{intake_dir}/{name}"
        text = store.read_text(path)
        if text is None:
            continue
        content_hash = manifestmod.text_hash(text)
        source_doc_id = f"kb://{path}"

        def _drop_tombstoned() -> None:
            # Self-heal: a lock-free capture that crashed after writing but before
            # its compare-after-write rollback can leave a tombstoned KB-owned raw
            # file on disk. Sync owns this intake area and holds the lock, so it
            # DELETES the file here (raw text must never persist past a forget),
            # not merely skip it. The pending row is consumed at finalization
            # because the doc is marked settled.
            abort_check()
            # RECORD-BEFORE-DELETE (mirrors forget's discipline): on a
            # revision-retaining backend the delete leaves Drive revisions/trash
            # behind, so the manual-purge obligation must be DURABLE before the
            # destructive delete — else a crash after delete loses it forever (the
            # file is gone, so the next sync can't even see it to re-record it).
            # The file exists here (we just read it under the lock), so the delete
            # will remove it; persisting the obligation first is the safe order.
            if getattr(store, "retains_deleted_revisions", False):
                m.queue_manual_purge(path)
                save_manifest(store, m)  # durable before the irreversible delete
                report.manual_purge.append(path)
            store.delete(path)
            report.forgotten_skipped.append(name)
            report.settled_doc_ids.add(source_doc_id)

        if m.is_content_tombstoned(content_hash):
            _drop_tombstoned()
            continue
        # The content hash IS the content revision: a stable-path doc (Fathom
        # transcript) whose content changed classifies as 'replaced'; a
        # content-addressed doc (snippet) only ever sees 'new'/'unchanged'.
        rev = f"sha256:{content_hash}"
        classification = m.classify_content(source_doc_id, rev, rev)
        if classification in ("unchanged", "metadata_only"):
            report.unchanged += 1
            report.settled_doc_ids.add(source_doc_id)
            continue
        if classification == "forgotten":
            _drop_tombstoned()
            continue

        doc_type = doc_type_for(text)
        dates = resolve(
            doc_type=doc_type,  # content-ordered: header/body date drives queue position
            raw_text=text,
            embedded_created=None,
            drive_created=None,
            bulk_import=False,
            extract_content_date=extract_content_date,
            today=today,
        )
        staged.append(_spool(
            store=store, source_doc_id=source_doc_id, revision=rev,
            content_hash=rev, doc_type=doc_type, project=project,
            capture_method=capture_method, dates=dates, text=text, subject=name,
            is_replacement=(classification == "replaced"), abort_check=abort_check,
        ))
    return staged


# ---------------------------------------------------------------- writing

def _commit_staged(
    staged: list[StagedDoc],
    *,
    m: Manifest,
    store: KBStore,
    report: IngestReport,
    events: EventSink,
    replacement_hooks: dict | None,
    replacement_run_store=None,
    replacement_run_loader=None,
    abort_check=_noop_abort,
    log=print,
) -> None:
    """Pass 2: one globally chronological pass committing manifest + events.
    No raw_text and no chunk writes here (pass 1 already wrote chunk files) —
    so memory is bounded and the order-sensitive record is written in date order.
    abort_check() runs before every write group so a lost sync lock stops the
    critical section immediately, not just at the next doc boundary.

    Old-revision chunk files of replaced docs are QUEUED into the manifest's GC
    list (`queue_chunk_gc`) — persisted atomically with the pointer advance — so
    the caller can drain (delete) them after the save. Queuing in the manifest
    rather than returning a transient list is what makes retirement crash-safe:
    once the pointer advances the cheap guard skips the doc forever, so an
    un-persisted retirement would orphan prior-revision raw text permanently."""
    staged.sort(key=lambda sd: (sd.processing_order_date, sd.source_doc_id))
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    for idx, sd in enumerate(staged, start=1):
        abort_check()  # before this doc's write group
        # The old chunk file to retire is whatever the EXISTING manifest entry
        # records — the authoritative path, captured before record_processed
        # overwrites it. Using the recorded path (not a recomputed one) retires
        # legacy flat paths too, and never depends on the path scheme matching.
        old_chunk_file = None
        if sd.is_replacement:
            prior = m.get(sd.source_doc_id)
            old_chunk_file = prior.chunk_file if prior else None
            # The SOURCE_REPLACED cascade runs the retirement registry, advances
            # the content revision, and emits the event. The new chunk file was
            # written in pass 1; the cascade no longer needs raw_text. The run
            # record makes a crashed cascade resume mid-checklist; abort_check is
            # threaded in so lock loss stops it between checkpoints.
            run_replacement(
                staged=sd, manifest=m, events=events,
                hooks=replacement_hooks,
                run_store=replacement_run_store,
                run_loader=replacement_run_loader,
                abort_check=abort_check,
            )
        m.record_processed(ManifestEntry(
            source_doc_id=sd.source_doc_id,
            source_fingerprint=sd.source_fingerprint,
            content_hash=sd.content_hash,
            last_seen_drive_revision_id=sd.source_revision_id,
            # Must equal source_revision_id: run_replacement (above) read the
            # PRIOR processed_content_revision_id as the cascade's old revision
            # before this overwrite — keep this line in sync with that contract.
            processed_content_revision_id=sd.source_revision_id,
            processing_order_date=sd.processing_order_date,
            processing_order_confidence=sd.processing_order_confidence,
            processing_order_source=sd.processing_order_source,
            document_event_date=sd.document_event_date,
            document_event_confidence=sd.document_event_confidence,
            document_event_source=sd.document_event_source,
            date_note=sd.date_note,
            doc_type=sd.doc_type,
            project=sd.project,
            chunk_file=sd.chunk_file,
            chunk_ids=sd.chunk_ids,
            processed_at=now,
        ))
        # Queue the old chunk file for retirement now that the new entry (and its
        # new chunk_file pointer) is recorded — guarded on the recorded paths so
        # an unchanged path is never queued for its own deletion.
        if old_chunk_file and old_chunk_file != sd.chunk_file:
            m.queue_chunk_gc(old_chunk_file)
        report.ingested.append(sd.subject)
        if sd.is_replacement:
            report.replaced.append(sd.subject)
        report.settled_doc_ids.add(sd.source_doc_id)
        events.emit(Event(
            event_type="DOC_INGESTED",
            project=sd.project,
            entity="doc",
            # Deterministic key: a crash after this emit but before the manifest
            # save re-processes the doc, and the re-emit no-ops instead of
            # logging a duplicate. New revision → new key → new event.
            idempotency_key=f"DOC_INGESTED#{sd.source_doc_id}#{sd.source_revision_id}",
            detail={
                "source_doc_id": sd.source_doc_id,
                "doc_type": sd.doc_type,
                "capture": sd.source_capture_method,
                "processing_order_date": sd.processing_order_date,
                "document_event_date": sd.document_event_date,
                "replaced_prior_revision": sd.is_replacement,
            },
        ))
        log(f"  ingested: {sd.subject} [{sd.doc_type}] "
            f"order={sd.processing_order_date}({sd.processing_order_confidence}) "
            f"event={sd.document_event_date}({sd.document_event_confidence})"
            + (" [replaced prior revision]" if sd.is_replacement else ""))
        if idx % MANIFEST_CHECKPOINT_EVERY == 0:
            abort_check()  # before the checkpoint write
            save_manifest(store, m)  # periodic checkpoint; final save below


# ---------------------------------------------------------------- entrypoints

def run_ingest(
    *,
    project: str,
    store: KBStore,
    extract_content_date: ContentDateExtractor,
    drive: DriveClient | None = None,
    folder_id: str | None = None,
    source_folder_name: str = "",
    include_snippets: bool = True,
    events: EventSink | None = None,
    replacement_hooks: dict | None = None,
    replacement_run_store=None,
    replacement_run_loader=None,
    abort_check=_noop_abort,
    log=print,
) -> IngestReport:
    """The unified intake: stage every source, sort once, write in order."""
    from .fathom import TRANSCRIPTS_DIR
    from .feed import detect_snippet_type

    events = events or NullSink()
    report = IngestReport()
    m = load_manifest(store)
    today = dt.date.today().isoformat()

    staged: list[StagedDoc] = []
    if drive is not None and folder_id:
        staged += _stage_drive(
            project=project, drive=drive, folder_id=folder_id,
            source_folder_name=source_folder_name, m=m, store=store,
            extract_content_date=extract_content_date, report=report,
            abort_check=abort_check,
        )
    if include_snippets:
        staged += _stage_kb_intake(
            project=project, store=store, m=m,
            extract_content_date=extract_content_date, report=report, today=today,
            intake_dir=SNIPPETS_DIR, capture_method="pasted_snippet",
            doc_type_for=lambda text: (
                "email" if detect_snippet_type(text) == "email" else "snippet"
            ),
            abort_check=abort_check,
        )
        staged += _stage_kb_intake(
            project=project, store=store, m=m,
            extract_content_date=extract_content_date, report=report, today=today,
            intake_dir=TRANSCRIPTS_DIR, capture_method="fathom_api",
            doc_type_for=lambda text: "meeting_transcript",
            abort_check=abort_check,
        )

    _commit_staged(
        staged, m=m, store=store, report=report, events=events,
        replacement_hooks=replacement_hooks,
        replacement_run_store=replacement_run_store,
        replacement_run_loader=replacement_run_loader,
        abort_check=abort_check, log=log)
    abort_check()  # before the final manifest save
    save_manifest(store, m)
    # Drain the chunk-GC queue: retire replaced docs' OLD-revision chunk files
    # only now that the manifest pointer is durable on the NEW revision (so a
    # reader never lands on an entry pointing at a deleted file). The queue is
    # persisted in the manifest, so this also reclaims orphans left by a prior
    # run that crashed mid-drain — deleting an already-gone file is a no-op.
    pending = m.pending_chunk_gc()
    if pending:
        for path in pending:
            abort_check()
            store.delete(path)
        m.clear_chunk_gc()
        abort_check()  # before persisting the cleared queue
        save_manifest(store, m)
    return report


def ingest_snippets(
    *,
    project: str,
    store: KBStore,
    extract_content_date: ContentDateExtractor,
    log=print,
) -> IngestReport:
    """Snippets-only intake (used when no Drive folder is configured)."""
    return run_ingest(
        project=project, store=store, extract_content_date=extract_content_date,
        drive=None, folder_id=None, include_snippets=True, log=log,
    )
