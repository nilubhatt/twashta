import pytest

from twashta.chunks import chunk_file_name, from_jsonl
from twashta.events import Event, ListSink
from twashta.ingest import load_manifest, run_ingest, save_manifest
from twashta.kbstore import LocalKBStore
from tests.test_unified_queue import FakeDrive, FakeFile, extractor_by_marker


def _first_run(tmp_path, text="v1 DATE=2026-02-01 original content"):
    store = LocalKBStore(tmp_path)
    files = [FakeFile(id="d1", name="policy.txt", md5_checksum="h1",
                      head_revision_id="revA", created_time="2026-02-01T00:00:00Z")]
    sink = ListSink()
    run_ingest(project="work", store=store, extract_content_date=extractor_by_marker,
               drive=FakeDrive(files, {"d1": text}), folder_id="f",
               source_folder_name="Docs", events=sink, log=lambda *_: None)
    return store, sink


def test_doc_ingested_event_emitted_with_provenance(tmp_path):
    _, sink = _first_run(tmp_path)
    kinds = [e.event_type for e in sink.events]
    assert kinds == ["DOC_INGESTED"]
    detail = sink.events[0].detail
    assert detail["source_doc_id"] == "drive://d1"
    assert detail["replaced_prior_revision"] is False


def test_date_provenance_and_note_persisted_in_manifest(tmp_path):
    # Date SOURCE + the extractor's note are persisted alongside confidence, so
    # later review/investigation can see WHY a date was chosen — and from which
    # signal — without re-extracting. (Survives the manifest dumps/loads cycle.)
    store, _ = _first_run(tmp_path)  # drive doc with a planted content date
    e = load_manifest(store).get("drive://d1")
    # A plain doc orders by file-created metadata; its event date came from content.
    assert e.processing_order_source == "drive_created_time"
    assert e.document_event_source == "content_extracted"
    assert e.date_note == "planted"  # the extractor's note round-trips through disk


def test_chunk_ids_recorded_in_manifest(tmp_path):
    store, _ = _first_run(tmp_path)
    entry = load_manifest(store).get("drive://d1")
    assert entry.chunk_ids  # direct index, not just the file path
    jsonl = store.read_text(entry.chunk_file)
    assert set(entry.chunk_ids) == set(from_jsonl(jsonl))


def test_source_replaced_cascade_rewrites_chunks_and_advances_revision(tmp_path):
    store, _ = _first_run(tmp_path)

    # Content edit: new revision, new hash, new text.
    files = [FakeFile(id="d1", name="policy.txt", md5_checksum="h2",
                      head_revision_id="revB", created_time="2026-02-01T00:00:00Z")]
    sink = ListSink()
    hook_calls = []
    report = run_ingest(
        project="work", store=store, extract_content_date=extractor_by_marker,
        drive=FakeDrive(files, {"d1": "v2 DATE=2026-02-01 changed content"}),
        folder_id="f", source_folder_name="Docs", events=sink,
        replacement_hooks={
            "materialized_actions": lambda env, old: hook_calls.append(("actions", old)),
        },
        log=lambda *_: None,
    )
    assert report.ingested == ["policy.txt"]

    # The cascade swept the ORIGINAL content revision (revA), not last-seen noise.
    assert hook_calls == [("actions", "revA")]

    # The manifest now points at the NEW revision's chunk file (new text);
    # the OLD revision's chunk file is retired — raw text is a deletion surface.
    entry = load_manifest(store).get("drive://d1")
    jsonl = store.read_text(entry.chunk_file)
    assert "changed content" in jsonl
    assert "original content" not in jsonl
    assert store.read_text(chunk_file_name("drive://d1", "revA")) is None
    assert entry.chunk_file == chunk_file_name("drive://d1", "revB")

    # Events: SOURCE_REPLACED then DOC_INGESTED for the new revision.
    kinds = [e.event_type for e in sink.events]
    assert kinds == ["SOURCE_REPLACED", "DOC_INGESTED"]
    assert sink.events[0].detail["old_revision"] == "revA"
    assert sink.events[0].detail["new_revision"] == "revB"
    assert sink.events[1].detail["replaced_prior_revision"] is True

    # Manifest advanced only through the cascade's completion.
    entry = load_manifest(store).get("drive://d1")
    assert entry.processed_content_revision_id == "revB"


