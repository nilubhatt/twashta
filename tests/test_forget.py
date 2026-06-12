"""kb forget — the right-to-forget cascade.

Covers the two entry conditions (full forget of an ingested doc; pre-ingest
forget of a captured-but-unprocessed snippet), the concrete deletions (chunk
file, raw intake file), the manifest tombstone that blocks re-ingestion, the
content tombstone that blocks re-paste, the Phase-1 registry recorded as
na:no_store, and idempotent re-run.
"""

from __future__ import annotations

import hashlib

import pytest

from twashta import chunks as chunkmod
from twashta.events import ListSink
from twashta.feed import capture_snippet
from twashta.forget import ForgetRun, run_forget
from twashta.ingest import run_ingest, save_manifest
from twashta.kbstore import LocalKBStore
from twashta.manifest import Manifest, ManifestEntry, content_fingerprint
from tests.test_unified_queue import extractor_by_marker


def _ingest_one_snippet(store, text="DATE=2026-02-01 from: a@x.com hello"):
    cap = capture_snippet(text=text, project="work", store=store, manifest=Manifest())
    run_ingest(project="work", store=store, extract_content_date=extractor_by_marker,
               include_snippets=True, log=lambda *_: None)
    return cap


def test_full_forget_deletes_chunk_and_raw_and_tombstones(tmp_path):
    store = LocalKBStore(tmp_path)
    cap = _ingest_one_snippet(store)
    source_doc_id = f"kb://{cap.path}"

    from twashta.ingest import load_manifest
    m = load_manifest(store)
    entry = m.get(source_doc_id)
    assert entry is not None and entry.state == "processed"
    assert store.read_text(entry.chunk_file) is not None  # chunk written
    assert store.read_text(cap.path) is not None           # raw intake present

    events = ListSink()
    result = run_forget(source_doc_id=source_doc_id, project="work", manifest=m,
                        store=store, events=events)

    assert result.status == "forgotten"
    # Concrete artifacts gone.
    assert store.read_text(entry.chunk_file) is None
    assert store.read_text(cap.path) is None
    # Manifest tombstone blocks re-ingestion.
    assert m.get(source_doc_id).state == "forgotten"
    # Content tombstone blocks re-paste of identical content.
    assert m.is_content_tombstoned(cap.content_hash)
    # Local backend: an unlink leaves nothing behind, so there is NO manual-purge
    # obligation and the checklist stays empty (the Drive checklist is tested in
    # test_forget_records_purge_checklist_on_drive_backend).
    assert result.purge_checklist == []
    # DOC_FORGOTTEN emitted.
    assert [e.event_type for e in events.events] == ["DOC_FORGOTTEN"]
    assert events.events[0].detail["pre_ingest"] is False


def test_full_forget_tombstones_bare_form_even_when_raw_already_gone(tmp_path):
    # If the raw intake file was already consumed/deleted before forget runs,
    # read_all_text returns nothing, so the BARE body hash is never derived from
    # a body. The entry-tombstone step must still complete BOTH forms from
    # entry.content_hash (the recorded "sha256:" form PLUS its bare companion),
    # or capture's bare-hash pre-check would not match and a re-pull/paste of the
    # identical content would slip past the erasure.
    store = LocalKBStore(tmp_path)
    cap = _ingest_one_snippet(store)
    source_doc_id = f"kb://{cap.path}"
    store.delete(cap.path)  # raw intake already consumed before forget

    from twashta.ingest import load_manifest
    m = load_manifest(store)
    run_forget(source_doc_id=source_doc_id, project="work", manifest=m,
               store=store, events=ListSink())

    assert m.is_content_tombstoned(cap.content_hash)             # bare (was the gap)
    assert m.is_content_tombstoned(f"sha256:{cap.content_hash}")  # prefixed


def test_forget_tombstones_every_divergent_transcript_copy():
    # A now-mutable transcript (Fathom corrections overwrite a stable path) can
    # leave divergent Drive duplicate copies with DIFFERENT bodies (a correction
    # racing a prior pull). forget must tombstone the body hash of EVERY copy — a
    # lenient single-copy read would tombstone only the min-folder one, leaving
    # the divergent shadow body re-pasteable after the meeting was forgotten.
    from tests.test_drive_kb import ROOT, FakeDriveClient
    from twashta.kbstore import DriveKBStore
    from twashta.manifest import text_hash

    d = FakeDriveClient()
    r1 = d._create_folder(ROOT, "_raw")
    t1 = d._create_folder(r1, "transcripts")
    r2 = d._create_folder(ROOT, "_raw")
    t2 = d._create_folder(r2, "transcripts")
    d._create_file(t1, "m.txt", "PULL_A")   # min-folder copy
    d._create_file(t2, "m.txt", "PULL_B")   # divergent shadow copy
    store = DriveKBStore(d, ROOT)

    m = Manifest()
    run_forget(source_doc_id="kb://_raw/transcripts/m.txt", project="work",
               manifest=m, store=store, events=ListSink())

    assert m.is_content_tombstoned(text_hash("PULL_A"))            # min-folder body
    assert m.is_content_tombstoned(text_hash("PULL_B"))            # shadow body too
    assert m.is_content_tombstoned(f"sha256:{text_hash('PULL_B')}")
    # And both physical copies are gone (delete spans all duplicate folders).
    assert store.read_text("_raw/transcripts/m.txt") is None


