"""Fathom intake — every transport/decoding failure normalizes to FathomError.

The _get() helper talks to the Fathom REST API via urllib. A raw HTTPError /
URLError / timeout / non-JSON body must never escape unwrapped, or callers that
catch FathomError would miss it. These drive _get through monkeypatched urlopen
failure modes and assert the single exception type with a useful message.
"""

from __future__ import annotations

import io
import urllib.error

import pytest

from twashta import fathom
from twashta.fathom import FathomError


@pytest.fixture(autouse=True)
def _api_key(monkeypatch):
    monkeypatch.setenv("FATHOM_API_KEY", "test-key")


def _patch_urlopen(monkeypatch, raiser):
    def fake_urlopen(req, timeout=None):
        raise raiser()
    monkeypatch.setattr(fathom.urllib.request, "urlopen", fake_urlopen)


def test_missing_api_key_raises_fathom_error(monkeypatch):
    monkeypatch.delenv("FATHOM_API_KEY", raising=False)
    with pytest.raises(FathomError, match="FATHOM_API_KEY"):
        fathom._get("/meetings/1/transcript")


def test_http_401_maps_to_auth_error(monkeypatch):
    def raiser():
        return urllib.error.HTTPError(
            url="x", code=401, msg="Unauthorized", hdrs=None,
            fp=io.BytesIO(b"nope"),
        )
    _patch_urlopen(monkeypatch, raiser)
    with pytest.raises(FathomError, match="auth failed"):
        fathom._get("/meetings/1/transcript")


def test_http_500_reports_status_but_never_leaks_body(monkeypatch):
    # A 5xx can stream a partial transcript; FathomError reaches stderr, so the
    # response body must NOT appear in the message — status + path only.
    def raiser():
        return urllib.error.HTTPError(
            url="x", code=500, msg="Server Error", hdrs=None,
            fp=io.BytesIO(b"CONFIDENTIAL transcript excerpt"),
        )
    _patch_urlopen(monkeypatch, raiser)
    with pytest.raises(FathomError, match="HTTP 500") as exc:
        fathom._get("/meetings/1/transcript")
    assert "CONFIDENTIAL" not in str(exc.value)


def test_url_error_maps_to_fathom_error(monkeypatch):
    _patch_urlopen(monkeypatch, lambda: urllib.error.URLError("connection refused"))
    with pytest.raises(FathomError, match="failed"):
        fathom._get("/meetings/1/transcript")


def test_timeout_maps_to_fathom_error(monkeypatch):
    _patch_urlopen(monkeypatch, lambda: TimeoutError("slow"))
    with pytest.raises(FathomError, match="timed out"):
        fathom._get("/meetings/1/transcript")


def test_non_json_body_maps_to_fathom_error_without_leaking_body(monkeypatch):
    # If Fathom returns a transcript with the wrong content-type, json.loads
    # raises — the error must identify the body by length + hash, NEVER echo it
    # (the body is raw transcript text and the message reaches stderr).
    secret = b"Sarah: CONFIDENTIAL board discussion verbatim"
    class _Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return secret
    monkeypatch.setattr(fathom.urllib.request, "urlopen",
                        lambda req, timeout=None: _Resp())
    with pytest.raises(FathomError, match="non-JSON") as exc:
        fathom._get("/meetings/1/transcript")
    msg = str(exc.value)
    assert "CONFIDENTIAL" not in msg and "Sarah" not in msg
    assert "sha256:" in msg and f"{len(secret)} bytes" in msg


def test_non_dict_segment_does_not_raise(monkeypatch):
    # A legacy/mixed transcript shape (a segment that is a bare string, not a
    # {speaker,text} dict) must not raise AttributeError past FathomError.
    monkeypatch.setattr(fathom, "_get", lambda path: {
        "title": "Sync",
        "transcript": [
            {"speaker": {"display_name": "Sarah"}, "text": "hi"},
            "raw legacy line",
            {"text": "no speaker"},
        ],
    })
    title, text, _ = fathom.fetch_transcript("m1")
    assert "Sarah: hi" in text
    assert "raw legacy line" in text


