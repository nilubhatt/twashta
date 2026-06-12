"""The global chronology guarantee: every door into the KB feeds one queue."""

from dataclasses import dataclass

from twashta.feed import capture_snippet
from twashta.ingest import load_manifest, run_ingest
from twashta.kbstore import LocalKBStore
from twashta.manifest import Manifest


@dataclass
class FakeFile:
    id: str
    name: str
    mime_type: str = "text/plain"
    created_time: str = ""
    modified_time: str = ""
    head_revision_id: str = "r1"
    version: str = "1"
    md5_checksum: str = "m1"

    @property
    def source_doc_id(self):
        return f"drive://{self.id}"

    @property
    def revision_id(self):
        return self.head_revision_id

    @property
    def is_google_native(self):
        return False


class FakeDrive:
    def __init__(self, files, texts):
        self._files = files
        self._texts = texts

    def list_folder(self, folder_id):
        return self._files

    def fetch_content(self, f):
        return self._texts[f.id], None

    def content_hash(self, f, text):
        return f"md5:{f.md5_checksum}"


def extractor_by_marker(raw_text, doc_type):
    # Dates planted in the fixture text drive content extraction.
    for token in raw_text.split():
        if token.startswith("DATE="):
            return token.removeprefix("DATE="), "HIGH", "planted"
    return None, "LOW", ""


def test_drive_docs_and_snippets_write_in_one_chronological_queue(tmp_path):
    store = LocalKBStore(tmp_path)
    manifest = Manifest()
    # An OLD email snippet (content date March) captured today...
    capture_snippet(text="From: sarah@x\nSubject: old thread\nDATE=2026-03-15 body",
                    project="work", store=store, manifest=manifest)
    store.write_text("_manifest/processed_docs.json", manifest.dumps())

    # ...and two Drive docs around it (transcript May, doc with no content date
    # created in January).
    files = [
        FakeFile(id="t1", name="standup transcript", md5_checksum="a",
                 created_time="2026-05-20T00:00:00Z"),
        FakeFile(id="d1", name="notes.txt", md5_checksum="b",
                 created_time="2026-01-10T00:00:00Z"),
    ]
    texts = {"t1": "Meeting DATE=2026-05-20 discussed things",
             "d1": "no planted date here"}

    order: list[str] = []
    report = run_ingest(
        project="work",
        store=store,
        extract_content_date=extractor_by_marker,
        drive=FakeDrive(files, texts),
        folder_id="folder",
        source_folder_name="Meetings",
        log=lambda line: order.append(line),
    )
    assert len(report.ingested) == 3
    # January doc, then March email snippet, then May transcript — the snippet
    # interleaves by its CONTENT date, not capture time.
    assert "notes.txt" in order[0]
    assert "[email]" in order[1] and "order=2026-03-15" in order[1]
    assert "standup transcript" in order[2]

    # Snippet queue position came from content, not ingestion day.
    m = load_manifest(store)
    snippet_entries = [e for e in m.entries() if e.source_doc_id.startswith("kb://")]
    assert snippet_entries[0].processing_order_date == "2026-03-15"
    assert snippet_entries[0].doc_type == "email"


def test_email_snippet_without_date_falls_back_to_today_low(tmp_path):
    store = LocalKBStore(tmp_path)
    manifest = Manifest()
    capture_snippet(text="From: a@b\nSubject: undated\nno date markers",
                    project="work", store=store, manifest=manifest)
    store.write_text("_manifest/processed_docs.json", manifest.dumps())

    run_ingest(project="work", store=store, extract_content_date=extractor_by_marker,
               log=lambda *_: None)
    m = load_manifest(store)
    entry = [e for e in m.entries()][0]
    assert entry.processing_order_confidence == "LOW"