def test_forgotten_snippet_is_not_reingested(tmp_path):
    store = LocalKBStore(tmp_path)
    cap = _ingest_one_snippet(store)
    source_doc_id = f"kb://{cap.path}"
    from twashta.ingest import load_manifest, save_manifest
    m = load_manifest(store)
    run_forget(source_doc_id=source_doc_id, project="work", manifest=m,
               store=store, events=ListSink())
    save_manifest(store, m)

    # Re-pasting the identical content is refused by the content tombstone.
    recap = capture_snippet(text="DATE=2026-02-01 from: a@x.com hello",
                            project="work", store=store, manifest=load_manifest(store))
    assert recap.status == "tombstoned"


def test_pre_ingest_forget_short_circuits(tmp_path):
    store = LocalKBStore(tmp_path)
    # Capture but DO NOT sync — no manifest entry, no chunk file yet.
    cap = capture_snippet(text="secret leak", project="work", store=store,
                          manifest=Manifest())
    source_doc_id = f"kb://{cap.path}"
    m = Manifest()
    assert m.get(source_doc_id) is None
    assert store.read_text(cap.path) is not None

    events = ListSink()
    result = run_forget(source_doc_id=source_doc_id, project="work", manifest=m,
                        store=store, events=events)

    assert result.status == "pre_ingest_forgotten"
    assert store.read_text(cap.path) is None             # raw file deleted
    assert m.get(source_doc_id).state == "forgotten"     # tombstone written
    assert m.is_content_tombstoned(cap.content_hash)     # re-paste blocked (bare form)
    # Both hash forms are tombstoned (bare for capture/_stage, prefixed for
    # classify_content), even on the pre-ingest path with no entry to supply it.
    assert m.is_content_tombstoned(f"sha256:{cap.content_hash}")
    assert events.events[0].detail["pre_ingest"] is True


def test_phase1_stores_recorded_na_no_store(tmp_path):
    store = LocalKBStore(tmp_path)
    cap = _ingest_one_snippet(store)
    source_doc_id = f"kb://{cap.path}"
    from twashta.ingest import load_manifest
    m = load_manifest(store)

    saved: list[ForgetRun] = []
    run_forget(source_doc_id=source_doc_id, project="work", manifest=m, store=store,
               events=ListSink(), run_store=saved.append)

    run = saved[-1]
    assert run.complete
    # Every Phase-1 store with no live handler is na:no_store, not skipped silently.
    for store_name in ("facts", "conflicts", "materialized_actions",
                       "pinecone_vectors", "summary", "residual_signals"):
        assert f"{store_name}:na:no_store" in run.steps_done
    # The concrete deletions ran.
    assert run.has("chunk_delete")
    assert run.has("raw_delete")
    assert run.has("manifest_tombstone")


def test_registered_hook_retires_for_real(tmp_path):
    store = LocalKBStore(tmp_path)
    cap = _ingest_one_snippet(store)
    source_doc_id = f"kb://{cap.path}"
    from twashta.ingest import load_manifest
    m = load_manifest(store)

    called = []
    saved: list[ForgetRun] = []
    run_forget(source_doc_id=source_doc_id, project="work", manifest=m, store=store,
               events=ListSink(), hooks={"facts": lambda doc: called.append(doc)},
               run_store=saved.append)

    assert called == [source_doc_id]
    assert "facts" in saved[-1].steps_done  # real, not na:no_store
    assert "facts:na:no_store" not in saved[-1].steps_done


def test_forget_is_idempotent(tmp_path):
    store = LocalKBStore(tmp_path)
    cap = _ingest_one_snippet(store)
    source_doc_id = f"kb://{cap.path}"
    from twashta.ingest import load_manifest
    m = load_manifest(store)

    run_forget(source_doc_id=source_doc_id, project="work", manifest=m,
               store=store, events=ListSink())
    # Second forget on the now-tombstoned doc is a clean no-op.
    again = run_forget(source_doc_id=source_doc_id, project="work", manifest=m,
                       store=store, events=ListSink())
    assert again.status == "already_forgotten"


