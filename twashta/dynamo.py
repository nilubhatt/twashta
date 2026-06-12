"""DynamoDB state — table bootstrap and the row-1 primitives.

Seven tables per the key design (docs/design.md §10). All writes here are
conditional: retries no-op instead of double-writing, and racing writers fail
cleanly. Drive holds knowledge artifacts; DynamoDB holds operational state.
"""

from __future__ import annotations

import os
import socket
import time
from dataclasses import dataclass
from typing import Any

from typing import Callable

import boto3
from botocore.exceptions import ClientError

# 60s per design §16 — a crashed runner's lock must not block the next sync
# for longer than the contract. The lock-holder heartbeats this every ~30s
# while a long sync runs (see Dynamo.heartbeat_sync_lock + cmd_ingest).
LOCK_LEASE_SECONDS = 60
PENDING_TTL_NONE = None  # pending rows carry no TTL — they exist until consumed


def _prefix() -> str:
    # twashta-{env} (dev/staging/prod), or an explicit DYNAMO_TABLE_PREFIX
    # override (tests, throwaway stacks). See environ.dynamo_prefix.
    from .environ import dynamo_prefix
    return dynamo_prefix()


@dataclass(frozen=True)
class TableSpec:
    name: str
    pk: str
    sk: str
    gsis: tuple[dict[str, Any], ...] = ()
    ttl_attribute: str | None = None


def table_specs(prefix: str | None = None) -> list[TableSpec]:
    # Shared by the runtime (ensure_tables) AND the CDK stack (infra/), so the
    # table/GSI/TTL definitions cannot drift between code and infrastructure.
    p = prefix or _prefix()
    return [
        TableSpec(f"{p}-facts", "pk", "sk", gsis=(
            {"name": "gsi-source", "pk": "gsi_source_pk", "sk": "gsi_source_sk"},
            {"name": "gsi-review", "pk": "gsi_review_pk", "sk": "gsi_review_sk"},
        )),
        TableSpec(f"{p}-actions", "pk", "sk", gsis=(
            {"name": "gsi-due", "pk": "due_pk", "sk": "due_sort"},
        )),
        TableSpec(f"{p}-action-sources", "pk", "sk", gsis=(
            {"name": "gsi-project", "pk": "gsi_project_pk", "sk": "gsi_project_sk"},
        )),
        TableSpec(f"{p}-conflicts", "pk", "sk", gsis=(
            {"name": "gsi-status", "pk": "gsi_status_pk", "sk": "gsi_status_sk"},
        )),
        TableSpec(f"{p}-events", "pk", "sk", gsis=(
            {"name": "gsi-time", "pk": "gsi_time_pk", "sk": "gsi_time_sk"},
            {"name": "gsi-conflict", "pk": "gsi_conflict_pk", "sk": "gsi_conflict_sk"},
        )),
        # TTL only on -sync: stamped exclusively on lifecycle exit (signals)
        # and completed run records — never on active rows.
        TableSpec(f"{p}-sync", "pk", "sk", ttl_attribute="expires_at_epoch"),
        TableSpec(f"{p}-attention", "pk", "sk", ttl_attribute="expires_at_epoch"),
    ]


