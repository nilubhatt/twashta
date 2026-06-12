from twashta.drive import DriveFile
from twashta.events import ListSink
from twashta.ingest import StagedDoc, classify_doc_type
from twashta.manifest import Manifest, ManifestEntry, content_fingerprint
from twashta.replacement import ReplacementRun, run_replacement


def drive_file(**kw):
    defaults = dict(id="x", name="weekly notes.gdoc", mime_type="text/plain",
                    created_time="", modified_time="", head_revision_id="r",
                    version="1", md5_checksum="m", folder_path="")
    defaults.update(kw)
    return DriveFile(**defaults)


def test_nested_transcripts_folder_classifies_by_path():
    f = drive_file(folder_path="Transcripts/Q2")
    assert classify_doc_type(f, "Meetings") == "meeting_transcript"
    # and a plain doc at the root stays a doc
    assert classify_doc_type(drive_file(), "Meetings") == "doc"


def _staged(rev="revB"):
    # Pass-1 already wrote the chunk file; replacement runs on metadata only.
    return StagedDoc(
        source_doc_id="drive://d1", source_revision_id=rev,
        source_fingerprint="sha256:f", content_hash="md5:f", doc_type="doc",
        project="work",
        source_capture_method="drive_native",
        processing_order_date="2026-02-01", processing_order_confidence="HIGH",
        processing_order_source="content_extracted",
        document_event_date="2026-02-01", document_event_confidence="HIGH",
        document_event_source="content_extracted", date_note="header",
        chunk_file="_compiled/chunks/x.jsonl", chunk_ids=["chunk_0000"],
        subject="policy.txt", is_replacement=True,
    )


def _manifest_with_doc():
    m = Manifest()
    m.record_processed(ManifestEntry(
        source_doc_id="drive://d1",
        source_fingerprint=content_fingerprint("drive://d1", "md5:old"),
        last_seen_drive_revision_id="revA",
        processed_content_revision_id="revA",
        doc_type="doc", project="work",
    ))
    return m


def test_replacement_resumes_skipping_completed_steps(tmp_path):
    m = _manifest_with_doc()
    saved: list[ReplacementRun] = []

    # A prior crashed run already did stage + the first two hook checkpoints.
    crashed = ReplacementRun(
        source_doc_id="drive://d1", old_revision="revA", new_revision="revB",
        steps_done=["stage", "pointer_safe_swap:na:no_store",
                    "retire_remainder:na:no_store"],
    )
    hook_calls = []
    run = run_replacement(
        staged=_staged(), manifest=m, events=ListSink(),
        hooks={"pointer_safe_swap": lambda s, o: hook_calls.append("swap")},
        run_store=saved.append,
        run_loader=lambda doc_id: crashed,
    )
    # The completed checkpoint was NOT re-run, even though a hook now exists.
    assert hook_calls == []
    assert run.complete
    assert run.steps_done.count("stage") == 1
    # Later steps did run (chunk rewrite recorded as done-in-pass1).
    assert any(s.startswith("chunk_rewrite") for s in run.steps_done)
    assert m.old_content_revision("drive://d1") == "revB"
    assert saved and saved[-1].complete


def test_replacement_fresh_run_when_revision_differs(tmp_path):
    m = _manifest_with_doc()
    stale = ReplacementRun(source_doc_id="drive://d1", old_revision="revA",
                           new_revision="revOLD", steps_done=["stage"], complete=False)
    run = run_replacement(
        staged=_staged(rev="revB"), manifest=m, events=ListSink(),
        run_loader=lambda doc_id: stale,
    )
    # A run for a different target revision is ignored, not resumed.
    assert run.new_revision == "revB"
    assert run.complete