def test_pre_ingest_forget_deletes_orphan_chunk(tmp_path):
    # A doc that crashed mid-ingest leaves an orphan chunk file (pass 1 wrote it,
    # pass 2 never recorded the manifest entry). That file holds raw text, so a
    # pre-ingest forget must delete it even though there is no manifest entry.
    store = LocalKBStore(tmp_path)
    cap = capture_snippet(text="raw secret", project="work", store=store,
                          manifest=Manifest())
    source_doc_id = f"kb://{cap.path}"
    orphan = chunkmod.chunk_file_name(source_doc_id, "snippet-v1")
    store.write_text(orphan, '{"chunk_id": "chunk_0000", "text": "raw secret"}')

    m = Manifest()  # no manifest entry — the crash never got to pass 2
    result = run_forget(source_doc_id=source_doc_id, project="work", manifest=m,
                        store=store, events=ListSink())

    assert result.status == "pre_ingest_forgotten"
    assert store.read_text(orphan) is None     # orphan chunk (raw text) erased
    assert store.read_text(cap.path) is None    # raw intake erased
    assert result.purge_checklist == []        # local store: no Drive purge obligation


def test_content_tombstone_is_durable_before_raw_delete(tmp_path):
    # The resurrection guard: the content tombstone must be persisted BEFORE the
    # raw file is deleted, so a crash in that window can't skip re-tombstoning.
    store = LocalKBStore(tmp_path)
    cap = _ingest_one_snippet(store)
    source_doc_id = f"kb://{cap.path}"
    from twashta.ingest import load_manifest
    m = load_manifest(store)

    tombstoned_at_persist: list[bool] = []

    def persist(mm):
        tombstoned_at_persist.append(mm.is_content_tombstoned(cap.content_hash))

    real_delete = store.delete
    delete_order: list[tuple[str, bool]] = []

    def spy_delete(path):
        # record whether the tombstone was already persisted at delete time
        already = bool(tombstoned_at_persist) and tombstoned_at_persist[-1]
        delete_order.append((path, already))
        return real_delete(path)

    store.delete = spy_delete  # type: ignore[method-assign]
    run_forget(source_doc_id=source_doc_id, project="work", manifest=m, store=store,
               events=ListSink(), persist_manifest=persist)

    raw_deletes = [logged for (p, logged) in delete_order if p == cap.path]
    assert raw_deletes == [True]  # tombstone durable before the raw file vanished


def test_external_drive_original_is_never_deleted(tmp_path):
    # A drive:// doc's chunk file is deleted, but there is no kb-owned raw file
    # to delete — the external original is the user's file and is left untouched.
    store = LocalKBStore(tmp_path)
    m = Manifest()
    doc_id = "drive://abc"
    chunk_file = chunkmod.chunk_file_name(doc_id, "r1")
    store.write_text(chunk_file, '{"chunk_id": "chunk_0000"}')
    m.record_processed(ManifestEntry(
        source_doc_id=doc_id,
        source_fingerprint=content_fingerprint(doc_id, "md5:x"),
        last_seen_drive_revision_id="r1", processed_content_revision_id="r1",
        doc_type="doc", project="work", chunk_file=chunk_file,
    ))

    result = run_forget(source_doc_id=doc_id, project="work", manifest=m,
                        store=store, events=ListSink())
    assert result.status == "forgotten"
    assert store.read_text(chunk_file) is None
    assert result.purge_checklist == []  # local store: no Drive purge obligation
    assert m.get(doc_id).state == "forgotten"


def test_forget_resumes_and_emits_event_after_crash_before_event(tmp_path):
    # Finding-3 fix: a forget that tombstoned the manifest (step 6) but crashed
    # before DOC_FORGOTTEN (step 7) leaves the entry `forgotten` + run INCOMPLETE.
    # The retry must NOT short-circuit on already_forgotten — it must resume and
    # emit the event (design §15 requires the event-log step).
    store = LocalKBStore(tmp_path)
    cap = _ingest_one_snippet(store)
    source_doc_id = f"kb://{cap.path}"
    from twashta.ingest import load_manifest
    m = load_manifest(store)
    m.mark_forgotten(source_doc_id)  # tombstone already persisted by the crashed run

    crashed = ForgetRun(
        source_doc_id=source_doc_id, pre_ingest=False, complete=False,
        steps_done=["facts:na:no_store", "conflicts:na:no_store",
                    "materialized_actions:na:no_store", "pinecone_vectors:na:no_store",
                    "summary:na:no_store", "residual_signals:na:no_store",
                    "chunk_delete", "raw_delete", "manifest_tombstone"],
    )
    events = ListSink()
    saved: list[ForgetRun] = []
    result = run_forget(source_doc_id=source_doc_id, project="work", manifest=m,
                        store=store, events=events, run_store=saved.append,
                        run_loader=lambda d: crashed)

    assert result.status == "forgotten"  # NOT already_forgotten
    assert [e.event_type for e in events.events] == ["DOC_FORGOTTEN"]
    assert saved[-1].complete


