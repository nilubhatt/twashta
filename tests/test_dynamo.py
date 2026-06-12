"""Integration tests for the DynamoDB state layer against moto.

This module is where the audit found the risk had migrated: hand-written
TransactWriteItems with zero coverage. These exercise the real boto3 call
shapes (moto validates them) and the concurrency invariants — the pending
cursor, the sync lock lease, the provenance count invariant, fact supersede,
attention cursor preservation, and mirror export.
"""

from __future__ import annotations


import pytest

moto = pytest.importorskip("moto")
from moto import mock_aws  # noqa: E402

from twashta.dynamo import Dynamo, LOCK_LEASE_SECONDS  # noqa: E402


@pytest.fixture
def dynamo(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("DYNAMO_TABLE_PREFIX", "twtest")
    with mock_aws():
        d = Dynamo(region="us-east-1")
        created = d.ensure_tables()
        assert len(created) == 7  # all seven tables per the key design
        yield d


# ---- table bootstrap ----

def test_ensure_tables_is_idempotent(dynamo):
    again = dynamo.ensure_tables()
    assert again == []  # second call creates nothing


# ---- pending queue: the H1/H2 bugs ----

def test_pending_add_is_idempotent_renotification(dynamo):
    assert dynamo.pending_add("work", "drive://a", "2026-06-01T00:00:00Z") is True
    assert dynamo.pending_add("work", "drive://a", "2026-06-02T00:00:00Z") is False
    assert dynamo.pending_cursor("work")["pending_count"] == 1
    assert len(dynamo.pending_list("work")) == 1


def test_pending_consume_succeeds_and_does_not_orphan(dynamo):
    # The H1 regression: consume must not cancel on the count guard.
    dynamo.pending_add("work", "drive://a", "2026-06-01T00:00:00Z")
    assert dynamo.pending_consume("work", "drive://a") is True
    assert dynamo.pending_list("work") == []
    # double-consume (crash replay) is a clean no-op, not a drift
    assert dynamo.pending_consume("work", "drive://a") is False
    dynamo.pending_recompute_cursor("work")
    assert dynamo.pending_cursor("work")["pending_count"] == 0


def test_pending_recompute_fixes_oldest_after_consuming_oldest(dynamo):
    dynamo.pending_add("work", "drive://a", "2026-01-01T00:00:00Z")
    dynamo.pending_add("work", "drive://b", "2026-03-01T00:00:00Z")
    assert dynamo.pending_cursor("work")["oldest_detected"] == "2026-01-01T00:00:00Z"
    dynamo.pending_consume("work", "drive://a")  # consume the oldest
    cur = dynamo.pending_recompute_cursor("work")
    assert cur["oldest_detected"] == "2026-03-01T00:00:00Z"
    assert cur["pending_count"] == 1


def test_pending_recompute_skips_when_version_moved(dynamo, monkeypatch):
    # H2: a lock-free pending_add landing during recompute must not be clobbered.
    dynamo.pending_add("work", "drive://a", "2026-01-01T00:00:00Z")
    real_list = dynamo.pending_list

    def racing_list(project):
        items = real_list(project)
        # Simulate a concurrent feed add between the version read and the write.
        dynamo.pending_add("work", "drive://late", "2026-02-01T00:00:00Z")
        return items

    monkeypatch.setattr(dynamo, "pending_list", racing_list)
    dynamo.pending_recompute_cursor("work")
    # The racing add's increment survived — recompute did not clobber it to 1.
    assert dynamo.pending_cursor("work")["pending_count"] == 2


# ---- sync lock ----

def test_sync_lock_excludes_second_runner_then_releases(dynamo):
    assert dynamo.acquire_sync_lock("work", "runA") is True
    assert dynamo.acquire_sync_lock("work", "runB") is False
    assert dynamo.lock_holder("work")["lock_holder"] == "runA"
    dynamo.release_sync_lock("work", "runA")
    assert dynamo.acquire_sync_lock("work", "runB") is True


def test_expired_lease_lets_next_runner_proceed(dynamo):
    import time as _t
    dynamo.acquire_sync_lock("work", "crashed")
    # Force the lease into the past.
    dynamo.table("sync").update_item(
        Key={"pk": "work", "sk": "sync_lock"},
        UpdateExpression="SET lease_expires = :p",
        ExpressionAttributeValues={":p": int(_t.time()) - 1},
    )
    assert dynamo.lock_holder("work") is None  # expired
    assert dynamo.acquire_sync_lock("work", "next") is True


def test_lease_is_60s_per_spec():
    assert LOCK_LEASE_SECONDS == 60


# ---- provenance ledger count invariant ----

def test_provenance_link_remove_count_invariant(dynamo):
    dynamo.table("actions").put_item(Item={"pk": "work", "sk": "act#1", "sources_count": 0})
    assert dynamo.provenance_link("work", "act#1", "fv1", linked_at="t1") is True
    assert dynamo.provenance_link("work", "act#1", "fv1", linked_at="t1") is False  # retry no-op
    assert dynamo.provenance_link("work", "act#1", "fv2", linked_at="t2") is True
    count = int(dynamo.table("actions").get_item(
        Key={"pk": "work", "sk": "act#1"})["Item"]["sources_count"])
    assert count == 2
    dynamo.provenance_remove("work", "act#1", "fv1", removed_at="t3", reason="forgotten")
    count = int(dynamo.table("actions").get_item(
        Key={"pk": "work", "sk": "act#1"})["Item"]["sources_count"])
    assert count == 1


def test_provenance_refresh_same_ref_is_noop(dynamo):
    # M5: old_ref == new_ref must not strand the link as removed.
    dynamo.table("actions").put_item(Item={"pk": "work", "sk": "act#1", "sources_count": 0})
    dynamo.provenance_link("work", "act#1", "fv1", linked_at="t1")
    assert dynamo.provenance_refresh("work", "act#1", "fv1", "fv1", at="t2") is True
    src = dynamo.table("action-sources").get_item(
        Key={"pk": "work#act#1", "sk": "fv1"})["Item"]
    assert src["state"] == "linked"  # not stranded as removed


# ---- fact supersede pointer transaction ----

def test_fact_supersede_moves_pointer_atomically(dynamo):
    pk = Dynamo.fact_pk("work", "soc2")
    ptr = Dynamo.pointer_sk("review_freq", "all")
    dynamo.table("facts").put_item(Item={"pk": pk, "sk": "V#review_freq#all#v1",
                                         "state": "current", "value": "quarterly"})
    dynamo.table("facts").put_item(Item={"pk": pk, "sk": ptr,
                                         "current_version": "V#review_freq#all#v1"})
    dynamo.fact_put_version("work", "soc2", "V#review_freq#all#v2",
                            {"state": "held", "value": "monthly"})
    ok = dynamo.fact_supersede("work", "soc2", "review_freq", "all",
                               "V#review_freq#all#v1", "V#review_freq#all#v2",
                               valid_to="2026-06-01", denorm={"value": "monthly"})
    assert ok
    item = dynamo.table("facts").get_item(Key={"pk": pk, "sk": ptr})["Item"]
    assert item["current_version"] == "V#review_freq#all#v2"
    old = dynamo.table("facts").get_item(
        Key={"pk": pk, "sk": "V#review_freq#all#v1"})["Item"]
    assert old["state"] == "superseded"
    # A second supersede from the now-stale old version loses the race cleanly.
    assert dynamo.fact_supersede("work", "soc2", "review_freq", "all",
                                 "V#review_freq#all#v1", "V#review_freq#all#v2",
                                 valid_to="x", denorm={}) is False


# ---- replacement run records ----

def test_completed_replacement_run_gets_ttl_inflight_does_not(dynamo):
    dynamo.replacement_run_save("work", {"source_doc_id": "drive://d", "complete": False,
                                         "steps_done": ["stage"]})
    inflight = dynamo.table("sync").get_item(
        Key={"pk": "work", "sk": "replacement_run#drive://d"})["Item"]
    assert "expires_at_epoch" not in inflight  # must not expire mid-cascade
    dynamo.replacement_run_save("work", {"source_doc_id": "drive://d", "complete": True,
                                         "steps_done": ["stage", "chunk_rewrite"]})
    done = dynamo.table("sync").get_item(
        Key={"pk": "work", "sk": "replacement_run#drive://d"})["Item"]
    assert int(done["expires_at_epoch"]) > 0  # transient resume-token, TTL'd


# ---- forget run records ----

def test_completed_forget_run_gets_ttl_inflight_does_not(dynamo):
    dynamo.forget_run_save("work", {"source_doc_id": "kb://_raw/snippets/x.txt",
                                    "complete": False, "steps_done": ["facts:na:no_store"]})
    inflight = dynamo.forget_run_load("work", "kb://_raw/snippets/x.txt")
    assert "expires_at_epoch" not in inflight  # must not expire mid-cascade
    dynamo.forget_run_save("work", {"source_doc_id": "kb://_raw/snippets/x.txt",
                                    "complete": True, "steps_done": ["chunk_delete"]})
    done = dynamo.forget_run_load("work", "kb://_raw/snippets/x.txt")
    assert int(done["expires_at_epoch"]) > 0  # transient resume-token, TTL'd


def test_forget_serializes_with_sync_under_one_lock(dynamo):
    # The P0 fix: forget is a manifest writer, so it must take the SAME global
    # sync lock as `kb sync`. A held lock makes the forget path raise _LockBusy
    # (the CLI maps that to exit 3) instead of racing the manifest lock-free.
    from twashta.cli import _LockBusy, _sync_lock
    dynamo.acquire_sync_lock("work", "a_running_sync")
    with pytest.raises(_LockBusy):
        with _sync_lock("work", no_lock=False):
            pass  # never entered — acquire fails because sync holds the lock


def test_sync_lock_lease_deadline_trips_abort_on_suspend(dynamo, monkeypatch):
    # The whole-process-suspend case the heartbeat-failure flag alone misses: if
    # the process freezes past the lease, the heartbeat thread froze too (no
    # failure recorded), but on resume the wall clock is past the local lease
    # deadline — abort_check() must trip on THAT, not just the flag.
    import twashta.cli as climod
    from twashta.ingest import SyncLockLost

    class _Clock:
        t = 1000.0

        def time(self):
            return self.t

    clock = _Clock()
    monkeypatch.setattr(climod, "time", clock)  # rebind cli's `time` only

    with climod._sync_lock("work", no_lock=False) as lk:
        lk.abort_check()           # fresh lease (deadline = 1000 + 60)
        clock.t += 61              # process suspended past the 60s lease
        with pytest.raises(SyncLockLost):
            lk.abort_check()


def test_forget_cleans_pending_row_via_dynamo(dynamo):
    from twashta.forget import run_forget
    from twashta.events import ListSink
    from twashta.kbstore import LocalKBStore
    from twashta.manifest import Manifest
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        store = LocalKBStore(tmp)
        doc_id = "kb://_raw/snippets/abc.txt"
        store.write_text("_raw/snippets/abc.txt", "secret")
        dynamo.pending_add("work", doc_id, "2026-06-01T00:00:00Z")
        assert dynamo.pending_cursor("work")["pending_count"] == 1

        run_forget(source_doc_id=doc_id, project="work", manifest=Manifest(),
                   store=store, events=ListSink(), dynamo=dynamo)

        assert dynamo.pending_list("work") == []
        assert dynamo.pending_cursor("work")["pending_count"] == 0


def test_capture_rollback_recomputes_cursor(dynamo):
    # Finding-1: a compare-after-write rollback consumes the pending row, but
    # pending_consume only DECREMENTS the count — without a recompute the
    # oldest_detected stays pointing at the now-gone row. Capture must recompute.
    import hashlib
    import tempfile

    from twashta.feed import capture_snippet
    from twashta.ingest import save_manifest
    from twashta.kbstore import LocalKBStore
    from twashta.manifest import Manifest

    with tempfile.TemporaryDirectory() as tmp:
        store = LocalKBStore(tmp)
        text = "forgotten content"
        h = hashlib.sha256(text.encode()).hexdigest()
        # Store manifest already tombstones the content (a forget ran) — so the
        # capture writes (stale in-memory manifest), then rolls back on re-check.
        sm = Manifest()
        sm.tombstone_content(h)
        save_manifest(store, sm)

        result = capture_snippet(text=text, project="work", store=store,
                                 manifest=Manifest(), dynamo=dynamo)

        assert result.status == "tombstoned"
        cur = dynamo.pending_cursor("work")
        assert cur["pending_count"] == 0
        assert not cur["oldest_detected"]  # recomputed away, not left stale


# ---- attention cursor ----

def test_mark_viewed_preserves_last_brief_at(dynamo):
    assert dynamo.attention_mark_viewed("work", "brief", "ts1", 0, brief_at="b1") is True
    # A later view without brief_at must NOT erase last_brief_at.
    assert dynamo.attention_mark_viewed("work", "brief", "ts2", 1) is True
    cur = dynamo.attention_cursor("work", "brief")
    assert cur["last_seen_event_ts"] == "ts2"
    assert cur["last_brief_at"] == "b1"  # preserved
    # Stale version is rejected (reads never advance the cursor by accident).
    assert dynamo.attention_mark_viewed("work", "brief", "ts3", 0) is False


# ---- mirror export ----

def test_export_mirrors_skips_empty_tables(dynamo):
    from twashta.kbstore import LocalKBStore
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        store = LocalKBStore(tmp)
        # one event exists, actions/conflicts empty
        dynamo.table("events").put_item(Item={
            "pk": "work#doc", "sk": "evt#DOC_INGESTED#drive://a#r1",
            "event_type": "DOC_INGESTED", "detail": "{}",
            "ts": "2026-06-01T00:00:00Z",
            "gsi_time_pk": "work", "gsi_time_sk": "2026-06-01T00:00:00Z"})
        dynamo.export_mirrors(store, "work")
        assert store.read_text("_manifest/knowledge_events.jsonl") is not None
        assert store.read_text("_manifest/pending_actions.json") is None  # empty → not written
