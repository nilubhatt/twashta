"""Event emission — the append-only audit trail.

Every pipeline mutation answers "why does the system know this?" through
events. Sinks are injected so pure-local runs and tests don't need AWS;
the DynamoDB sink writes to twashta-events (pure append-only — mutable
state lives in its own tables, never here).
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, field
from typing import Any, Protocol

from ulid import ULID

# The taxonomy from docs/design.md §10 — emit nothing outside it.
EVENT_TYPES = {
    "DOC_INGESTED", "SUMMARY_ADDED", "ENTITY_CREATED", "ENTITY_RECOMPILED",
    "FACT_ADDED", "FACT_HELD", "FACT_UPDATED", "FACT_DISCARDED", "FACT_SPLIT",
    "FACT_SUPERSEDED", "FACT_NEEDS_REVIEW", "CONFLICT_RESOLVED",
    "ACTION_MATERIALIZED", "ACTION_SOURCE_LINKED", "ACTION_SOURCE_REFRESHED",
    "ACTION_SOURCE_REMOVED", "ACTION_MARKED_SENT", "SYNC_DETECTED",
    "SOURCE_REPLACED", "DOC_FORGOTTEN", "REVIEW_EXPIRED", "SIGNAL_REOPENED",
    "VOCAB_MERGED",
}


@dataclass(frozen=True)
class Event:
    event_type: str
    project: str
    entity: str  # wiki entity slug, or "action#<id>", or "doc"
    detail: dict[str, Any] = field(default_factory=dict)
    ts: str = ""
    event_id: str = ""
    # Set for pipeline events that must NOT duplicate on crash-retry
    # (DOC_INGESTED, SOURCE_REPLACED) — a deterministic key, e.g.
    # "DOC_INGESTED#<source_doc_id>#<revision>". Empty for genuinely-new
    # ordering events, which keep ULID ids (design §10 sanctions that:
    # retries there create genuinely new items).
    idempotency_key: str = ""

    def __post_init__(self) -> None:
        if self.event_type not in EVENT_TYPES:
            raise ValueError(f"unknown event type {self.event_type!r}")
        if not self.ts:
            object.__setattr__(
                self, "ts",
                dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            )
        if not self.event_id:
            object.__setattr__(self, "event_id", str(ULID()))


class EventSink(Protocol):
    def emit(self, event: Event) -> None: ...


class ListSink:
    """In-memory sink for tests and dry runs — models the real dedup: an event
    with an idempotency_key already seen is dropped, exactly as the Dynamo sink
    no-ops on the conditional put."""

    def __init__(self) -> None:
        self.events: list[Event] = []
        self._keys: set[str] = set()

    def emit(self, event: Event) -> None:
        if event.idempotency_key:
            if event.idempotency_key in self._keys:
                return
            self._keys.add(event.idempotency_key)
        self.events.append(event)


class NullSink:
    def emit(self, event: Event) -> None:
        pass


class DynamoEventSink:
    def __init__(self, dynamo) -> None:
        from botocore.exceptions import ClientError
        self._table = dynamo.table("events")
        self._ClientError = ClientError

    def emit(self, event: Event) -> None:
        # Idempotent pipeline events key the SK on their deterministic id and
        # conditional-put, so a crash-retry no-ops. Ordering events key on
        # ts#ULID and write unconditionally (genuinely-new each time).
        if event.idempotency_key:
            sk = f"evt#{event.idempotency_key}"
            cond = "attribute_not_exists(sk)"
        else:
            sk = f"{event.ts}#{event.event_id}"
            cond = None
        item = {
            "pk": f"{event.project}#{event.entity}",
            "sk": sk,
            "event_type": event.event_type,
            "detail": json.dumps(event.detail, sort_keys=True),
            "ts": event.ts,
            # GSI-time: "what changed in the last N days" across all entities.
            "gsi_time_pk": event.project,
            "gsi_time_sk": event.ts,
        }
        try:
            if cond:
                self._table.put_item(Item=item, ConditionExpression=cond)
            else:
                self._table.put_item(Item=item)
        except self._ClientError as e:
            if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise  # duplicate idempotent event — no-op