def test_resumed_forget_surfaces_already_deleted_purge_paths(tmp_path):
    # Finding-3 fix: the purge checklist is persisted in the run record BEFORE
    # deletion, so a crash after deleting files (but before the user saw output)
    # still surfaces those paths on resume — a checklist rebuilt only from
    # store.delete() return values would be empty (the files are already gone).
    store = LocalKBStore(tmp_path)
    cap = _ingest_one_snippet(store)
    source_doc_id = f"kb://{cap.path}"
    from twashta.ingest import load_manifest
    m = load_manifest(store)
    entry = m.get(source_doc_id)
    deleted = [entry.chunk_file, cap.path]
    # Simulate the prior run: files deleted + recorded + tombstoned, then crashed.
    store.delete(entry.chunk_file)
    store.delete(cap.path)
    m.mark_forgotten(source_doc_id)
    na = [f"{n}:na:no_store" for n in
          ("facts", "conflicts", "materialized_actions", "pinecone_vectors",
           "summary", "residual_signals")]
    crashed = ForgetRun(
        source_doc_id=source_doc_id, pre_ingest=False, complete=False,
        purge_checklist=list(deleted),
        steps_done=[*na, "chunk_delete", "raw_delete", "manifest_tombstone"],
    )
    result = run_forget(source_doc_id=source_doc_id, project="work", manifest=m,
                        store=store, events=ListSink(), run_loader=lambda d: crashed)

    assert result.status == "forgotten"
    assert set(result.purge_checklist) == set(deleted)  # surfaced despite being gone


def test_resumed_drive_forget_event_reports_content_tombstoned(tmp_path):
    # Audit P2: on a RESUMED forget of an external Drive doc that already ran
    # manifest_tombstone (so the tombstone is durably persisted) then crashed
    # before the event, the DOC_FORGOTTEN audit event must still report
    # content_tombstoned=True — the run record carries the flag across resume.
    store = LocalKBStore(tmp_path)
    m = Manifest()
    doc_id = "drive://abc"
    m.tombstone_content("md5:H")          # prior run already persisted the tombstone
    m.mark_forgotten(doc_id)
    crashed = ForgetRun(
        source_doc_id=doc_id, pre_ingest=False, complete=False,
        content_tombstoned=True,          # recorded by the prior (crashed) run
        steps_done=[*(f"{n}:na:no_store" for n in
                      ("facts", "conflicts", "materialized_actions",
                       "pinecone_vectors", "summary", "residual_signals")),
                    "chunk_delete", "raw_delete", "manifest_tombstone"],
    )
    events = ListSink()
    run_forget(source_doc_id=doc_id, project="work", manifest=m, store=store,
               events=events, run_loader=lambda d: crashed, run_store=lambda r: None)

    assert events.events[0].detail["content_tombstoned"] is True


def test_forget_no_ops_when_tombstoned_and_run_complete(tmp_path):
    # The genuine no-op: tombstone present AND the run finished → already_forgotten.
    store = LocalKBStore(tmp_path)
    cap = _ingest_one_snippet(store)
    source_doc_id = f"kb://{cap.path}"
    from twashta.ingest import load_manifest
    m = load_manifest(store)
    m.mark_forgotten(source_doc_id)
    done = ForgetRun(source_doc_id=source_doc_id, complete=True)
    events = ListSink()
    result = run_forget(source_doc_id=source_doc_id, project="work", manifest=m,
                        store=store, events=events, run_loader=lambda d: done)
    assert result.status == "already_forgotten"
    assert events.events == []  # no duplicate DOC_FORGOTTEN


def test_forget_hook_not_run_when_lease_lost(tmp_path):
    # Finding-2 fix: abort_check runs immediately BEFORE each retirement hook, so
    # a lost lease can't mutate retirement state before the checkpoint aborts.
    from twashta.ingest import SyncLockLost
    store = LocalKBStore(tmp_path)
    cap = _ingest_one_snippet(store)
    source_doc_id = f"kb://{cap.path}"
    from twashta.ingest import load_manifest
    m = load_manifest(store)

    called = []

    def lost():
        raise SyncLockLost("lease lost")

    with pytest.raises(SyncLockLost):
        run_forget(source_doc_id=source_doc_id, project="work", manifest=m, store=store,
                   events=ListSink(), hooks={"facts": lambda d: called.append(d)},
                   abort_check=lost)
    assert called == []  # hook gated by abort_check, never invoked


