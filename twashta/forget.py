"""`kb forget --source` — the right-to-forget cascade.

Deleting the source file is not deletion: a doc fans out into chunk text, raw
intake files, vectors, facts, conflicts, actions, signals, a summary, a manifest
entry, pending-queue rows, and an event trail. Forgetting must retire every
derived artifact that ACTUALLY EXISTS for the doc.

Same registry discipline as the replacement cascade (see [[replacement]]): the
Phase-1 stores (facts, conflicts, actions, signals, summary, vectors) are a hook
registry — each retires for real only if a handler is registered; with no live
store the step is recorded `na:no_store` (not applicable, genuinely vacuous —
no such artifact was ever produced). The concrete artifacts that exist in this
build are retired directly: the chunk file, the KB-owned raw intake file, the
pending row, the manifest entry (→ tombstone), and the DOC_FORGOTTEN event.

Two entry conditions:
- **Pre-ingest forget** (no processed manifest entry): a captured snippet or
  transcript forgotten before any sync touched it. The raw file and pending row
  may exist; nothing downstream does. Delete those, tombstone the content hash so
  a re-paste cannot resurrect it, and stop.
- **Full forget** (a processed doc): run the registry + delete the concrete
  artifacts + tombstone + event.

Every step is idempotent, so a crashed forget converges on re-run; an optional
run record (forget_run#<doc>) gives an audit trail and skips completed steps.

What this CANNOT reach is stated honestly to the caller via a returned purge
checklist — Drive keeps old revisions and trashed files under its own retention,
so true purge of the listed files needs a manual revision-purge / empty-trash by
the file owner (design §15)."""

from __future__ import annotations

import datetime as dt
from dataclasses import asdict, dataclass, field, fields
from typing import Callable

from . import chunks as chunkmod
from . import manifest as manifestmod
from .events import Event, EventSink
from .kbstore import KBStore
from .manifest import Manifest

# Phase-1 retirement hook points, in cascade order (facts FIRST — Tier 0
# retrieval reads facts before anything else). Each receives (source_doc_id).
HOOK_NAMES = (
    "facts",                # step 1: fact versions deleted, current pointer vacated
    "conflicts",            # step 2: held-side conflicts discarded
    "materialized_actions", # step 2b: provenance removed; zero-source actions → review
    "pinecone_vectors",     # step 3: per-doc vectors deleted
    "summary",              # step 5: summary file deleted, entity pages recompiled
    "residual_signals",     # step 5b: the doc's signal rows deleted (not left to TTL)
)

ForgetHook = Callable[[str], None]  # (source_doc_id)

RAW_INTAKE_PREFIX = "kb://"


@dataclass
class ForgetRun:
    source_doc_id: str
    pre_ingest: bool = False
    steps_done: list[str] = field(default_factory=list)
    # Files whose deletion the user must follow up on with a manual Drive
    # revision-purge / empty-trash. Recorded BEFORE each delete and persisted, so
    # a crash after deletion but before the user sees output still surfaces the
    # paths on resume (a rebuilt-from-delete-return checklist would be empty —
    # the files are already gone). NOTE: the resume guarantee needs a `run_store`
    # (the Drive/Dynamo path); on `--local-kb` (no run_store) the checklist isn't
    # persisted, but that path has no surviving Drive revisions to chase, so a
    # resumed local forget loses nothing actionable.
    purge_checklist: list[str] = field(default_factory=list)
    # Whether a content tombstone was persisted (raw-file hash for KB intake, or
    # entry.content_hash for an external Drive doc). Tracked on the RUN, not a
    # transient local, so a resumed forget that already tombstoned still reports
    # it accurately in the DOC_FORGOTTEN audit event (GDPR erasure evidence).
    content_tombstoned: bool = False
    # Whether a registered redact_events hook actually rewrote events. Tracked on
    # the RUN (like content_tombstoned) so a resume that already ran the hook
    # before crashing still reports events_redacted accurately in DOC_FORGOTTEN,
    # rather than re-deriving false from a transient local on the resumed pass.
    events_redacted: bool = False
    complete: bool = False

    def has(self, step: str) -> bool:
        return any(s == step or s.startswith(f"{step}:") for s in self.steps_done)

    def to_item(self) -> dict:
        return asdict(self)

    @classmethod
    def from_item(cls, item: dict | None) -> "ForgetRun | None":
        if not item:
            return None
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in item.items() if k in names})


