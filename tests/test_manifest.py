from twashta.manifest import Manifest, ManifestEntry, content_fingerprint


def entry(doc_id="drive://abc", **kw):
    defaults = dict(
        source_doc_id=doc_id,
        source_fingerprint=content_fingerprint(doc_id, "md5:111"),
        last_seen_drive_revision_id="rev1",
        processed_content_revision_id="rev1",
        processing_order_date="2026-03-01",
        document_event_date="2026-02-18",
        doc_type="doc",
        project="work",
        entities=["sarah_chen"],
        topics=["soc2"],
    )
    defaults.update(kw)
    return ManifestEntry(**defaults)


def test_roundtrip_serialization():
    m = Manifest()
    m.record_processed(entry())
    m.tombstone_content("deadbeef")
    m2 = Manifest.loads(m.dumps())
    assert m2.get("drive://abc").project == "work"
    assert m2.classify_content("snippet://x", "deadbeef", "-") == "forgotten"


def test_cheap_guard_skips_only_matching_revision():
    m = Manifest()
    m.record_processed(entry())
    assert m.cheap_guard_skip("drive://abc", "rev1")
    assert not m.cheap_guard_skip("drive://abc", "rev2")
    assert not m.cheap_guard_skip("drive://other", "rev1")


def test_metadata_only_edit_advances_last_seen_not_content_revision():
    m = Manifest()
    m.record_processed(entry())
    # Same content hash, new Drive revision = metadata-only edit.
    assert m.classify_content("drive://abc", "md5:111", "rev2") == "metadata_only"
    m.advance_last_seen("drive://abc", "rev2")
    assert m.cheap_guard_skip("drive://abc", "rev2")
    # The cascade must still target the revision facts came from.
    assert m.old_content_revision("drive://abc") == "rev1"


def test_content_change_after_metadata_edit_sweeps_original_revision():
    # The exact failure the split prevents: A -> metadata edit B -> content edit C.
    m = Manifest()
    m.record_processed(entry())                       # processed at rev1 (A)
    m.advance_last_seen("drive://abc", "rev2")        # metadata-only edit (B)
    assert m.classify_content("drive://abc", "md5:222", "rev3") == "replaced"  # (C)
    assert m.old_content_revision("drive://abc") == "rev1"  # sweep A, not B
    m.complete_replacement("drive://abc", "rev3")
    assert m.old_content_revision("drive://abc") == "rev3"


def test_forgotten_doc_never_reingests():
    m = Manifest()
    m.record_processed(entry())
    m.mark_forgotten("drive://abc")
    assert m.classify_content("drive://abc", "md5:111", "rev1") == "forgotten"
    assert m.entries() == []  # forgotten entries leave the doc-entity index


def test_sweep_filters_entities_window_and_project():
    m = Manifest()
    m.record_processed(entry("drive://a", document_event_date="2026-02-01"))
    m.record_processed(entry("drive://b", document_event_date="2026-04-01"))
    m.record_processed(entry("drive://c", document_event_date="2026-03-01",
                             entities=["someone_else"], topics=[]))
    m.record_processed(entry("drive://d", document_event_date="2026-03-15",
                             project="client-a"))
    hits = m.sweep(entities={"sarah_chen"}, date_from="2026-01-15",
                   date_to="2026-03-31", project="work")
    assert [e.source_doc_id for e in hits] == ["drive://a"]
    # topics participate in the index too
    hits = m.sweep(entities={"soc2"}, project="work")
    assert {e.source_doc_id for e in hits} == {"drive://a", "drive://b"}


def test_reconcile_forgotten_wins_and_unions_tombstones():
    # The repair merge must never let a `processed` copy override a `forgotten`
    # one (would resurrect erased content) and must union all content tombstones.
    a = Manifest()
    a.record_processed(entry("drive://d", state="processed"))
    a.tombstone_content("md5:h1")
    a.queue_manual_purge("_raw/snippets/x.txt")
    b = Manifest()
    b.mark_forgotten("drive://d")   # b forgot the doc a still has as processed
    b.tombstone_content("md5:h2")
    b.queue_manual_purge("_raw/snippets/y.txt")

    merged = Manifest.reconcile([a, b])
    assert merged.get("drive://d").state == "forgotten"   # forgotten wins
    assert merged.is_content_tombstoned("md5:h1")
    assert merged.is_content_tombstoned("md5:h2")          # tombstones unioned
    assert set(merged.pending_manual_purge()) == {
        "_raw/snippets/x.txt", "_raw/snippets/y.txt"}      # work queues unioned


def test_reconcile_order_independent_for_forgotten():
    # forgotten-wins regardless of which copy is listed first.
    a = Manifest()
    a.record_processed(entry("drive://d", state="processed"))
    b = Manifest()
    b.mark_forgotten("drive://d")
    assert Manifest.reconcile([a, b]).get("drive://d").state == "forgotten"
    assert Manifest.reconcile([b, a]).get("drive://d").state == "forgotten"


def test_ack_manual_purge_one_and_all():
    m = Manifest()
    m.queue_manual_purge("_raw/snippets/x.txt")
    m.queue_manual_purge("_raw/snippets/y.txt")
    m.ack_manual_purge("_raw/snippets/x.txt")
    assert m.pending_manual_purge() == ["_raw/snippets/y.txt"]
    m.ack_manual_purge(None)  # all
    assert m.pending_manual_purge() == []