def test_redact_events_recorded_na_no_store_in_phase0(tmp_path):
    # Finding-4 fix: --redact-events doesn't silently claim redaction. Phase 0 has
    # no content-bearing events, so it is recorded na:no_store and events_redacted
    # is False (the CLI then prints an honest note instead of "events redacted").
    store = LocalKBStore(tmp_path)
    cap = _ingest_one_snippet(store)
    source_doc_id = f"kb://{cap.path}"
    from twashta.ingest import load_manifest
    m = load_manifest(store)
    saved: list[ForgetRun] = []
    events = ListSink()
    result = run_forget(source_doc_id=source_doc_id, project="work", manifest=m,
                        store=store, events=events, redact_events=True,
                        run_store=saved.append)
    assert result.events_redacted is False
    assert "redact_events:na:no_store" in saved[-1].steps_done
    assert events.events[0].detail["redact_events_requested"] is True
    assert events.events[0].detail["events_redacted"] is False


def test_redact_events_runs_registered_hook(tmp_path):
    store = LocalKBStore(tmp_path)
    cap = _ingest_one_snippet(store)
    source_doc_id = f"kb://{cap.path}"
    from twashta.ingest import load_manifest
    m = load_manifest(store)
    called = []
    result = run_forget(source_doc_id=source_doc_id, project="work", manifest=m,
                        store=store, events=ListSink(), redact_events=True,
                        hooks={"redact_events": lambda d: called.append(d)})
    assert called == [source_doc_id]
    assert result.events_redacted is True


def test_forget_retires_legacy_flat_chunk_file(tmp_path):
    # A pre-migration manifest entry records a FLAT chunk path outside the per-doc
    # directory. The dir-wipe alone misses it, so forget must also delete the
    # entry's recorded chunk_file — else its raw text survives the forget.
    store = LocalKBStore(tmp_path)
    m = Manifest()
    doc_id = "drive://leg"
    legacy_flat = "_compiled/chunks/legacy_leg.jsonl"
    store.write_text(legacy_flat, '{"chunk_id": "chunk_0000", "text": "old raw"}')
    m.record_processed(ManifestEntry(
        source_doc_id=doc_id,
        source_fingerprint=content_fingerprint(doc_id, "md5:x"),
        last_seen_drive_revision_id="r1", processed_content_revision_id="r1",
        doc_type="doc", project="work", chunk_file=legacy_flat,
    ))

    result = run_forget(source_doc_id=doc_id, project="work", manifest=m,
                        store=store, events=ListSink())
    assert result.status == "forgotten"
    assert store.read_text(legacy_flat) is None       # legacy raw text retired
    assert result.purge_checklist == []               # local store: no obligation
    assert m.get(doc_id).state == "forgotten"


def test_forget_drains_queued_legacy_chunk_gc(tmp_path):
    # P1-1 fix: a replacement queued a legacy FLAT path for GC, then its drain
    # crashed (path still in pending_chunk_gc, file still on disk, and the entry
    # now points at the new revision-addressed file). Forgetting the doc before
    # the next sync must still delete that flat file and surface it — not report
    # the doc forgotten while its old raw text survives outside chunk_dir.
    store = LocalKBStore(tmp_path)
    m = Manifest()
    doc_id = "drive://leg2"
    cur = chunkmod.chunk_file_name(doc_id, "revB")
    store.write_text(cur, '{"chunk_id": "chunk_0000", "text": "current"}')
    legacy_flat = "_compiled/chunks/legacy_leg2.jsonl"
    store.write_text(legacy_flat, '{"chunk_id": "chunk_0000", "text": "OLD RAW"}')
    m.record_processed(ManifestEntry(
        source_doc_id=doc_id,
        source_fingerprint=content_fingerprint(doc_id, "md5:x"),
        last_seen_drive_revision_id="revB", processed_content_revision_id="revB",
        doc_type="doc", project="work", chunk_file=cur,
    ))
    m.queue_chunk_gc(legacy_flat)  # stranded by a crashed replacement drain

    result = run_forget(source_doc_id=doc_id, project="work", manifest=m, store=store,
                        events=ListSink(), run_store=lambda r: None)

    assert store.read_text(legacy_flat) is None      # stranded legacy raw text gone
    assert store.read_text(cur) is None              # current chunk gone
    assert result.purge_checklist == []              # local store: no obligation
    assert m.pending_chunk_gc() == []                # queue cleared


