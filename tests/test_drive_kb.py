"""DriveKBStore path traversal — duplicate-folder erasure correctness.

The Drive KB-store path can't hit a real Drive in tests, but all its Google-API
calls funnel through six leaf primitives (_list_children / _create_folder /
_create_file / _update_file / _delete_one / download_bytes). This fake overrides
ONLY those, so the duplicate-folder traversal logic under review — read/list/
delete spanning every shadow folder, write converging on min(folder) + collapsing
duplicate files — runs for real against an in-memory tree.

Drive permits duplicate names AND duplicate folders; a lock-free first-time
capture race creates shadow copies. These tests prove a forget reaches raw text
in a shadow folder and that read (this round's fix) spans too — the asymmetry
where list/delete spanned but read resolved a single path was the erasure hole.
"""

from __future__ import annotations

import pytest

from twashta.drive import FOLDER_MIME, DriveClient

ROOT = "root"


class FakeDriveClient(DriveClient):
    def __init__(self, reverse_listing=False):
        self._nodes: dict[str, dict] = {}
        self._seq = 0
        # Real Drive does NOT order list results; reverse_listing models a legal
        # ordering that differs from id/creation order, to prove read/write pick
        # the SAME (min-id) duplicate folder regardless of listing order.
        self._reverse = reverse_listing

    # zero-padded so min(id) == creation order (models the min-folder convergence)
    def _new(self, name, mime, parent, content=None) -> str:
        self._seq += 1
        fid = f"id{self._seq:04d}"
        self._nodes[fid] = {"name": name, "mime": mime, "parent": parent, "content": content}
        return fid

    # ---- leaf primitive overrides (the only Google-API surface) ----
    def _list_children(self, parent_id, name=None):
        out = [{"id": i, "name": n["name"], "mime": n["mime"]}
               for i, n in self._nodes.items()
               if n["parent"] == parent_id and (name is None or n["name"] == name)]
        if self._reverse:
            out.reverse()
        return out

    def _create_folder(self, parent_id, name):
        return self._new(name, FOLDER_MIME, parent_id)

    def _create_file(self, parent_id, name, content):
        return self._new(name, "text/plain", parent_id, content)

    def _update_file(self, file_id, content):
        self._nodes[file_id]["content"] = content

    def _delete_one(self, file_id):
        self._nodes.pop(file_id, None)  # already-gone is success

    def download_bytes(self, file_id):
        return self._nodes[file_id]["content"].encode("utf-8")

    # test helper: count physical files by name
    def _count(self, name):
        return sum(1 for n in self._nodes.values() if n["name"] == name)


def test_write_read_roundtrip():
    d = FakeDriveClient()
    d.write_text_by_path(ROOT, "_raw/snippets/abc.txt", "hello")
    assert d.read_text_by_path(ROOT, "_raw/snippets/abc.txt") == "hello"


def test_read_spans_shadow_folder():
    # THE regression this round: the file lives only under a SHADOW _raw/snippets
    # folder; the primary copy of the folder is empty. read_text must still find
    # it — a single-path resolve would return None and sync's self-heal would
    # never see the forgotten orphan hiding in the shadow folder.
    d = FakeDriveClient()
    raw1 = d._create_folder(ROOT, "_raw")
    d._create_folder(raw1, "snippets")               # primary, empty
    raw2 = d._create_folder(ROOT, "_raw")            # shadow _raw
    shadow = d._create_folder(raw2, "snippets")
    d._create_file(shadow, "abc.txt", "SECRET")

    assert d.read_text_by_path(ROOT, "_raw/snippets/abc.txt") == "SECRET"


def test_delete_spans_all_duplicate_folders():
    d = FakeDriveClient()
    raw1 = d._create_folder(ROOT, "_raw")
    s1 = d._create_folder(raw1, "snippets")
    raw2 = d._create_folder(ROOT, "_raw")
    s2 = d._create_folder(raw2, "snippets")
    d._create_file(s1, "x.txt", "A")
    d._create_file(s2, "x.txt", "A")  # shadow copy (content-addressed → identical)

    assert d.delete_by_path(ROOT, "_raw/snippets/x.txt") is True
    assert d.read_text_by_path(ROOT, "_raw/snippets/x.txt") is None
    assert d._count("x.txt") == 0  # BOTH copies erased


