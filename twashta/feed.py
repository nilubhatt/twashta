"""Manual snippet intake — Teams/Outlook content until Graph API access lands.

Captures the snippet into twashta-kb/_raw/snippets/ (KB-owned intake area),
dedupes by content hash, honors pre-ingest forget tombstones, and registers a
pending row. Content from pasted snippets is `asserted` authenticity and
snippet-rank authority — it can never silently become canonical truth.
"""

from __future__ import annotations

import datetime as dt
import hashlib
from dataclasses import dataclass

from .dynamo import Dynamo
from .kbstore import KBStore, forgotten_in_any_manifest
from .manifest import Manifest


@dataclass(frozen=True)
class FeedResult:
    status: str  # captured | duplicate | tombstoned
    path: str = ""
    content_hash: str = ""
    # True when a concurrent forget made us write-then-delete (rollback). On a
    # revision-retaining backend that delete leaves Drive revisions/trash, so the
    # CLI surfaces a manual-purge note for the path.
    rolled_back: bool = False


def detect_snippet_type(text: str) -> str:
    head = text[:800].lower()
    if any(marker in head for marker in ("from:", "subject:", "to:", "cc:")):
        return "email"
    return "snippet"


def capture_snippet(
    *,
    text: str,
    project: str,
    store: KBStore,
    manifest: Manifest,
    dynamo: Dynamo | None = None,
) -> FeedResult:
    normalized = text.strip()
    if not normalized:
        raise ValueError("empty snippet")
    content_hash = hashlib.sha256(normalized.encode("utf-8", errors="replace")).hexdigest()
    path = f"_raw/snippets/{content_hash[:16]}.txt"
    source_doc_id = f"kb://{path}"

    # Pre-ingest forget tombstone: re-pasting forgotten content cannot resurrect
    # it. Check BOTH forms up front — the content tombstone AND a forgotten ENTRY
    # for this content-addressed doc id — so a known-forgotten snippet is refused
    # BEFORE we write anything. On a revision-retaining backend (Drive) a
    # write-then-rollback would otherwise create avoidable revision/trash residue
    # for content the system already knew was forbidden. (The compare-after-write
    # below still covers a forget that races us AFTER this check.)
    if manifest.is_content_tombstoned(content_hash) or (
            (e := manifest.get(source_doc_id)) is not None and e.state == "forgotten"):
        return FeedResult(status="tombstoned", content_hash=content_hash)

    already_captured = store.read_text(path) is not None

    def _register_pending() -> None:
        # pending_add is idempotent (deterministic key, conditional put), so
        # re-registering a still-unprocessed duplicate is safe. This recovers
        # the crash window: file write succeeded but pending registration was
        # lost — without it, the doc would sit captured-but-invisible forever.
        if dynamo is None:
            return
        entry = manifest.get(source_doc_id)
        if entry is not None and entry.state == "processed":
            return  # already ingested — no pending work
        detected_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        dynamo.pending_add(project, source_doc_id, detected_at)

    if already_captured:
        _register_pending()
        result = FeedResult(status="duplicate", path=path, content_hash=content_hash)
    else:
        store.write_text(path, normalized)
        _register_pending()
        result = FeedResult(status="captured", path=path, content_hash=content_hash)

    # Compare-after-write vs a concurrent `kb forget` (capture is lock-free by
    # design — see [[design]] §"MCP = reads + lightweight writes"). The initial
    # tombstone check used `manifest`, read before forget may have run; reload
    # from the store and re-check. If forget tombstoned this content in the
    # meantime, undo our write so a late capture can't defeat the erasure —
    # forget always tombstones BEFORE it deletes, so a reloaded tombstone here
    # means the raw file is ours to remove. Read EVERY manifest copy (not the
    # lenient write-convergent one): under divergent _manifest/ folders a racing
    # forget's tombstone may live in a copy the lenient read skips. Forgotten-in-
    # ANY-copy ⟹ roll back — the fail-safe direction for erasure.
    if forgotten_in_any_manifest(store, source_doc_id, content_hash):
        deleted = store.delete(path)
        if dynamo is not None:
            dynamo.pending_consume(project, source_doc_id)
            # Recompute the cursor: pending_consume only decrements the count,
            # leaving oldest_detected stale — fix it so kb status / staleness
            # guardrails don't see a phantom oldest after the rollback.
            # Best-effort: a transient failure here is self-healing (the next
            # sync's recompute, under the lock, reconciles oldest_detected),
            # so it must not turn a lock-free capture into an error.
            try:
                dynamo.pending_recompute_cursor(project)
            except Exception:
                pass
        return FeedResult(status="tombstoned", content_hash=content_hash,
                          path=path, rolled_back=deleted)
    return result