def test_forget_content_tombstones_external_drive_doc(tmp_path):
    # Finding-4 fix: forgetting an external Drive doc (no KB-owned raw file) must
    # still content-tombstone it, so the SAME content re-uploaded under a NEW
    # Drive id cannot re-enter — right-to-forget is content-level.
    store = LocalKBStore(tmp_path)
    m = Manifest()
    doc_id = "drive://abc"
    chunk = chunkmod.chunk_file_name(doc_id, "r1")
    store.write_text(chunk, '{"chunk_id": "chunk_0000"}')
    m.record_processed(ManifestEntry(
        source_doc_id=doc_id,
        source_fingerprint=content_fingerprint(doc_id, "md5:H"),
        content_hash="md5:H",  # the form classify_content checks for Drive docs
        last_seen_drive_revision_id="r1", processed_content_revision_id="r1",
        doc_type="doc", project="work", chunk_file=chunk,
    ))

    events = ListSink()
    run_forget(source_doc_id=doc_id, project="work", manifest=m, store=store,
               events=events)

    assert m.is_content_tombstoned("md5:H")
    # A DIFFERENT doc id carrying the same content hash is now refused.
    assert m.classify_content("drive://reupload", "md5:H", "rX") == "forgotten"
    # Finding-3: the audit event reports the content tombstone for Drive docs
    # too (not only the KB-owned raw-file path).
    assert events.events[0].detail["content_tombstoned"] is True


def test_sync_deletes_tombstoned_raw_intake_file(tmp_path):
    # Finding-1: a lock-free capture that crashed after writing but before its
    # rollback can leave a tombstoned raw file on disk. The next sync must DELETE
    # it (raw text must not persist past a forget), not merely skip it.
    from twashta.ingest import run_ingest, save_manifest
    from tests.test_unified_queue import extractor_by_marker
    store = LocalKBStore(tmp_path)
    text = "DATE=2026-02-01 leaked"
    h = hashlib.sha256(text.encode()).hexdigest()
    path = f"_raw/snippets/{h[:16]}.txt"
    store.write_text(path, text)
    m = Manifest()
    m.tombstone_content(h)  # models the post-forget tombstone
    save_manifest(store, m)

    report = run_ingest(project="work", store=store,
                        extract_content_date=extractor_by_marker,
                        include_snippets=True, log=lambda *_: None)

    assert store.read_text(path) is None           # raw text deleted, not skipped
    assert path.split("/")[-1] in report.forgotten_skipped


def test_capture_undoes_write_when_content_forgotten_mid_capture(tmp_path):
    # Finding-2 fix: capture is lock-free, so a concurrent forget can tombstone
    # the content between capture's initial check and its write. The
    # compare-after-write reloads the manifest from the store and, finding the
    # tombstone, undoes the write — so a late capture can't defeat the erasure.
    store = LocalKBStore(tmp_path)
    text = "secret leak"
    content_hash = hashlib.sha256(text.encode()).hexdigest()
    # The store's manifest already tombstones this content (models forget having
    # run between the in-memory check and the reload).
    persisted = Manifest()
    persisted.tombstone_content(content_hash)
    save_manifest(store, persisted)

    # Caller passes a STALE manifest (no tombstone) → initial check passes.
    result = capture_snippet(text=text, project="work", store=store,
                             manifest=Manifest())

    assert result.status == "tombstoned"
    assert store.read_text(f"_raw/snippets/{content_hash[:16]}.txt") is None


def test_capture_undoes_write_when_doc_entry_forgotten_mid_capture(tmp_path):
    # P1-1 (audit): a PRE-INGEST forget that races a not-yet-written capture can
    # only set the doc-id ENTRY tombstone — it has no raw bytes to hash for a
    # content tombstone. Capture's re-check must honor that entry tombstone too,
    # or forgotten plaintext is orphaned on disk and "captured" is falsely shown.
    store = LocalKBStore(tmp_path)
    text = "leak two"
    content_hash = hashlib.sha256(text.encode()).hexdigest()
    source_doc_id = f"kb://_raw/snippets/{content_hash[:16]}.txt"

    persisted = Manifest()
    persisted.mark_forgotten(source_doc_id)        # entry tombstone, NO content one
    assert not persisted.is_content_tombstoned(content_hash)
    save_manifest(store, persisted)

    result = capture_snippet(text=text, project="work", store=store,
                             manifest=Manifest())  # stale: initial check passes

    assert result.status == "tombstoned"
    assert store.read_text(f"_raw/snippets/{content_hash[:16]}.txt") is None


