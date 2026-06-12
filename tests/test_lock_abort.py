"""Lock-loss abort: if the sync-lock heartbeat fails, no further writes happen.

Both passes are gated. Pass 1 writes chunk files — a lock-protected Drive
knowledge artifact — so each chunk write is gated by `abort_check()`: a runner
that lost its lease stops staging before it can overwrite chunks a newer
lease-holder wrote. Pass 2 (`_commit_staged`) is the order-sensitive critical
section (manifest entries + events in date order) and is gated per write group.
These tests cover both: pass-1 chunk-write gating end-to-end via run_ingest, and
pass-2 manifest gating via `_commit_staged` directly."""

import pytest

from twashta.chunks import chunk_file_name
from twashta.events import ListSink
from twashta.ingest import (
    IngestReport, StagedDoc, SyncLockLost, _commit_staged, load_manifest,
    run_ingest,
)
from twashta.kbstore import LocalKBStore
from tests.test_unified_queue import FakeDrive, FakeFile, extractor_by_marker


def _staged(doc_id, date):
    return StagedDoc(
        source_doc_id=doc_id, source_revision_id="r1",
        source_fingerprint=f"sha256:{doc_id}", content_hash="md5:abc",
        doc_type="doc", project="work",
        source_capture_method="drive_native",
        processing_order_date=date, processing_order_confidence="HIGH",
        processing_order_source="content_extracted",
        document_event_date=date, document_event_confidence="HIGH",
        document_event_source="content_extracted", date_note="header",
        chunk_file=f"_compiled/chunks/{doc_id}.jsonl", chunk_ids=["chunk_0000"],
        subject=f"{doc_id}.txt", is_replacement=False,
    )


def test_abort_check_stops_writes_midstream(tmp_path):
    from twashta.manifest import Manifest
    store = LocalKBStore(tmp_path)
    m = Manifest()
    report = IngestReport()
    # Three docs with distinct dates so pass-2 commit order is deterministic.
    staged = [
        _staged("drive://a", "2026-01-01"),
        _staged("drive://b", "2026-02-01"),
        _staged("drive://c", "2026-03-01"),
    ]

    calls = {"n": 0}

    def abort_after_first():
        calls["n"] += 1
        if calls["n"] > 1:  # allow the first doc's write group, then lose the lock
            raise SyncLockLost("heartbeat failed")

    with pytest.raises(SyncLockLost):
        _commit_staged(staged, m=m, store=store, report=report, events=ListSink(),
                       replacement_hooks=None, abort_check=abort_after_first,
                       log=lambda *_: None)

    # Only the oldest doc was committed to the manifest before the abort;
    # the later docs were never reached. A re-sync idempotently redoes them.
    entries = {e.source_doc_id for e in m.entries()}
    assert entries == {"drive://a"}


def test_abort_during_pass1_stops_chunk_writes(tmp_path):
    # Finding-1 fix: chunk files are written in pass 1, but each write is gated.
    # A runner that loses its lease mid-pass-1 must stop before overwriting later
    # docs' chunk files (which a newer lease-holder may have already rewritten).
    store = LocalKBStore(tmp_path)
    files = [
        FakeFile(id="a", name="a.txt", md5_checksum="a"),
        FakeFile(id="b", name="b.txt", md5_checksum="b"),
        FakeFile(id="c", name="c.txt", md5_checksum="c"),
    ]
    texts = {"a": "DATE=2026-01-01 one", "b": "DATE=2026-02-01 two",
             "c": "DATE=2026-03-01 three"}

    calls = {"n": 0}

    def abort_after_first_doc():
        # _stage_drive calls abort_check at the loop top and again in _spool
        # before the write — 2 calls per doc. Allow doc 'a' fully, then lose it.
        calls["n"] += 1
        if calls["n"] > 2:
            raise SyncLockLost("heartbeat failed")

    with pytest.raises(SyncLockLost):
        run_ingest(
            project="work", store=store, extract_content_date=extractor_by_marker,
            drive=FakeDrive(files, texts), folder_id="f", source_folder_name="Docs",
            abort_check=abort_after_first_doc, log=lambda *_: None,
        )

    # First doc's chunk landed before the loss; later docs never got written.
    # (FakeFile default head_revision_id is "r1".)
    assert store.read_text(chunk_file_name("drive://a", "r1")) is not None
    assert store.read_text(chunk_file_name("drive://c", "r1")) is None


def test_default_abort_check_is_noop(tmp_path):
    # Without an abort_check, all docs commit (default no-op).
    store = LocalKBStore(tmp_path)
    files = [FakeFile(id="a", name="a.txt", md5_checksum="a")]
    run_ingest(project="work", store=store, extract_content_date=extractor_by_marker,
               drive=FakeDrive(files, {"a": "DATE=2026-01-01 x"}), folder_id="f",
               source_folder_name="Docs", log=lambda *_: None)
    assert len(load_manifest(store).entries()) == 1