def test_list_spans_and_dedups():
    d = FakeDriveClient()
    raw1 = d._create_folder(ROOT, "_raw")
    s1 = d._create_folder(raw1, "snippets")
    raw2 = d._create_folder(ROOT, "_raw")
    s2 = d._create_folder(raw2, "snippets")
    d._create_file(s1, "a.txt", "A")
    d._create_file(s2, "a.txt", "A")   # duplicate name across shadow dirs
    d._create_file(s2, "b.txt", "B")
    d._create_folder(s2, "sub")        # folders excluded from names

    assert d.list_names_by_path(ROOT, "_raw/snippets") == ["a.txt", "b.txt"]


def test_write_converges_on_min_folder_and_collapses_duplicate_files():
    d = FakeDriveClient()
    d._create_folder(ROOT, "_raw")     # two shadow _raw folders pre-exist
    d._create_folder(ROOT, "_raw")

    d.write_text_by_path(ROOT, "_raw/snippets/c.txt", "v1")
    d.write_text_by_path(ROOT, "_raw/snippets/c.txt", "v2")  # update, not a new file

    assert d.read_text_by_path(ROOT, "_raw/snippets/c.txt") == "v2"
    assert d._count("c.txt") == 1            # converged on one folder, one file
    assert d._count("snippets") == 1         # created under the min _raw only


def test_delete_missing_path_is_false():
    d = FakeDriveClient()
    assert d.delete_by_path(ROOT, "_raw/snippets/nope.txt") is False
    assert d.read_text_by_path(ROOT, "_raw/snippets/nope.txt") is None


def test_mutable_manifest_divergence_fails_closed():
    # The manifest is MUTABLE. Two divergent `_manifest/` copies (a concurrent
    # --no-lock create race where each run wrote its OWN ledger) have NO
    # authoritative version — silently picking one (e.g. by min-id) could drop
    # the other's tombstones and resurrect forgotten content. Read must FAIL
    # CLOSED so the operator reconciles, regardless of Drive's listing order.
    from twashta.kbstore import KBDivergenceError
    for reverse in (False, True):
        d = FakeDriveClient(reverse_listing=reverse)
        m1 = d._create_folder(ROOT, "_manifest")
        m2 = d._create_folder(ROOT, "_manifest")
        d._create_file(m1, "processed_docs.json", "LEDGER_A")
        d._create_file(m2, "processed_docs.json", "LEDGER_B_with_extra_tombstone")
        # The manifest is read STRICT (fail closed) — see load_manifest.
        with pytest.raises(KBDivergenceError):
            d.read_text_by_path(ROOT, "_manifest/processed_docs.json", strict=True)


def test_divergent_mutable_transcript_reads_lenient_not_fail_closed():
    # A transcript is MUTABLE (meeting-keyed, overwritten on a correction). Two
    # divergent copies from a concurrent lock-free pull race must NOT brick sync
    # (a lenient read) — they resolve to the WRITE-CONVERGENT (min-folder) copy,
    # the same one the next pull overwrites. (Contrast the manifest, read strict.)
    for reverse in (False, True):
        d = FakeDriveClient(reverse_listing=reverse)
        r1 = d._create_folder(ROOT, "_raw")
        t1 = d._create_folder(r1, "transcripts")
        r2 = d._create_folder(ROOT, "_raw")
        t2 = d._create_folder(r2, "transcripts")
        d._create_file(t1, "m.txt", "PULL_A")   # min-folder copy (r1 < r2 by id)
        d._create_file(t2, "m.txt", "PULL_B")   # divergent shadow copy
        # Lenient (default) read returns the write-convergent (min) copy, no raise.
        assert d.read_text_by_path(ROOT, "_raw/transcripts/m.txt") == "PULL_A"
        # forget still reaches BOTH copies on delete (no shadow stranded).
        assert d.delete_by_path(ROOT, "_raw/transcripts/m.txt") is True
        assert d.read_text_by_path(ROOT, "_raw/transcripts/m.txt") is None