def test_sync_self_heal_records_manual_purge_on_drive_backend(tmp_path):
    # Finding-1: sync deleting a tombstoned raw orphan on a revision-retaining
    # backend (Drive) must record a durable manual-purge obligation — the bytes
    # survive in Drive revisions/trash, and this delete is outside forget's
    # printed checklist. Exercised end-to-end via DriveKBStore over the in-memory
    # FakeDriveClient.
    from twashta.ingest import load_manifest, run_ingest, save_manifest
    from twashta.kbstore import DriveKBStore
    from tests.test_drive_kb import FakeDriveClient
    from tests.test_unified_queue import extractor_by_marker

    store = DriveKBStore(FakeDriveClient(), "root")
    text = "DATE=2026-02-01 leaked"
    h = hashlib.sha256(text.encode()).hexdigest()
    path = f"_raw/snippets/{h[:16]}.txt"
    store.write_text(path, text)
    m = Manifest()
    m.tombstone_content(h)
    save_manifest(store, m)

    report = run_ingest(project="work", store=store,
                        extract_content_date=extractor_by_marker,
                        include_snippets=True, log=lambda *_: None)

    assert store.read_text(path) is None                 # deleted from live tree
    assert path in report.manual_purge                   # surfaced this run
    assert path in load_manifest(store).pending_manual_purge()  # durable for kb status


def test_sync_self_heal_purge_obligation_survives_crash_after_delete(tmp_path):
    # The crash window the steady-state test missed: a crash immediately AFTER
    # the tombstoned file is deleted but before any later manifest save. The
    # invariant is "never (file deleted AND obligation absent)": record-before-
    # delete persists the obligation FIRST, so the crash leaves the file gone but
    # the obligation durable. (This test FAILS against delete-then-record-then-
    # save-at-the-end — there the obligation is lost.)
    from twashta.ingest import load_manifest, run_ingest, save_manifest
    from tests.test_unified_queue import extractor_by_marker

    class _CrashAfterDelete(LocalKBStore):
        retains_deleted_revisions = True   # exercise the Drive obligation path

        def delete(self, path):
            super().delete(path)           # the file IS removed...
            raise RuntimeError("crash immediately after delete")  # ...then we crash

    store = _CrashAfterDelete(tmp_path)
    text = "DATE=2026-02-01 leaked"
    h = hashlib.sha256(text.encode()).hexdigest()
    path = f"_raw/snippets/{h[:16]}.txt"
    store.write_text(path, text)
    m = Manifest()
    m.tombstone_content(h)
    save_manifest(store, m)

    with pytest.raises(RuntimeError):
        run_ingest(project="work", store=store,
                   extract_content_date=extractor_by_marker,
                   include_snippets=True, log=lambda *_: None)

    assert store.read_text(path) is None                        # delete happened
    assert path in load_manifest(store).pending_manual_purge()  # obligation durable


def test_sync_self_heal_no_purge_obligation_on_local(tmp_path):
    # LocalKBStore unlink leaves nothing behind → no manual-purge obligation.
    from twashta.ingest import load_manifest, run_ingest, save_manifest
    from tests.test_unified_queue import extractor_by_marker

    store = LocalKBStore(tmp_path)
    text = "DATE=2026-02-01 leaked"
    h = hashlib.sha256(text.encode()).hexdigest()
    path = f"_raw/snippets/{h[:16]}.txt"
    store.write_text(path, text)
    m = Manifest()
    m.tombstone_content(h)
    save_manifest(store, m)

    report = run_ingest(project="work", store=store,
                        extract_content_date=extractor_by_marker,
                        include_snippets=True, log=lambda *_: None)

    assert store.read_text(path) is None
    assert report.manual_purge == []
    assert load_manifest(store).pending_manual_purge() == []


def test_capture_rollback_flags_rolled_back(tmp_path):
    # Finding-1: a compare-after-write rollback (concurrent forget tombstoned the
    # content) reports rolled_back so the CLI can surface the Drive purge note.
    from twashta.ingest import save_manifest
    from twashta.kbstore import DriveKBStore
    from tests.test_drive_kb import FakeDriveClient

    store = DriveKBStore(FakeDriveClient(), "root")
    text = "secret leak"
    h = hashlib.sha256(text.encode()).hexdigest()
    persisted = Manifest()
    persisted.tombstone_content(h)
    save_manifest(store, persisted)

    result = capture_snippet(text=text, project="work", store=store, manifest=Manifest())
    assert result.status == "tombstoned"
    assert result.rolled_back is True
    assert result.path == f"_raw/snippets/{h[:16]}.txt"


def test_capture_refuses_known_forgotten_entry_without_writing(tmp_path):
    # Finding-2: when the manifest already has a forgotten ENTRY for this
    # content-addressed doc id (a pre-ingest forget that set no content tombstone
    # because the file didn't exist yet), capture must refuse BEFORE writing — a
    # write-then-rollback would create avoidable Drive revision/trash residue for
    # content already known forbidden.
    store = LocalKBStore(tmp_path)
    text = "forbidden"
    h = hashlib.sha256(text.encode()).hexdigest()
    path = f"_raw/snippets/{h[:16]}.txt"
    source_doc_id = f"kb://{path}"
    m = Manifest()
    m.mark_forgotten(source_doc_id)          # entry tombstone, NO content tombstone
    assert not m.is_content_tombstoned(h)

    writes = []
    real_write = store.write_text
    store.write_text = lambda p, c: (writes.append(p), real_write(p, c))[1]  # type: ignore[method-assign]

    result = capture_snippet(text=text, project="work", store=store, manifest=m)
    assert result.status == "tombstoned"
    assert writes == []                      # pre-check fired BEFORE any write


