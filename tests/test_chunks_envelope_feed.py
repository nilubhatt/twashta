import pytest

from twashta.chunks import (ChunkError, chunk_dir, chunk_file_name, from_jsonl,
                            split, to_jsonl)
from twashta.envelope import Envelope
from twashta.feed import capture_snippet, detect_snippet_type
from twashta.kbstore import LocalKBStore
from twashta.manifest import Manifest


# ---- chunks ----

def test_chunking_is_deterministic_and_covers_text():
    text = ("Para one.\n\n" + "x" * 3000 + "\n\nPara two.\n\n" + "y" * 3000)
    a = split("drive://doc1", text)
    b = split("drive://doc1", text)
    assert [c.chunk_id for c in a] == [c.chunk_id for c in b]
    assert a[0].char_start == 0
    assert a[-1].char_end == len(text)
    # offsets address the source text exactly
    for c in a:
        assert text[c.char_start:c.char_end] == c.text


def test_chunk_jsonl_roundtrip():
    cs = split("drive://doc1", "hello\n\nworld " * 500)
    parsed = from_jsonl(to_jsonl(cs))
    assert set(parsed) == {c.chunk_id for c in cs}


def test_from_jsonl_raises_typed_non_leaking_error_on_corruption():
    # A crash mid-write / corrupted chunk file must surface as a typed ChunkError
    # naming the line number — NOT an opaque KeyError/ValueError, and NEVER the
    # line's text (raw document content). Covers truncated JSON, a missing field,
    # and a non-integer offset.
    good = to_jsonl(split("drive://doc1", "alpha beta gamma " * 50)).splitlines()[0]
    secret = "SENSITIVE document body text"
    cases = [
        '{"chunk_id": "c1", "source_doc_id": "drive://d", "char_start": 0',  # truncated
        f'{{"chunk_id": "c1", "char_start": 0, "char_end": 5, "text": "{secret}"}}',  # missing field
        f'{{"chunk_id": "c1", "source_doc_id": "drive://d", "char_start": "x", '
        f'"char_end": 5, "text": "{secret}"}}',  # non-int offset
    ]
    for bad in cases:
        with pytest.raises(ChunkError) as exc:
            from_jsonl(good + "\n" + bad)
        assert "line 2" in str(exc.value)
        assert secret not in str(exc.value)


def test_chunk_file_name_is_fs_safe_revision_addressed_slug():
    doc = "drive://1BxiMVs0XRA5nFMdKvBdBZ"
    name = chunk_file_name(doc, "revA")
    assert name.startswith(chunk_dir(doc) + "/")
    assert name.endswith(".jsonl")
    # filesystem-safe: no ':' anywhere, no stray '/' inside the basename
    assert ":" not in name
    assert "/" not in name.split("/")[-1].replace(".jsonl", "")
    # revision-addressed: different revisions → different files, same dir
    other = chunk_file_name(doc, "revB")
    assert other != name
    assert chunk_dir(doc) == name.rsplit("/", 1)[0] == other.rsplit("/", 1)[0]


# ---- envelope ----

def make_env(**kw):
    defaults = dict(
        source_doc_id="drive://abc",
        source_revision_id="rev1",
        source_fingerprint="sha256:f",
        doc_type="doc",
        project="work",
        source_capture_method="drive_native",
        source_authenticity="verified",
        raw_text="secret raw content",
    )
    defaults.update(kw)
    return Envelope(**defaults)


def test_persistable_envelope_strips_raw_text():
    data = make_env().to_persistable()
    assert "raw_text" not in data
    assert "secret" not in str(data)


def test_conversation_capture_is_review_gated():
    assert make_env(source_capture_method="claude_session",
                    source_authenticity="asserted").authority_capped_to_review
    assert not make_env().authority_capped_to_review


def test_unknown_doc_type_rejected():
    with pytest.raises(ValueError):
        make_env(doc_type="mystery")


# ---- feed ----

def test_feed_captures_dedupes_and_honors_tombstones(tmp_path):
    store = LocalKBStore(tmp_path)
    manifest = Manifest()
    r1 = capture_snippet(text="From: sarah\nSubject: evidence\nbody",
                         project="work", store=store, manifest=manifest)
    assert r1.status == "captured"
    assert store.read_text(r1.path) is not None

    r2 = capture_snippet(text="From: sarah\nSubject: evidence\nbody",
                         project="work", store=store, manifest=manifest)
    assert r2.status == "duplicate"

    manifest.tombstone_content(r1.content_hash)
    store.delete(r1.path)
    r3 = capture_snippet(text="From: sarah\nSubject: evidence\nbody",
                         project="work", store=store, manifest=manifest)
    assert r3.status == "tombstoned"
    assert store.read_text(r1.path) is None  # nothing recreated


def test_detect_snippet_type():
    assert detect_snippet_type("From: a@b.c\nSubject: hi") == "email"
    assert detect_snippet_type("just a chat message") == "snippet"