# ---- meeting-date metadata: chronology provenance ----

def test_meeting_date_extracted_from_common_fields():
    from twashta.fathom import _meeting_date
    assert _meeting_date({"scheduled_start_time": "2026-02-01T14:00:00Z"}) == "2026-02-01"
    assert _meeting_date({"meeting": {"started_at": "2026-03-09T09:30:00-05:00"}}) == "2026-03-09"
    assert _meeting_date({"meeting_date": "2026-04-15"}) == "2026-04-15"
    assert _meeting_date({"title": "no date here"}) is None          # nothing usable
    assert _meeting_date({"started_at": "not-a-date-string"}) is None  # not parseable


def test_ambiguous_and_creation_fields_are_not_meeting_dates():
    # Finding (Medium): a record-creation timestamp (`created_at`) or a bare
    # `date` must NOT be promoted to a HIGH-confidence meeting date.
    from twashta.fathom import _meeting_date
    assert _meeting_date({"created_at": "2026-01-01T00:00:00Z"}) is None
    assert _meeting_date({"date": "2026-01-01"}) is None
    # ...but an unambiguous occurrence field still wins even alongside created_at.
    assert _meeting_date({"created_at": "2026-01-01T00:00:00Z",
                          "started_at": "2026-02-01T10:00:00Z"}) == "2026-02-01"


def test_capture_stamps_meeting_date_into_header(tmp_path, monkeypatch):
    from twashta.kbstore import LocalKBStore
    from twashta.manifest import Manifest
    monkeypatch.setattr(fathom, "_get", lambda path: {
        "title": "Q2 Planning",
        "scheduled_start_time": "2026-02-01T14:00:00Z",
        "transcript": [{"speaker": {"display_name": "Sarah"}, "text": "let's begin"}],
    })
    store = LocalKBStore(tmp_path)
    result = fathom.capture_transcript(meeting_id="m1", project="work",
                                       store=store, manifest=Manifest())
    assert result.status == "captured"
    body = store.read_text(result.path)
    assert "Meeting date: 2026-02-01" in body   # authoritative chronology anchor
    assert "Sarah: let's begin" in body


def test_capture_without_meeting_date_omits_header_line(tmp_path, monkeypatch):
    # API supplies no date → no "Meeting date:" line (the documented fallback,
    # chronology then defers to content extraction / ingestion day).
    from twashta.kbstore import LocalKBStore
    from twashta.manifest import Manifest
    monkeypatch.setattr(fathom, "_get", lambda path: {
        "title": "Sync", "transcript": "Unknown: hello"})
    store = LocalKBStore(tmp_path)
    result = fathom.capture_transcript(meeting_id="m2", project="work",
                                       store=store, manifest=Manifest())
    assert "Meeting date:" not in store.read_text(result.path)


def test_backfilled_transcript_orders_by_meeting_date_not_ingestion_day(tmp_path, monkeypatch):
    # End-to-end: a backfilled meeting with NO date in title/body still orders by
    # its Fathom meeting date — the stamped header is read by content extraction.
    import re

    from twashta.ingest import load_manifest, run_ingest
    from twashta.kbstore import LocalKBStore
    from twashta.manifest import Manifest
    monkeypatch.setattr(fathom, "_get", lambda path: {
        "title": "Backfilled meeting",                       # no date in title
        "started_at": "2025-11-20T10:00:00Z",                # but Fathom knows it
        "transcript": "Unknown: historical discussion, no date in the text"})
    store = LocalKBStore(tmp_path)
    cap = fathom.capture_transcript(meeting_id="m3", project="work",
                                    store=store, manifest=Manifest())

    def extractor(raw_text, doc_type):  # stands in for the LLM, reads the header
        m = re.search(r"Meeting date:\s*(\d{4}-\d{2}-\d{2})", raw_text)
        return (m.group(1), "HIGH", "header") if m else (None, "LOW", "")

    run_ingest(project="work", store=store, extract_content_date=extractor,
               include_snippets=True, log=lambda *_: None)
    e = load_manifest(store).get(f"kb://{cap.path}")
    assert e.processing_order_date == "2025-11-20"          # meeting day, not today
    assert e.processing_order_source == "content_extracted"
    assert e.processing_order_confidence == "HIGH"