def test_resumed_forget_reports_events_redacted(tmp_path):
    # Finding-3: a resume that already ran the redact_events hook (then crashed
    # before DOC_FORGOTTEN) must still report events_redacted=True — it's tracked
    # on the run record, not a transient local re-derived as False on resume.
    store = LocalKBStore(tmp_path)
    cap = _ingest_one_snippet(store)
    source_doc_id = f"kb://{cap.path}"
    from twashta.ingest import load_manifest
    m = load_manifest(store)
    m.mark_forgotten(source_doc_id)
    na = [f"{n}:na:no_store" for n in
          ("facts", "conflicts", "materialized_actions", "pinecone_vectors",
           "summary", "residual_signals")]
    crashed = ForgetRun(
        source_doc_id=source_doc_id, pre_ingest=False, complete=False,
        events_redacted=True,
        steps_done=[*na, "chunk_delete", "raw_delete", "manifest_tombstone",
                    "redact_events"],
    )
    events = ListSink()
    run_forget(source_doc_id=source_doc_id, project="work", manifest=m, store=store,
               events=events, redact_events=True,
               hooks={"redact_events": lambda d: None},  # would set True, but resume skips it
               run_loader=lambda d: crashed, run_store=lambda r: None)

    assert events.events[0].detail["events_redacted"] is True


def test_forget_records_purge_checklist_on_drive_backend(tmp_path):
    # Finding-2 complement: on a revision-retaining backend (Drive), forget DOES
    # record the deleted chunk + raw files on the manual-purge checklist (their
    # bytes survive in Drive revisions/trash). Local records nothing (the tests
    # above assert []); this is the Drive counterpart.
    from twashta.ingest import load_manifest
    from twashta.kbstore import DriveKBStore
    from tests.test_drive_kb import FakeDriveClient

    store = DriveKBStore(FakeDriveClient(), "root")
    cap = _ingest_one_snippet(store)
    source_doc_id = f"kb://{cap.path}"
    m = load_manifest(store)
    entry = m.get(source_doc_id)

    result = run_forget(source_doc_id=source_doc_id, project="work", manifest=m,
                        store=store, events=ListSink())

    assert result.status == "forgotten"
    assert entry.chunk_file in result.purge_checklist
    assert cap.path in result.purge_checklist


def test_resume_reruns_chunk_delete_to_reclaim_crash_window_artifact(tmp_path):
    # High finding: forget crashes after chunk_delete checkpointed; in the gap a
    # lock-free recapture + racing sync re-create the chunk (the entry tombstone
    # is written LAST, so the doc wasn't yet forgotten to block them). On resume,
    # chunk_delete must RE-RUN (not skip on the checkpoint) and reclaim the new
    # chunk — else forgotten raw text is stranded in _compiled/chunks/. We model
    # the window by leaving the chunk present under a run that already checkpointed
    # chunk_delete + raw_delete. (FAILS if chunk_delete is checkpoint-skipped.)
    from twashta.ingest import load_manifest
    store = LocalKBStore(tmp_path)
    cap = _ingest_one_snippet(store)
    source_doc_id = f"kb://{cap.path}"
    m = load_manifest(store)
    chunk = m.get(source_doc_id).chunk_file
    assert store.read_text(chunk) is not None  # window recapture/sync re-created it

    na = [f"{n}:na:no_store" for n in
          ("facts", "conflicts", "materialized_actions", "pinecone_vectors",
           "summary", "residual_signals")]
    crashed = ForgetRun(source_doc_id=source_doc_id, pre_ingest=False, complete=False,
                        steps_done=[*na, "chunk_delete", "raw_delete"])

    run_forget(source_doc_id=source_doc_id, project="work", manifest=m, store=store,
               events=ListSink(), run_loader=lambda d: crashed, run_store=lambda r: None)

    # Re-ran chunk_delete despite the checkpoint → the crash-window chunk is gone.
    assert store.read_text(chunk) is None
    assert m.get(source_doc_id).state == "forgotten"


def test_sync_lock_no_lock_yields_no_dynamo():
    # The fully-local path: no DynamoDB, no lock, single-user (nothing to race).
    from twashta.cli import _sync_lock
    with _sync_lock("work", no_lock=True) as lk:
        assert lk.dynamo is None
        assert lk.locked is False
        lk.abort_check()  # never raises without a lease to lose