def test_erasure_guard_sees_forgotten_in_any_divergent_manifest_copy():
    # The lock-free capture erasure guard (fathom/feed) reloads the manifest to
    # catch a racing `kb forget`. Under divergent `_manifest/` folders the
    # tombstone may live in the copy a LENIENT (min-folder) read skips — so a
    # lenient guard would miss the erasure and resurrect forgotten content.
    # forgotten_in_any_manifest reads EVERY copy: forgotten-in-ANY ⟹ rolled back.
    from twashta.kbstore import (MANIFEST_PATH, DriveKBStore,
                                 forgotten_in_any_manifest)
    from twashta.manifest import Manifest, text_hash

    doc_id = "kb://_raw/transcripts/abc.txt"
    body_hash = text_hash("the corrected body")

    clean = Manifest().dumps()                 # min-folder copy: no tombstone
    forgot = Manifest()
    forgot.mark_forgotten(doc_id)
    forgot.tombstone_content(body_hash)
    forgotten_ledger = forgot.dumps()

    for reverse in (False, True):
        d = FakeDriveClient(reverse_listing=reverse)
        m1 = d._create_folder(ROOT, "_manifest")
        m2 = d._create_folder(ROOT, "_manifest")
        d._create_file(m1, "processed_docs.json", clean)            # min-folder
        d._create_file(m2, "processed_docs.json", forgotten_ledger)  # shadow
        store = DriveKBStore(d, ROOT)

        # The lenient read returns the CLEAN min-folder copy (no tombstone) —
        # this is exactly what the buggy guard relied on and would have missed.
        assert Manifest.loads(store.read_text(MANIFEST_PATH)).get(doc_id) is None
        # The fixed guard spans all copies and sees the forgotten/tombstoned doc.
        assert forgotten_in_any_manifest(store, doc_id, body_hash) is True


def test_identical_duplicate_copies_read_fine():
    # Content-addressed (or coincidentally identical) duplicates are byte-equal,
    # so they read normally under either mode — no false-positive divergence.
    d = FakeDriveClient()
    m1 = d._create_folder(ROOT, "_manifest")
    m2 = d._create_folder(ROOT, "_manifest")
    d._create_file(m1, "processed_docs.json", "SAME")
    d._create_file(m2, "processed_docs.json", "SAME")
    assert d.read_text_by_path(ROOT, "_manifest/processed_docs.json", strict=True) == "SAME"


def test_single_copy_in_shadow_reads_without_divergence():
    # The self-heal orphan case: the file lives in exactly one (shadow) folder,
    # the other is empty → one copy → reads fine (no false divergence).
    d = FakeDriveClient()
    d._create_folder(ROOT, "_manifest")                       # empty primary
    m2 = d._create_folder(ROOT, "_manifest")                  # shadow with the file
    d._create_file(m2, "processed_docs.json", "ONLY")
    assert d.read_text_by_path(ROOT, "_manifest/processed_docs.json") == "ONLY"


def test_read_ignores_folder_named_like_the_file():
    # P1 (audit): a folder whose name equals the requested file leaf must not be
    # downloaded as if it were the file (would crash get_media on real Drive).
    d = FakeDriveClient()
    raw = d._create_folder(ROOT, "_raw")
    d._create_folder(raw, "abc.txt")   # a FOLDER named like a file
    assert d.read_text_by_path(ROOT, "_raw/abc.txt") is None
    # and once a real file exists alongside, it's the one read
    d._create_file(raw, "abc.txt", "REAL")
    assert d.read_text_by_path(ROOT, "_raw/abc.txt") == "REAL"