def test_undated_transcript_falls_back_to_ingestion_day(tmp_path, monkeypatch):
    # Documented fallback: no Fathom date AND no date in content → ingestion day,
    # LOW confidence (so it can't drive conflict resolution).
    import datetime as _dt

    from twashta.ingest import load_manifest, run_ingest
    from twashta.kbstore import LocalKBStore
    from twashta.manifest import Manifest
    monkeypatch.setattr(fathom, "_get", lambda path: {
        "title": "Undated", "transcript": "Unknown: no date anywhere"})
    store = LocalKBStore(tmp_path)
    cap = fathom.capture_transcript(meeting_id="m4", project="work",
                                    store=store, manifest=Manifest())
    run_ingest(project="work", store=store,
               extract_content_date=lambda raw, dt_: (None, "LOW", ""),
               include_snippets=True, log=lambda *_: None)
    e = load_manifest(store).get(f"kb://{cap.path}")
    assert e.processing_order_date == _dt.date.today().isoformat()
    assert e.processing_order_source == "ingestion_time"
    assert e.processing_order_confidence == "LOW"


# ---- erasure identity is the stable provider key, not the synthesized body ----

def test_transcript_path_is_stable_regardless_of_meeting_date_header(tmp_path, monkeypatch):
    # Identity = meeting id + raw transcript, excluding Twashta-added headers.
    # The same meeting yields the same path whether or not a Meeting date header
    # is stamped — so a header-format change can't fork the identity.
    from twashta.kbstore import LocalKBStore
    from twashta.manifest import Manifest

    text = "Unknown: the actual transcript content"

    def cap(resp, sub):
        monkeypatch.setattr(fathom, "_get", lambda path: resp)
        store = LocalKBStore(tmp_path / sub)
        return fathom.capture_transcript(meeting_id="M9", project="work",
                                         store=store, manifest=Manifest())

    c_with = cap({"title": "T", "started_at": "2026-02-01T00:00:00Z",
                  "transcript": text}, "a")
    c_without = cap({"title": "T", "transcript": text}, "b")
    assert c_with.path == c_without.path  # date header excluded from identity


def test_forgotten_transcript_cannot_resurrect_via_header_change(tmp_path, monkeypatch):
    # Finding (High): capture WITHOUT a date, forget it, then re-pull the SAME
    # meeting WITH a date header (Fathom started returning metadata). The
    # synthesized body now differs, but the stable provider-key path is unchanged
    # → the forget tombstone still catches it → no resurrection.
    from twashta.events import ListSink
    from twashta.forget import run_forget
    from twashta.ingest import load_manifest, save_manifest
    from twashta.kbstore import LocalKBStore
    from twashta.manifest import Manifest

    text = "Unknown: the actual transcript content"
    store = LocalKBStore(tmp_path)

    monkeypatch.setattr(fathom, "_get", lambda p: {"title": "Standup", "transcript": text})
    cap = fathom.capture_transcript(meeting_id="M-42", project="work",
                                    store=store, manifest=Manifest())
    assert cap.status == "captured"
    source_doc_id = f"kb://{cap.path}"

    run_forget(source_doc_id=source_doc_id, project="work", manifest=Manifest(),
               store=store, events=ListSink(),
               persist_manifest=lambda mm: save_manifest(store, mm))
    assert load_manifest(store).get(source_doc_id).state == "forgotten"
    assert store.read_text(cap.path) is None  # forget deleted the raw file

    # Re-pull the same meeting, now WITH a meeting-date header.
    monkeypatch.setattr(fathom, "_get", lambda p: {
        "title": "Standup", "scheduled_start_time": "2026-02-01T09:00:00Z",
        "transcript": text})
    recap = fathom.capture_transcript(meeting_id="M-42", project="work",
                                      store=store, manifest=load_manifest(store))

    assert recap.status == "tombstoned"        # resurrection blocked
    assert store.read_text(cap.path) is None    # nothing re-written