@dataclass(frozen=True)
class ForgetResult:
    status: str  # forgotten | pre_ingest_forgotten | already_forgotten
    purge_checklist: list[str] = field(default_factory=list)
    # True only when --redact-events actually rewrote content-bearing events.
    # False in Phase 0 (no such events exist yet) so the CLI never overclaims.
    events_redacted: bool = False


RunStore = Callable[[ForgetRun], None]
RunLoader = Callable[[str], ForgetRun | None]


def _noop_abort() -> None:
    return None


def _raw_path(source_doc_id: str) -> str | None:
    """The KB-owned raw intake path for a kb:// source, else None (external
    Drive originals are the user's files and are NEVER deleted)."""
    if source_doc_id.startswith(RAW_INTAKE_PREFIX):
        return source_doc_id[len(RAW_INTAKE_PREFIX):]
    return None


def run_forget(
    *,
    source_doc_id: str,
    project: str,
    manifest: Manifest,
    store: KBStore,
    events: EventSink,
    dynamo=None,
    hooks: dict[str, ForgetHook] | None = None,
    run_store: RunStore | None = None,
    run_loader: RunLoader | None = None,
    redact_events: bool = False,
    abort_check=_noop_abort,
    persist_manifest: Callable[[Manifest], None] = lambda m: None,
) -> ForgetResult:
    """Forget one source doc. Resumable + idempotent; returns the manual
    revision-purge checklist (files whose old Drive revisions survive deletion).

    `persist_manifest` is called to make a manifest mutation durable BEFORE the
    matching forget_run checkpoint advances past it — the resume invariant is
    that a checkpoint is never written ahead of an unpersisted manifest effect.
    Without it, a crash between a tombstone write and the deferred final save
    would let the resumed run skip re-tombstoning and resurrect the content."""
    hooks = hooks or {}
    entry = manifest.get(source_doc_id)

    # Load the run record BEFORE the already-forgotten short-circuit: a crash
    # between the manifest tombstone (step 6, persisted) and the DOC_FORGOTTEN
    # emit + completion (step 7) leaves the entry `forgotten` but the run
    # INCOMPLETE. Short-circuiting on the tombstone alone would skip the event
    # forever (design §15 requires the event-log step). So we only no-op when the
    # tombstone exists AND no run is mid-flight; otherwise we resume the run,
    # whose per-step guards skip the done work and fall straight to the emit.
    run = run_loader(source_doc_id) if run_loader else None

    if entry is not None and entry.state == "forgotten" and (run is None or run.complete):
        return ForgetResult(status="already_forgotten")

    if run is not None and not run.complete:
        pre_ingest = run.pre_ingest  # resume with the original classification
    else:
        pre_ingest = entry is None or entry.state != "processed"
        run = ForgetRun(source_doc_id=source_doc_id, pre_ingest=pre_ingest)

    def checkpoint(step: str) -> None:
        abort_check()
        if not run.has(step.split(":", 1)[0]):
            run.steps_done.append(step)
        if run_store:
            run_store(run)

    def record_for_purge(path: str) -> None:
        # Record (and persist) the path BEFORE deleting it, so a crash mid-delete
        # still surfaces it on resume — the file may already be gone, but the user
        # still needs to purge its surviving Drive revisions / trash. Only on a
        # revision-retaining backend (Drive): a local unlink leaves nothing
        # behind, so there is NO manual-purge obligation and the checklist must
        # stay empty (else local/dev forget misleadingly prints Drive purge
        # instructions for files that are simply gone).
        if not getattr(store, "retains_deleted_revisions", False):
            return
        if path not in run.purge_checklist:
            run.purge_checklist.append(path)
            if run_store:
                run_store(run)

    # ---- Steps 1–5b: Phase-1 retirement registry (skipped on pre-ingest:
    # nothing downstream was ever produced for an unprocessed doc).
    #
    # PHASE-1 NOTE: unlike chunk_delete/raw_delete below (deliberately UNGUARDED
    # so they re-run on resume and reclaim crash-window artifacts), these hooks
    # are still `run.has`-guarded and SKIP on resume. That is safe only while they
    # are `na:no_store` (no live store, nothing to create). When a real hook store
    # lands (facts/conflicts/actions/vectors/summary), a crash-window recapture +
    # racing sync could re-create that artifact AFTER the guarded hook
    # checkpointed, and resume would NOT reclaim it — the exact resurrection the
    # delete re-run closes for chunks/raw. So each live hook must EITHER re-run on
    # resume (drop the guard, require idempotency) OR rely on the tombstone-last
    # ordering + content tombstone to refuse recapture before the artifact can be
    # created. Don't ship a live hook here without resolving this. ----
    if not pre_ingest:
        for name in HOOK_NAMES:
            if run.has(name):
                continue
            hook = hooks.get(name)
            if hook is not None:
                abort_check()  # do not mutate retirement state if the lease was lost
                hook(source_doc_id)
                checkpoint(name)
            else:
                checkpoint(f"{name}:na:no_store")

    # ---- Step 3/4/4b: concrete artifact deletion (raw text is a deletion
    # surface, not just the vectors pointing at it). Wipe the WHOLE per-doc chunk
    # directory: revision-addressed files mean a doc can have several, and a
    # crashed sync can leave an orphan revision file with no manifest entry —
    # listing the deterministic directory catches every one regardless of which
    # revisions exist (no need to know them).
    #
    # This is NOT guarded by `run.has("chunk_delete")` — it RE-RUNS on every
    # resume (it is idempotent: deleting a gone file is a no-op). That is the
    # erasure backstop for the crash window: the tombstone is written LAST, so if
    # forget crashes mid-cascade the entry is still un-forgotten and a lock-free
    # recapture + racing sync can create a NEW chunk; re-running the dir-wipe on
    # resume reclaims it (a checkpoint-skipped delete would strand it). Because
    # this runs before the tombstone, it always sees the ORIGINAL entry (with its
    # chunk_file, incl. a legacy flat path), never a post-tombstone stub. ----
    chunk_dir = chunkmod.chunk_dir(source_doc_id)
    targets = [f"{chunk_dir}/{name}" for name in store.list_names(chunk_dir)]
    # Also the manifest's recorded chunk_file (authoritative): a legacy flat
    # path written before revision-addressing lives OUTSIDE the per-doc
    # directory, so the dir-wipe alone would leave its raw text behind.
    if entry is not None and entry.chunk_file and entry.chunk_file not in targets:
        targets.append(entry.chunk_file)
    # And drain the manifest's pending chunk-GC queue. A replacement whose GC
    # drain crashed leaves an old-revision path queued there — and if that
    # path is a LEGACY FLAT one (outside chunk_dir) it is reached by neither
    # the dir-wipe nor entry.chunk_file (which now points at the new
    # revision). Without draining it here, a "successful" forget would leave
    # that old raw text on disk, unreported, until some later sync's drain.
    # forget holds the same global lock as sync, so deleting any
    # queued-for-retirement file now is safe and idempotent.
    gc_queued = manifest.pending_chunk_gc()
    for path in gc_queued:
        if path not in targets:
            targets.append(path)
    for path in targets:
        record_for_purge(path)
        abort_check()  # do not delete a Drive artifact if the lease was lost
        store.delete(path)
    if gc_queued:
        manifest.clear_chunk_gc()
        abort_check()
        persist_manifest(manifest)
    checkpoint("chunk_delete")

    # KB-owned raw intake file: read it FIRST to tombstone its content hash
    # (re-paste/re-pull of identical content must not resurrect it). Persist the
    # tombstone BEFORE deleting the file. Like chunk_delete this is NOT guarded by
    # the checkpoint — it RE-RUNS on resume so a raw file a crash-window recapture
    # re-wrote is reclaimed (and its body re-tombstoned); idempotent when gone.
    raw_path = _raw_path(source_doc_id)
    if raw_path is not None:
        # Tombstone the body hash of EVERY duplicate copy, not just the lenient
        # write-convergent one: a now-mutable transcript (Fathom corrections
        # overwrite a stable path) can leave divergent Drive duplicate copies with
        # DIFFERENT bodies, and a single lenient read would tombstone only one.
        # For each copy, tombstone BOTH hash forms the consumers check: the bare
        # hex (capture's pre-check + _stage_kb_intake's is_content_tombstoned) and
        # the "sha256:"-prefixed form (classify_content / the entry's content_hash).
        copies = store.read_all_text(raw_path)
        for text in copies:
            bare = manifestmod.text_hash(text)
            manifest.tombstone_content(bare)
            manifest.tombstone_content(f"sha256:{bare}")
        if copies:
            run.content_tombstoned = True  # recorded on the run for resume fidelity
            persist_manifest(manifest)  # durable before the destructive delete
            record_for_purge(raw_path)  # persisted before the delete
            abort_check()  # do not delete a Drive artifact if the lease was lost
            store.delete(raw_path)
        checkpoint("raw_delete")

    # ---- Pending-queue cleanup: drop any unprocessed row + fix the cursor. ----
    if dynamo is not None and not run.has("pending_consume"):
        dynamo.pending_consume(project, source_doc_id)
        dynamo.pending_recompute_cursor(project)
        checkpoint("pending_consume")

    # ---- Manifest entry → forgotten tombstone (blocks re-ingestion). Written
    # LAST among the destructive steps, so "entry forgotten" durably implies the
    # deletes already ran — the invariant the already-forgotten short-circuit
    # relies on (writing it first would let a post-tombstone crash short-circuit a
    # re-run and abandon the deletes). The deletes above re-run on resume, so a
    # crash-window artifact is reclaimed before this tombstone completes. Also
    # content-tombstones the entry's recorded hash (external-Drive re-upload
    # guard, where there's no KB-owned raw file). ----
    if not run.has("manifest_tombstone"):
        if entry is not None and entry.content_hash:
            ch = entry.content_hash
            manifest.tombstone_content(ch)
            # Tombstone the COMPANION form too, so both consumer checks match even
            # when the raw file was already gone above (read returned no copies, so
            # the bare form was never derived from a body): capture's pre-check
            # hashes the bare body, classify_content uses the "sha256:" form.
            if ch.startswith("sha256:"):
                manifest.tombstone_content(ch[len("sha256:"):])
            elif len(ch) == 64 and all(c in "0123456789abcdef" for c in ch):
                manifest.tombstone_content(f"sha256:{ch}")
            run.content_tombstoned = True
        manifest.mark_forgotten(source_doc_id)
        persist_manifest(manifest)
        checkpoint("manifest_tombstone")

    # ---- Event-content redaction (--redact-events): rewrite prior content-
    # bearing events to salted hashes. In Phase 0 events carry only metadata (no
    # fact values), so there is genuinely nothing to redact — recorded
    # `na:no_store` exactly like the other not-yet-live stores. A registered
    # `redact_events` hook performs the real rewrite once the fact store lands. ----
    if redact_events and not run.has("redact_events"):
        hook = hooks.get("redact_events")
        if hook is not None:
            abort_check()
            hook(source_doc_id)
            run.events_redacted = True  # on the run, so resume reports it accurately
            checkpoint("redact_events")
        else:
            checkpoint("redact_events:na:no_store")

    # ---- Step 7: DOC_FORGOTTEN event (the tombstone + timeline always survive;
    # prior content-bearing events are rewritten above only with --redact-events). ----
    abort_check()
    events.emit(Event(
        event_type="DOC_FORGOTTEN",
        project=project,
        entity="doc",
        idempotency_key=f"DOC_FORGOTTEN#{source_doc_id}",
        detail={
            "source_doc_id": source_doc_id,
            "pre_ingest": pre_ingest,
            "redact_events_requested": redact_events,
            "events_redacted": run.events_redacted,
            "content_tombstoned": run.content_tombstoned,
            "forgotten_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        },
    ))
    run.complete = True
    if run_store:
        run_store(run)

    return ForgetResult(
        status="pre_ingest_forgotten" if pre_ingest else "forgotten",
        purge_checklist=list(run.purge_checklist),
        events_redacted=run.events_redacted,
    )
