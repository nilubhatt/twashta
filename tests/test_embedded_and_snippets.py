import io
import zipfile

from twashta.embedded import DOCX_MIME, PPTX_MIME, embedded_created, extract_text
from twashta.feed import capture_snippet
from twashta.ingest import ingest_snippets, load_manifest
from twashta.kbstore import LocalKBStore
from twashta.manifest import Manifest


def make_ooxml(core_created: str | None, parts: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        if core_created:
            z.writestr("docProps/core.xml", f"""<?xml version="1.0"?>
<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
 xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
 <dcterms:created xsi:type="dcterms:W3CDTF">{core_created}</dcterms:created>
</cp:coreProperties>""")
        for name, content in parts.items():
            z.writestr(name, content)
    return buf.getvalue()


DOCX_DOC = """<?xml version="1.0"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
 <w:body>
  <w:p><w:r><w:t>Access reviews are </w:t></w:r><w:r><w:t>quarterly.</w:t></w:r></w:p>
  <w:p><w:r><w:t>Second paragraph.</w:t></w:r></w:p>
 </w:body>
</w:document>"""

PPTX_SLIDE = """<?xml version="1.0"?>
<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
 xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
 <p:cSld><p:spTree><p:sp><p:txBody>
   <a:p><a:r><a:t>February 2026 review</a:t></a:r></a:p>
 </p:txBody></p:sp></p:spTree></p:cSld>
</p:sld>"""


def test_docx_embedded_created_and_text():
    data = make_ooxml("2026-03-04T10:00:00Z", {"word/document.xml": DOCX_DOC})
    assert embedded_created(data, DOCX_MIME) == "2026-03-04"
    text = extract_text(data, DOCX_MIME)
    assert "Access reviews are quarterly." in text
    assert "Second paragraph." in text


def test_pptx_embedded_created_and_text():
    data = make_ooxml("2026-01-15T08:30:00+05:30", {"ppt/slides/slide1.xml": PPTX_SLIDE})
    assert embedded_created(data, PPTX_MIME) == "2026-01-15"
    assert "February 2026 review" in extract_text(data, PPTX_MIME)


def test_missing_or_malformed_metadata_returns_none():
    data = make_ooxml(None, {"word/document.xml": DOCX_DOC})
    assert embedded_created(data, DOCX_MIME) is None
    assert embedded_created(b"not a zip at all", DOCX_MIME) is None
    assert extract_text(b"garbage", PPTX_MIME) is None


def fixed_extractor(date, conf="MEDIUM"):
    def extract(raw_text, doc_type):
        return date, conf, "test"
    return extract


def test_feed_then_ingest_snippets_roundtrip(tmp_path):
    store = LocalKBStore(tmp_path)
    manifest = Manifest()
    r = capture_snippet(text="From: sarah@x\nSubject: evidence\nSend it by Friday.",
                        project="work", store=store, manifest=manifest)
    # capture writes the file; ingest reads its own manifest from the store
    store.write_text("_manifest/processed_docs.json", manifest.dumps())

    rep1 = ingest_snippets(project="work", store=store,
                           extract_content_date=fixed_extractor("2026-06-11"),
                           log=lambda *_: None)
    assert rep1.ingested == [r.path.split("/")[-1]]
    m = load_manifest(store)
    entry = m.get(f"kb://{r.path}")
    assert entry is not None
    assert entry.doc_type == "email"
    assert entry.document_event_date == "2026-06-11"
    assert store.read_text(entry.chunk_file) is not None

    # Second run is a no-op: settled, not re-ingested.
    rep2 = ingest_snippets(project="work", store=store,
                           extract_content_date=fixed_extractor("2026-06-11"),
                           log=lambda *_: None)
    assert rep2.ingested == []
    assert rep2.unchanged == 1
    assert f"kb://{r.path}" in rep2.settled_doc_ids


def test_tombstoned_snippet_not_ingested(tmp_path):
    store = LocalKBStore(tmp_path)
    manifest = Manifest()
    r = capture_snippet(text="forget me", project="work", store=store, manifest=manifest)
    manifest.tombstone_content(r.content_hash)
    store.write_text("_manifest/processed_docs.json", manifest.dumps())

    rep = ingest_snippets(project="work", store=store,
                          extract_content_date=fixed_extractor(None, "LOW"),
                          log=lambda *_: None)
    assert rep.ingested == []
    assert rep.forgotten_skipped
    assert f"kb://{r.path}" in rep.settled_doc_ids  # tombstoned = final state