def test_repair_reconciles_divergent_manifests_then_reads_clean():
    # End-to-end repair over the in-memory Drive: two divergent `_manifest/`
    # folders fail closed; reconcile unions the tombstones, leaves ONE copy, and
    # the manifest reads clean afterward — neither tombstone lost (no resurrection).
    from twashta.kbstore import DriveKBStore, KBDivergenceError, MANIFEST_PATH
    from twashta.ingest import load_manifest
    from twashta.manifest import Manifest

    d = FakeDriveClient()
    store = DriveKBStore(d, ROOT)
    mf1 = d._create_folder(ROOT, "_manifest")
    mf2 = d._create_folder(ROOT, "_manifest")
    a = Manifest()
    a.tombstone_content("md5:A")
    b = Manifest()
    b.tombstone_content("md5:B")
    d._create_file(mf1, "processed_docs.json", a.dumps())
    d._create_file(mf2, "processed_docs.json", b.dumps())

    with pytest.raises(KBDivergenceError):   # fail closed before repair (strict)
        load_manifest(store)

    # The repair logic (cmd_repair_manifest wraps this under the lock):
    copies = store.read_all_text(MANIFEST_PATH)
    merged = Manifest.reconcile([Manifest.loads(c) for c in copies])
    store.consolidate(MANIFEST_PATH, merged.dumps())   # write-before-delete

    result = load_manifest(store)            # reads clean now (one copy)
    assert result.is_content_tombstoned("md5:A")
    assert result.is_content_tombstoned("md5:B")
    assert len(store.read_all_text(MANIFEST_PATH)) == 1  # exactly one copy left


def test_repair_consolidate_writes_merged_before_deleting():
    # The write-before-delete invariant: if a delete fails mid-consolidate, the
    # merged copy must already be durable — there is NEVER a window with zero
    # manifest copies (which would read as empty and drop every tombstone).
    from twashta.kbstore import DriveKBStore, MANIFEST_PATH
    from twashta.manifest import Manifest

    class _DeleteFails(FakeDriveClient):
        def _delete_one(self, file_id):
            raise RuntimeError("network blip during stale-copy delete")

    d = _DeleteFails()
    store = DriveKBStore(d, ROOT)
    mf1 = d._create_folder(ROOT, "_manifest")
    mf2 = d._create_folder(ROOT, "_manifest")
    a = Manifest()
    a.tombstone_content("md5:A")
    b = Manifest()
    b.tombstone_content("md5:B")
    d._create_file(mf1, "processed_docs.json", a.dumps())
    d._create_file(mf2, "processed_docs.json", b.dumps())

    merged = Manifest.reconcile([a, b])
    with pytest.raises(RuntimeError):        # delete blows up...
        store.consolidate(MANIFEST_PATH, merged.dumps())

    # ...but the merged copy was written first, so it survives — and it carries
    # BOTH tombstones (no resurrection). Re-running repair converges.
    copies = store.read_all_text(MANIFEST_PATH)
    assert any("md5:A" in c and "md5:B" in c for c in copies)  # merged copy is durable


def test_consolidate_deletes_gated_by_abort_check():
    # The stale-copy deletes run inside the locked critical section, so a lost
    # lease must stop them — and because the merged canonical is already durable,
    # aborting is non-corrupting (re-run converges).
    from twashta.kbstore import DriveKBStore, MANIFEST_PATH
    from twashta.manifest import Manifest

    d = FakeDriveClient()
    store = DriveKBStore(d, ROOT)
    mf1 = d._create_folder(ROOT, "_manifest")
    mf2 = d._create_folder(ROOT, "_manifest")
    a = Manifest()
    a.tombstone_content("md5:A")
    b = Manifest()
    b.tombstone_content("md5:B")
    d._create_file(mf1, "processed_docs.json", a.dumps())
    d._create_file(mf2, "processed_docs.json", b.dumps())

    merged = Manifest.reconcile([a, b])

    def lost():
        raise RuntimeError("lease lost")

    with pytest.raises(RuntimeError):
        store.consolidate(MANIFEST_PATH, merged.dumps(), abort_check=lost)

    # Canonical merged copy is durable (written before the gated deletes).
    copies = store.read_all_text(MANIFEST_PATH)
    assert any("md5:A" in c and "md5:B" in c for c in copies)