class Dynamo:
    def __init__(self, region: str | None = None):
        region = region or os.environ.get("AWS_REGION", "us-east-1")
        self._ddb = boto3.resource("dynamodb", region_name=region)
        # control-plane ops (create_table, list_tables, TTL) are fine on either
        # client; `self.table()` (resource) auto-marshals Python values.
        self._client = self._ddb.meta.client
        # A TRUE low-level client for transact_write_items / any call where we
        # pass wire-format type descriptors ourselves. The resource's
        # meta.client marshals its inputs, which would DOUBLE-serialize our
        # already-wire-format keys (`{"S": x}` → `{"M": {"S": {"S": x}}}`) —
        # broken on real DynamoDB, not just moto.
        self._ll = boto3.client("dynamodb", region_name=region)

    def table(self, short_name: str):
        return self._ddb.Table(f"{_prefix()}-{short_name}")

    # ---- bootstrap ----
    def ensure_tables(self) -> list[str]:
        """Create any missing tables (on-demand billing, GSIs, TTL). Idempotent."""
        existing = set()
        paginator = self._client.get_paginator("list_tables")
        for page in paginator.paginate():
            existing.update(page["TableNames"])

        created = []
        for spec in table_specs():
            if spec.name in existing:
                continue
            attrs = {spec.pk: "S", spec.sk: "S"}
            gsi_defs = []
            for g in spec.gsis:
                attrs[g["pk"]] = "S"
                attrs[g["sk"]] = "S"
                gsi_defs.append({
                    "IndexName": g["name"],
                    "KeySchema": [
                        {"AttributeName": g["pk"], "KeyType": "HASH"},
                        {"AttributeName": g["sk"], "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                })
            kwargs: dict[str, Any] = {
                "TableName": spec.name,
                "BillingMode": "PAY_PER_REQUEST",
                "KeySchema": [
                    {"AttributeName": spec.pk, "KeyType": "HASH"},
                    {"AttributeName": spec.sk, "KeyType": "RANGE"},
                ],
                "AttributeDefinitions": [
                    {"AttributeName": name, "AttributeType": typ}
                    for name, typ in attrs.items()
                ],
            }
            if gsi_defs:
                kwargs["GlobalSecondaryIndexes"] = gsi_defs
            self._client.create_table(**kwargs)
            created.append(spec.name)

        for spec in table_specs():
            if spec.name in created:
                self._client.get_waiter("table_exists").wait(TableName=spec.name)
            if spec.ttl_attribute:
                try:
                    self._client.update_time_to_live(
                        TableName=spec.name,
                        TimeToLiveSpecification={
                            "Enabled": True, "AttributeName": spec.ttl_attribute
                        },
                    )
                except ClientError as e:
                    if e.response["Error"]["Code"] != "ValidationException":
                        raise  # already enabled raises ValidationException — fine
        return created

    # ---- global sync lock (twashta-sync, item_type=sync_lock) ----
    def acquire_sync_lock(self, project: str, run_id: str) -> bool:
        now = int(time.time())
        try:
            self.table("sync").put_item(
                Item={
                    "pk": project,
                    "sk": "sync_lock",
                    "lock_holder": run_id,
                    "host": socket.gethostname(),
                    "lease_expires": now + LOCK_LEASE_SECONDS,
                },
                ConditionExpression=(
                    "attribute_not_exists(pk) OR lease_expires < :now OR lock_holder = :me"
                ),
                ExpressionAttributeValues={":now": now, ":me": run_id},
            )
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def heartbeat_sync_lock(self, project: str, run_id: str) -> None:
        self.table("sync").update_item(
            Key={"pk": project, "sk": "sync_lock"},
            UpdateExpression="SET lease_expires = :exp",
            ConditionExpression="lock_holder = :me",
            ExpressionAttributeValues={
                ":exp": int(time.time()) + LOCK_LEASE_SECONDS, ":me": run_id
            },
        )

    def release_sync_lock(self, project: str, run_id: str) -> None:
        try:
            self.table("sync").delete_item(
                Key={"pk": project, "sk": "sync_lock"},
                ConditionExpression="lock_holder = :me",
                ExpressionAttributeValues={":me": run_id},
            )
        except ClientError as e:
            if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise  # someone else's lock now — not ours to delete

    def lock_holder(self, project: str) -> dict[str, Any] | None:
        item = self.table("sync").get_item(Key={"pk": project, "sk": "sync_lock"}).get("Item")
        if item and int(item.get("lease_expires", 0)) >= int(time.time()):
            return item
        return None

    # ---- pending files (one row per DOC + summary cursor) ----
    # The SK is pending#<source_doc_id> — deterministic by doc identity, so a
    # later re-notification of the same file is a true conditional no-op. A
    # detected_at-prefixed key would mint a new row per notification.

    def _pending_sk(self, source_doc_id: str) -> str:
        return f"pending#{source_doc_id}"

    def _sync_table_name(self) -> str:
        return f"{_prefix()}-sync"

    def pending_add(self, project: str, source_doc_id: str, detected_at: str) -> bool:
        """One TransactWriteItems: row put + cursor bump succeed or fail
        together — a crash between them cannot leave rows and cursor disagreeing.
        Returns True when the row is new."""
        try:
            self._ll.transact_write_items(TransactItems=[
                {
                    "Put": {
                        "TableName": self._sync_table_name(),
                        "Item": {
                            "pk": {"S": project},
                            "sk": {"S": self._pending_sk(source_doc_id)},
                            "source_doc_id": {"S": source_doc_id},
                            "detected_at": {"S": detected_at},
                        },
                        "ConditionExpression": "attribute_not_exists(pk)",
                    }
                },
                {
                    "Update": {
                        "TableName": self._sync_table_name(),
                        "Key": {"pk": {"S": project}, "sk": {"S": "pending_cursor"}},
                        "UpdateExpression": (
                            "ADD pending_count :one, cursor_version :one "
                            "SET oldest_detected = if_not_exists(oldest_detected, :ts)"
                        ),
                        "ExpressionAttributeValues": {
                            ":one": {"N": "1"}, ":ts": {"S": detected_at},
                        },
                    }
                },
            ])
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "TransactionCanceledException":
                return False  # row already exists — re-notification no-op
            raise

    def pending_list(self, project: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "pk = :p AND begins_with(sk, :pre)",
            "ExpressionAttributeValues": {":p": project, ":pre": "pending#"},
        }
        while True:  # page until exhausted — a backlog must not silently truncate
            resp = self.table("sync").query(**kwargs)
            items.extend(resp.get("Items", []))
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        items.sort(key=lambda i: i.get("detected_at", ""))  # oldest first
        return items

    def pending_consume(self, project: str, source_doc_id: str) -> bool:
        """One TransactWriteItems: conditional delete + cursor decrement
        together — a double-consume (crash replay) cancels the whole
        transaction and cannot drift the cursor."""
        try:
            self._ll.transact_write_items(TransactItems=[
                {
                    "Delete": {
                        "TableName": self._sync_table_name(),
                        "Key": {
                            "pk": {"S": project},
                            "sk": {"S": self._pending_sk(source_doc_id)},
                        },
                        "ConditionExpression": "attribute_exists(pk)",
                    }
                },
                {
                    "Update": {
                        "TableName": self._sync_table_name(),
                        "Key": {"pk": {"S": project}, "sk": {"S": "pending_cursor"}},
                        # No `> :zero` guard: the Delete's attribute_exists
                        # already guarantees exactly one decrement per consume
                        # (a double-consume cancels on the Delete). The guard
                        # was a cancel hazard — it failed when a recompute had
                        # legitimately set the count to 0, orphaning the row.
                        "UpdateExpression": "ADD pending_count :neg, cursor_version :one",
                        "ExpressionAttributeValues": {
                            ":neg": {"N": "-1"}, ":one": {"N": "1"},
                        },
                    }
                },
            ])
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "TransactionCanceledException":
                return False
            raise

    def pending_recompute_cursor(self, project: str) -> dict[str, Any]:
        """Reconcile the cursor cache from actual rows — fixes oldest_detected
        after the oldest row is consumed. Guarded by cursor_version so it can
        NEVER clobber a lock-free pending_add (kb feed / kb fathom) that landed
        during the read: if the version moved, a concurrent writer owns the
        cursor and the next sync reconciles. Run under the sync lock."""
        seen_version = int(self.pending_cursor(project).get("cursor_version", 0))
        items = self.pending_list(project)
        cursor = {
            "pending_count": len(items),
            "oldest_detected": items[0]["detected_at"] if items else "",
        }
        try:
            self.table("sync").update_item(
                Key={"pk": project, "sk": "pending_cursor"},
                UpdateExpression=(
                    "SET pending_count = :c, oldest_detected = :o "
                    "ADD cursor_version :one"
                ),
                ConditionExpression=(
                    "attribute_not_exists(cursor_version) OR cursor_version = :v"
                ),
                ExpressionAttributeValues={
                    ":c": cursor["pending_count"], ":o": cursor["oldest_detected"],
                    ":one": 1, ":v": seen_version,
                },
            )
        except ClientError as e:
            if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise  # a concurrent add won the race — next sync reconciles
        return cursor

    def pending_cursor(self, project: str) -> dict[str, Any]:
        item = self.table("sync").get_item(
            Key={"pk": project, "sk": "pending_cursor"}
        ).get("Item") or {}
        return {
            "pending_count": int(item.get("pending_count", 0)),
            "oldest_detected": item.get("oldest_detected", ""),
            "cursor_version": int(item.get("cursor_version", 0)),
        }

    # ---- replacement run records (parent run for the cascade) ----
    # A completed replacement run is a transient resume-token, not permanent
    # audit (the durable record is the SOURCE_REPLACED event). TTL it so these
    # don't accumulate forever in -sync; an in-flight run carries no TTL so it
    # can't expire mid-cascade.
    COMPLETED_RUN_TTL_DAYS = 7

    def replacement_run_save(self, project: str, run: dict[str, Any]) -> None:
        item = {
            "pk": project,
            "sk": f"replacement_run#{run['source_doc_id']}",
            **run,
        }
        if run.get("complete"):
            item["expires_at_epoch"] = int(time.time()) + self.COMPLETED_RUN_TTL_DAYS * 86400
        self.table("sync").put_item(Item=item)

    def replacement_run_load(self, project: str, source_doc_id: str) -> dict[str, Any] | None:
        return self.table("sync").get_item(
            Key={"pk": project, "sk": f"replacement_run#{source_doc_id}"}
        ).get("Item")

    def forget_run_save(self, project: str, run: dict[str, Any]) -> None:
        item = {
            "pk": project,
            "sk": f"forget_run#{run['source_doc_id']}",
            **run,
        }
        if run.get("complete"):
            item["expires_at_epoch"] = int(time.time()) + self.COMPLETED_RUN_TTL_DAYS * 86400
        self.table("sync").put_item(Item=item)

    def forget_run_load(self, project: str, source_doc_id: str) -> dict[str, Any] | None:
        return self.table("sync").get_item(
            Key={"pk": project, "sk": f"forget_run#{source_doc_id}"}
        ).get("Item")

    # ---- fact lifecycle transactions (twashta-facts: V# versions + CURRENT# pointers) ----
    # Uniqueness is enforced by the table's primary key — exactly one pointer
    # per property#scope — and every transition conditions on the pointer's
    # current_version, so racing writers fail cleanly and retry.

    def _facts_name(self) -> str:
        return f"{_prefix()}-facts"

    @staticmethod
    def fact_pk(project: str, entity: str) -> str:
        return f"{project}#{entity}"

    @staticmethod
    def pointer_sk(prop: str, scope: str) -> str:
        return f"CURRENT#{prop}#{scope}"

    def fact_put_version(self, project: str, entity: str, version_sk: str,
                         attrs: dict[str, Any]) -> bool:
        """Conditional put of a V# version item; deterministic version keys
        make retries no-op. Returns False when the key already exists (the
        caller compares stored value/status for re-extraction divergence)."""
        item = {"pk": self.fact_pk(project, entity), "sk": version_sk, **attrs}
        try:
            self.table("facts").put_item(
                Item=item, ConditionExpression="attribute_not_exists(pk)",
            )
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def fact_get(self, project: str, entity: str, sk: str) -> dict[str, Any] | None:
        return self.table("facts").get_item(
            Key={"pk": self.fact_pk(project, entity), "sk": sk}
        ).get("Item")

    def fact_supersede(self, project: str, entity: str, prop: str, scope: str,
                       old_version_sk: str, new_version_sk: str,
                       *, valid_to: str, denorm: dict[str, Any]) -> bool:
        """One transaction: old version closed, new version current, pointer
        moved iff it still points at old. Returns False on a lost race."""
        pk = {"S": self.fact_pk(project, entity)}
        try:
            self._ll.transact_write_items(TransactItems=[
                {"Update": {
                    "TableName": self._facts_name(),
                    "Key": {"pk": pk, "sk": {"S": old_version_sk}},
                    "UpdateExpression": "SET #st = :sup, valid_to = :vt",
                    "ExpressionAttributeNames": {"#st": "state"},
                    "ExpressionAttributeValues": {
                        ":sup": {"S": "superseded"}, ":vt": {"S": valid_to}},
                }},
                {"Update": {
                    "TableName": self._facts_name(),
                    "Key": {"pk": pk, "sk": {"S": new_version_sk}},
                    "UpdateExpression": "SET #st = :cur, supersedes = :old",
                    "ExpressionAttributeNames": {"#st": "state"},
                    "ExpressionAttributeValues": {
                        ":cur": {"S": "current"}, ":old": {"S": old_version_sk}},
                }},
                {"Update": {
                    "TableName": self._facts_name(),
                    "Key": {"pk": pk, "sk": {"S": self.pointer_sk(prop, scope)}},
                    "UpdateExpression": (
                        "SET current_version = :new, pointer_state = :live, "
                        "denorm = :dn"
                    ),
                    "ConditionExpression": "current_version = :old",
                    "ExpressionAttributeValues": {
                        ":new": {"S": new_version_sk}, ":old": {"S": old_version_sk},
                        ":live": {"S": "live"},
                        ":dn": {"S": __import__("json").dumps(denorm, sort_keys=True)},
                    },
                }},
            ])
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "TransactionCanceledException":
                return False
            raise

    def fact_promote(self, project: str, entity: str, prop: str, scope: str,
                     version_sk: str, *, denorm: dict[str, Any],
                     expected_current: str | None = None) -> bool:
        """needs_review/held → current. Pointer created if absent, or moved
        iff it matches expected_current. Returns False on a lost race."""
        pk = {"S": self.fact_pk(project, entity)}
        if expected_current is None:
            cond = "attribute_not_exists(pk) OR pointer_state = :vac"
            values = {":vac": {"S": "vacated"}}
        else:
            cond = "current_version = :exp"
            values = {":exp": {"S": expected_current}}
        try:
            self._ll.transact_write_items(TransactItems=[
                {"Update": {
                    "TableName": self._facts_name(),
                    "Key": {"pk": pk, "sk": {"S": version_sk}},
                    "UpdateExpression": "SET #st = :cur REMOVE gsi_review_pk, gsi_review_sk",
                    "ExpressionAttributeNames": {"#st": "state"},
                    "ExpressionAttributeValues": {":cur": {"S": "current"}},
                }},
                {"Update": {
                    "TableName": self._facts_name(),
                    "Key": {"pk": pk, "sk": {"S": self.pointer_sk(prop, scope)}},
                    "UpdateExpression": (
                        "SET current_version = :v, pointer_state = :live, denorm = :dn"
                    ),
                    "ConditionExpression": cond,
                    "ExpressionAttributeValues": {
                        ":v": {"S": version_sk}, ":live": {"S": "live"},
                        ":dn": {"S": __import__("json").dumps(denorm, sort_keys=True)},
                        **values,
                    },
                }},
            ])
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "TransactionCanceledException":
                return False
            raise

    def fact_revert(self, project: str, entity: str, prop: str, scope: str,
                    from_version_sk: str, to_version_sk: str,
                    *, denorm: dict[str, Any]) -> bool:
        """Mirror of supersede — moves the pointer back along the chain."""
        return self.fact_supersede(
            project, entity, prop, scope,
            old_version_sk=from_version_sk, new_version_sk=to_version_sk,
            valid_to="", denorm=denorm,
        )

    # ---- action-source provenance ledger (twashta-action-sources) ----

    def _action_sources_name(self) -> str:
        return f"{_prefix()}-action-sources"

    def _actions_name(self) -> str:
        return f"{_prefix()}-actions"

    def provenance_link(self, project: str, action_id: str, source_ref: str,
                        *, linked_at: str) -> bool:
        """Link iff absent + sources_count +1, one transaction. Retries no-op."""
        try:
            self._ll.transact_write_items(TransactItems=[
                {"Put": {
                    "TableName": self._action_sources_name(),
                    "Item": {
                        "pk": {"S": f"{project}#{action_id}"},
                        "sk": {"S": source_ref},
                        "state": {"S": "linked"},
                        "linked_at": {"S": linked_at},
                        "gsi_project_pk": {"S": project},
                        "gsi_project_sk": {"S": f"{action_id}#{source_ref}"},
                    },
                    "ConditionExpression": "attribute_not_exists(pk)",
                }},
                {"Update": {
                    "TableName": self._actions_name(),
                    "Key": {"pk": {"S": project}, "sk": {"S": action_id}},
                    "UpdateExpression": "ADD sources_count :one",
                    "ExpressionAttributeValues": {":one": {"N": "1"}},
                }},
            ])
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "TransactionCanceledException":
                return False
            raise

    def provenance_remove(self, project: str, action_id: str, source_ref: str,
                          *, removed_at: str, reason: str) -> bool:
        """Remove iff linked + sources_count −1, one transaction."""
        try:
            self._ll.transact_write_items(TransactItems=[
                {"Update": {
                    "TableName": self._action_sources_name(),
                    "Key": {"pk": {"S": f"{project}#{action_id}"},
                            "sk": {"S": source_ref}},
                    "UpdateExpression": (
                        "SET #st = :rm, removed_at = :ra, removal_reason = :rr"
                    ),
                    "ConditionExpression": "#st = :linked",
                    "ExpressionAttributeNames": {"#st": "state"},
                    "ExpressionAttributeValues": {
                        ":rm": {"S": "removed"}, ":linked": {"S": "linked"},
                        ":ra": {"S": removed_at}, ":rr": {"S": reason},
                    },
                }},
                {"Update": {
                    "TableName": self._actions_name(),
                    "Key": {"pk": {"S": project}, "sk": {"S": action_id}},
                    "UpdateExpression": "ADD sources_count :neg",
                    "ConditionExpression": "sources_count > :zero",
                    "ExpressionAttributeValues": {
                        ":neg": {"N": "-1"}, ":zero": {"N": "0"}},
                }},
            ])
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "TransactionCanceledException":
                return False
            raise

    def provenance_refresh(self, project: str, action_id: str,
                           old_ref: str, new_ref: str, *, at: str) -> bool:
        """Revision refresh = REMOVE old + LINK new, count net-unchanged,
        one transaction (keys are immutable — never an in-place change)."""
        if old_ref == new_ref:
            # Same ref — nothing to refresh. Without this guard the REMOVE
            # would mark it removed and the LINK's attribute_not_exists would
            # fail, leaving the source removed with the count over-stated.
            return True
        try:
            self._ll.transact_write_items(TransactItems=[
                {"Update": {
                    "TableName": self._action_sources_name(),
                    "Key": {"pk": {"S": f"{project}#{action_id}"}, "sk": {"S": old_ref}},
                    "UpdateExpression": (
                        "SET #st = :rm, removed_at = :at, removal_reason = :rr"
                    ),
                    "ConditionExpression": "#st = :linked",
                    "ExpressionAttributeNames": {"#st": "state"},
                    "ExpressionAttributeValues": {
                        ":rm": {"S": "removed"}, ":linked": {"S": "linked"},
                        ":at": {"S": at}, ":rr": {"S": "revision_replaced"},
                    },
                }},
                {"Put": {
                    "TableName": self._action_sources_name(),
                    "Item": {
                        "pk": {"S": f"{project}#{action_id}"},
                        "sk": {"S": new_ref},
                        "state": {"S": "linked"},
                        "linked_at": {"S": at},
                        "gsi_project_pk": {"S": project},
                        "gsi_project_sk": {"S": f"{action_id}#{new_ref}"},
                    },
                    "ConditionExpression": "attribute_not_exists(pk)",
                }},
            ])
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "TransactionCanceledException":
                return False
            raise

    # ---- attention (read/ack state — reads never advance it) ----

    def attention_cursor(self, project: str, surface: str) -> dict[str, Any]:
        item = self.table("attention").get_item(
            Key={"pk": f"{project}#{surface}", "sk": "cursor"}
        ).get("Item") or {}
        return {
            "last_seen_event_ts": item.get("last_seen_event_ts", ""),
            "last_brief_at": item.get("last_brief_at", ""),
            "version": int(item.get("version", 0)),
        }

    def attention_mark_viewed(self, project: str, surface: str,
                              seen_ts: str, expected_version: int,
                              *, brief_at: str | None = None) -> bool:
        """Commit the cursor — only ever called post-render with a view token's
        expected version; a fetched-but-never-displayed brief is NOT seen.
        Uses update_item (not put_item) so sibling cursor attributes — e.g.
        last_brief_at — are preserved, not clobbered, on each commit."""
        expr = "SET last_seen_event_ts = :ts ADD version :one"
        values: dict[str, Any] = {":ts": seen_ts, ":one": 1, ":exp": expected_version}
        if brief_at is not None:
            expr = "SET last_seen_event_ts = :ts, last_brief_at = :ba ADD version :one"
            values[":ba"] = brief_at
        try:
            self.table("attention").update_item(
                Key={"pk": f"{project}#{surface}", "sk": "cursor"},
                UpdateExpression=expr,
                ConditionExpression="attribute_not_exists(pk) OR version = :exp",
                ExpressionAttributeValues=values,
            )
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def attention_ack(self, project: str, surface: str, item_id: str,
                      *, dismiss: bool, ttl_days: int = 90) -> None:
        self.table("attention").put_item(Item={
            "pk": f"{project}#{surface}",
            "sk": f"ack#{item_id}",
            "dismissed": dismiss,
            "expires_at_epoch": int(time.time()) + ttl_days * 86400,
        })


    # ---- Drive mirrors (read-only human-readable snapshots) ----
    def export_mirrors(self, store, project: str, *, recent_events: int = 200) -> None:
        """Write _manifest/*.json mirrors of operational state. The DynamoDB
        copy is authoritative; these are convenience snapshots — readable,
        diffable, versioned by Drive, never written by anything else."""
        import json as _json

        def _q(table, *, cap=None, **kwargs):
            items, start = [], None
            while True:
                if start:
                    kwargs["ExclusiveStartKey"] = start
                resp = self.table(table).query(**kwargs)
                items.extend(resp.get("Items", []))
                start = resp.get("LastEvaluatedKey")
                # Honor an overall cap: DynamoDB Limit is per-page, so paginating
                # past it would return everything. Stop once we have enough.
                if not start or (cap is not None and len(items) >= cap):
                    break
            return items[:cap] if cap is not None else items

        def _clean(items):
            from decimal import Decimal
            def conv(v):
                if isinstance(v, Decimal):
                    return int(v) if v == int(v) else float(v)
                if isinstance(v, dict):
                    return {k: conv(x) for k, x in v.items()}
                if isinstance(v, list):
                    return [conv(x) for x in v]
                return v
            return [conv(dict(i)) for i in items]

        header = {"_mirror": "read-only — authoritative copy is DynamoDB"}

        # Each mirror self-gates on content: in Phase 0 the actions/conflicts
        # tables are empty (no materialize.py yet), so no empty mirror files
        # are written — they appear when their store is populated.
        actions = _clean(_q("actions", KeyConditionExpression="pk = :p",
                            ExpressionAttributeValues={":p": project}))
        if actions:
            store.write_text("_manifest/pending_actions.json",
                             _json.dumps({**header, "items": actions}, indent=1, sort_keys=True))
        conflicts = _clean(_q("conflicts", KeyConditionExpression="pk = :p",
                             ExpressionAttributeValues={":p": project}))
        if conflicts:
            store.write_text("_manifest/conflicts.json",
                             _json.dumps({**header, "items": conflicts}, indent=1, sort_keys=True))
        events = _clean(_q("events", IndexName="gsi-time",
                          KeyConditionExpression="gsi_time_pk = :p",
                          ExpressionAttributeValues={":p": project},
                          ScanIndexForward=False, cap=recent_events))
        if events:
            lines = [_json.dumps(header)] + [_json.dumps(e, sort_keys=True) for e in events]
            store.write_text("_manifest/knowledge_events.jsonl", "\n".join(lines))


def with_retry(fn: Callable[[], bool], attempts: int = 5) -> bool:
    """Retry a conditional operation that returns False on a lost race."""
    for i in range(attempts):
        if fn():
            return True
        time.sleep(0.05 * (2 ** i))
    return False