# ---- meeting identity: corrections replace (not duplicate); forget by meeting ----

def test_fathom_correction_replaces_not_duplicates(tmp_path, monkeypatch):
    # A Fathom correction (same meeting, edited transcript) must REPLACE the
    # prior transcript via the replacement cascade — one manifest entry, revision
    # advanced, old chunk retired, SOURCE_REPLACED emitted — NOT fork a duplicate.
    from twashta.events import ListSink
    from twashta.ingest import load_manifest, run_ingest
    from twashta.kbstore import LocalKBStore
    from twashta.manifest import Manifest
    from tests.test_unified_queue import extractor_by_marker

    store = LocalKBStore(tmp_path)

    def sync(sink):
        run_ingest(project="work", store=store, extract_content_date=extractor_by_marker,
                   include_snippets=True, events=sink, log=lambda *_: None)

    monkeypatch.setattr(fathom, "_get", lambda p: {
        "title": "Standup", "started_at": "2026-01-01T09:00:00Z",
        "transcript": "DATE=2026-01-01 Unknown: original discussion"})
    cap = fathom.capture_transcript(meeting_id="M1", project="work",
                                    store=store, manifest=Manifest())
    sync(ListSink())
    source_doc_id = f"kb://{cap.path}"
    old_chunk = load_manifest(store).get(source_doc_id).chunk_file
    assert "original" in store.read_text(old_chunk)

    # The SAME meeting, corrected transcript text.
    monkeypatch.setattr(fathom, "_get", lambda p: {
        "title": "Standup", "started_at": "2026-01-01T09:00:00Z",
        "transcript": "DATE=2026-01-01 Unknown: corrected discussion"})
    cap2 = fathom.capture_transcript(meeting_id="M1", project="work",
                                     store=store, manifest=load_manifest(store))
    assert cap2.status == "captured"   # overwrote the meeting's stable file
    assert cap2.path == cap.path       # SAME meeting path (not a new doc)
    sink = ListSink()
    sync(sink)

    m = load_manifest(store)
    entries = [e for e in m.entries() if e.source_doc_id == source_doc_id]
    assert len(entries) == 1                       # ONE entry, not a duplicate
    new_chunk = entries[0].chunk_file
    assert "corrected" in store.read_text(new_chunk)
    assert new_chunk != old_chunk                  # revision advanced
    assert store.read_text(old_chunk) is None      # old revision's chunk retired
    assert "SOURCE_REPLACED" in [e.event_type for e in sink.events]


def test_forget_meeting_blocks_corrected_recapture(tmp_path, monkeypatch):
    # Forget is BY MEETING: forgetting a meeting blocks a later re-pull even if
    # Fathom returns corrected transcript text (different content).
    from twashta.events import ListSink
    from twashta.forget import run_forget
    from twashta.ingest import load_manifest, run_ingest, save_manifest
    from twashta.kbstore import LocalKBStore
    from twashta.manifest import Manifest
    from tests.test_unified_queue import extractor_by_marker

    store = LocalKBStore(tmp_path)
    monkeypatch.setattr(fathom, "_get", lambda p: {
        "title": "Standup", "transcript": "DATE=2026-01-01 Unknown: original"})
    cap = fathom.capture_transcript(meeting_id="M2", project="work",
                                    store=store, manifest=Manifest())
    run_ingest(project="work", store=store, extract_content_date=extractor_by_marker,
               include_snippets=True, log=lambda *_: None)
    source_doc_id = f"kb://{cap.path}"

    run_forget(source_doc_id=source_doc_id, project="work",
               manifest=load_manifest(store), store=store, events=ListSink(),
               persist_manifest=lambda mm: save_manifest(store, mm))

    monkeypatch.setattr(fathom, "_get", lambda p: {
        "title": "Standup", "transcript": "DATE=2026-01-01 Unknown: corrected text"})
    recap = fathom.capture_transcript(meeting_id="M2", project="work",
                                      store=store, manifest=load_manifest(store))
    assert recap.status == "tombstoned"        # blocked despite different text
    assert store.read_text(cap.path) is None