def test_old_chunk_retirement_is_crash_safe_via_manifest_gc_queue(tmp_path):
    # P1-1 fix: if the GC drain crashes after the manifest pointer advanced, the
    # old-revision chunk must NOT be orphaned forever (the cheap guard would skip
    # the doc on every future sync). The retirement is queued IN the manifest
    # (persisted with the pointer advance), so the next sync reclaims it.
    store, _ = _first_run(tmp_path)
    old_chunk = chunk_file_name("drive://d1", "revA")
    assert store.read_text(old_chunk) is not None  # written by the first run

    files = [FakeFile(id="d1", name="policy.txt", md5_checksum="h2",
                      head_revision_id="revB", created_time="2026-02-01T00:00:00Z")]
    drive = FakeDrive(files, {"d1": "v2 DATE=2026-02-01 changed content"})

    # Simulate a crash during the GC drain (delete raises).
    real_delete = store.delete

    def boom(path):
        raise RuntimeError("crash during gc drain")

    store.delete = boom  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        run_ingest(project="work", store=store, extract_content_date=extractor_by_marker,
                   drive=drive, folder_id="f", source_folder_name="Docs",
                   log=lambda *_: None)

    # Pointer advanced AND the retirement survived in the persisted GC queue.
    m = load_manifest(store)
    assert m.get("drive://d1").chunk_file == chunk_file_name("drive://d1", "revB")
    assert old_chunk in m.pending_chunk_gc()
    assert store.read_text(old_chunk) is not None  # not deleted yet (crashed)

    # Next sync drains the queue — orphan raw text reclaimed, queue cleared.
    store.delete = real_delete  # type: ignore[method-assign]
    run_ingest(project="work", store=store, extract_content_date=extractor_by_marker,
               drive=FakeDrive(files, {"d1": "v2 DATE=2026-02-01 changed content"}),
               folder_id="f", source_folder_name="Docs", log=lambda *_: None)
    assert store.read_text(old_chunk) is None
    assert load_manifest(store).pending_chunk_gc() == []


def test_replacement_retires_legacy_flat_chunk_file(tmp_path):
    # A manifest written before revision-addressing records a FLAT chunk path
    # (outside the per-doc dir). Replacement must retire whatever path the entry
    # records (authoritative), not a recomputed versioned path — else the old
    # flat file's raw text survives forever.
    store, _ = _first_run(tmp_path)  # entry at revA
    m = load_manifest(store)
    legacy_flat = "_compiled/chunks/legacy_d1.jsonl"
    store.write_text(legacy_flat, '{"chunk_id": "chunk_0000", "text": "old raw"}')
    m.get("drive://d1").chunk_file = legacy_flat  # simulate a pre-migration entry
    save_manifest(store, m)

    files = [FakeFile(id="d1", name="policy.txt", md5_checksum="h2",
                      head_revision_id="revB", created_time="2026-02-01T00:00:00Z")]
    run_ingest(project="work", store=store, extract_content_date=extractor_by_marker,
               drive=FakeDrive(files, {"d1": "v2 DATE=2026-02-01 changed content"}),
               folder_id="f", source_folder_name="Docs", log=lambda *_: None)

    assert store.read_text(legacy_flat) is None  # legacy raw text retired
    new_entry = load_manifest(store).get("drive://d1")
    assert new_entry.chunk_file == chunk_file_name("drive://d1", "revB")
    assert store.read_text(new_entry.chunk_file) is not None


def test_transcript_intake_staged_as_meeting_transcript(tmp_path):
    store = LocalKBStore(tmp_path)
    store.write_text("_raw/transcripts/abc.txt",
                     "Meeting transcript: QBR\nDATE=2026-04-02\nSarah: hello")
    sink = ListSink()
    run_ingest(project="work", store=store, extract_content_date=extractor_by_marker,
               events=sink, log=lambda *_: None)
    entry = [e for e in load_manifest(store).entries()][0]
    assert entry.doc_type == "meeting_transcript"
    assert entry.processing_order_date == "2026-04-02"  # content-ordered
    assert sink.events[0].detail["capture"] == "fathom_api"


def test_unknown_event_type_rejected():
    try:
        Event(event_type="NOT_A_THING", project="work", entity="doc")
        raise AssertionError("should have raised")
    except ValueError:
        pass
