"""Event idempotency + ReplacementRun round-trip (audit H3, external Medium)."""

from twashta.events import Event, ListSink
from twashta.replacement import ReplacementRun


def test_idempotent_event_dedups_on_key():
    sink = ListSink()
    e1 = Event("DOC_INGESTED", "work", "doc",
               idempotency_key="DOC_INGESTED#drive://a#r1", detail={"n": 1})
    e2 = Event("DOC_INGESTED", "work", "doc",
               idempotency_key="DOC_INGESTED#drive://a#r1", detail={"n": 2})
    sink.emit(e1)
    sink.emit(e2)  # crash-retry of the same doc/revision
    assert len(sink.events) == 1  # deduped


def test_new_revision_is_a_new_event():
    sink = ListSink()
    sink.emit(Event("DOC_INGESTED", "work", "doc",
                    idempotency_key="DOC_INGESTED#drive://a#r1"))
    sink.emit(Event("DOC_INGESTED", "work", "doc",
                    idempotency_key="DOC_INGESTED#drive://a#r2"))
    assert len(sink.events) == 2


def test_ordering_events_without_key_are_not_deduped():
    sink = ListSink()
    sink.emit(Event("FACT_ADDED", "work", "soc2"))
    sink.emit(Event("FACT_ADDED", "work", "soc2"))
    assert len(sink.events) == 2  # ULID-id'd, genuinely new each time


def test_replacement_run_roundtrip_preserves_steps_done():
    run = ReplacementRun(
        source_doc_id="drive://d1", old_revision="revA", new_revision="revB",
        steps_done=["stage", "pointer_safe_swap:na:no_store", "chunk_rewrite"],
        complete=True,
    )
    restored = ReplacementRun.from_item(run.to_item())
    assert restored == run
    assert restored.steps_done == run.steps_done  # the list survives the round-trip
    # A populated run reconstructed from a dict (as DynamoDB returns) keeps complete.
    assert restored.complete is True


def test_from_item_handles_none_and_extra_keys():
    assert ReplacementRun.from_item(None) is None
    # DynamoDB items may carry extra attributes; from_item ignores them safely.
    item = ReplacementRun(source_doc_id="d", old_revision="a",
                          new_revision="b").to_item()
    item["pk"] = "work"
    item["sk"] = "replacement_run#d"
    restored = ReplacementRun.from_item(item)
    assert restored.source_doc_id == "d"
