"""SOURCE_REPLACED cascade — stage-first, resumable, retirement-registry.

A genuine content change on an already-processed doc must retire the old
revision's *derived artifacts*, not just process the new version.

"Complete" means: every artifact class that ACTUALLY EXISTS for this doc has
been retired. The retirement steps are a registry keyed by artifact class —
each runs only if a handler is registered (i.e. that store is live). A class
with no live store yet is recorded `na:no_store` — *not applicable*, not
"blocked": it is genuinely vacuous because no such artifact was ever produced.
When facts/conflicts/actions/signals come online, their handlers register and
a doc replaced *after* it produced those artifacts retires them for real.

In the current build the only derived artifact is the chunk file, so the
cascade is complete after the chunk rewrite + manifest advance. The run record
in twashta-sync is the single parent; completion is what advances the
manifest's processed_content_revision_id (so a crash before completion resumes
against the right old revision)."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Callable

from .events import Event, EventSink
from .manifest import Manifest

# Phase-1 hook points, in cascade order. Each receives (staged, old_revision).
HOOK_NAMES = (
    "pointer_safe_swap",       # step 2: fact pointers move + old versions retired
    "retire_remainder",        # step 3: GSI-source sweep of non-current old versions
    "residual_signals",        # step 3b: old-revision signal rows deleted
    "old_revision_conflicts",  # step 4: held-side conflicts closed
    "materialized_actions",    # step 4b: provenance refresh/remove via reverse links
)

CascadeHook = Callable[[object, str], None]  # (StagedDoc, old_revision)


@dataclass
class ReplacementRun:
    source_doc_id: str
    old_revision: str
    new_revision: str
    steps_done: list[str] = field(default_factory=list)
    complete: bool = False

    def has(self, step: str) -> bool:
        return any(s == step or s.startswith(f"{step}:") for s in self.steps_done)

    def to_item(self) -> dict:
        """Full serialization for the run record — no field cherry-picking, so
        adding a field can't silently drop it from the persisted run."""
        from dataclasses import asdict
        return asdict(self)

    @classmethod
    def from_item(cls, item: dict | None) -> "ReplacementRun | None":
        if not item:
            return None
        fields = {f.name for f in __import__("dataclasses").fields(cls)}
        return cls(**{k: v for k, v in item.items() if k in fields})


RunStore = Callable[[ReplacementRun], None]
RunLoader = Callable[[str], ReplacementRun | None]


def _noop_abort() -> None:
    return None


def run_replacement(
    *,
    staged,                       # ingest.StagedDoc — metadata only, no raw_text
    manifest: Manifest,
    events: EventSink,
    hooks: dict[str, CascadeHook] | None = None,
    run_store: RunStore | None = None,
    run_loader: RunLoader | None = None,
    abort_check=_noop_abort,
) -> ReplacementRun:
    """Run the retirement cascade for one replaced doc — RESUMABLE: a prior
    crashed run for the same revision pair is loaded and completed checkpoints
    are skipped. The new revision's CHUNK FILE was already (re)written by
    ingestion pass 1, so this stage needs no raw_text — it runs the retirement
    registry, advances the content revision at completion, and emits the event.
    abort_check runs between checkpoints so a lost sync lock stops the cascade."""
    hooks = hooks or {}
    old_revision = manifest.old_content_revision(staged.source_doc_id)

    run = run_loader(staged.source_doc_id) if run_loader else None
    if (run is None or run.complete
            or run.new_revision != staged.source_revision_id):
        run = ReplacementRun(
            source_doc_id=staged.source_doc_id,
            old_revision=old_revision,
            new_revision=staged.source_revision_id,
        )

    def checkpoint(step: str) -> None:
        abort_check()  # stop before persisting another step if the lock was lost
        run.steps_done.append(step)
        if run_store:
            run_store(run)

    # Step 1 — stage checkpoint. Nothing canonical has changed yet.
    if not run.has("stage"):
        checkpoint("stage")

    # Steps 2–4b — fact/conflict/action/signal retirement registry. A class
    # with a registered handler is retired for real; a class with no live store
    # is recorded `na:no_store` (not applicable — no such artifact was produced).
    for name in HOOK_NAMES:
        if run.has(name):
            continue
        hook = hooks.get(name)
        if hook is not None:
            abort_check()  # do not mutate retirement state if the lease was lost
            hook(staged, old_revision)
            checkpoint(name)
        else:
            checkpoint(f"{name}:na:no_store")

    # Step 5 — the new revision's chunk file was written in ingestion pass 1 at
    # its own revision-addressed path (chunk files are no longer overwritten in
    # place). The OLD revision's file is retired by the sync after the manifest
    # pointer advances (queued in the manifest's chunk-GC list), not here.
    # Recorded for the audit trail.
    if not run.has("chunk_rewrite"):
        checkpoint("chunk_rewrite:done_in_pass1")

    # Step 6 — summary regeneration: no summarizer store live yet.
    if not run.has("summary"):
        checkpoint("summary:na:no_store")

    # Complete — advance the content revision only now, so a crashed cascade
    # resumes targeting the right old revision.
    abort_check()
    manifest.complete_replacement(staged.source_doc_id, staged.source_revision_id)
    run.complete = True
    if run_store:
        run_store(run)
    events.emit(Event(
        event_type="SOURCE_REPLACED",
        project=staged.project,
        entity="doc",
        idempotency_key=(
            f"SOURCE_REPLACED#{staged.source_doc_id}#{staged.source_revision_id}"
        ),
        detail={
            "source_doc_id": staged.source_doc_id,
            "old_revision": old_revision,
            "new_revision": staged.source_revision_id,
            "completed_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        },
    ))
    return run
