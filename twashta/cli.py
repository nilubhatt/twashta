"""kb — the Twashta CLI.

Row-1 surface: init, projects, use, status, ingest, feed. The remaining MVP
commands (sync, today, missed, followups, investigate, draft, review) land
with their build-order rows and are registered here as explicit stubs so the
surface is visible from day one.
"""

from __future__ import annotations

import argparse
import contextlib
import sys
import time

from ulid import ULID

from . import config as configmod
from . import llm
from .dates import llm_content_date_extractor
from .kbstore import KBDivergenceError


def _load_cfg(args) -> "configmod.Config":
    return configmod.load(getattr(args, "config", None))


def _noop_abort() -> None:
    return None


class _LockBusy(Exception):
    """Another runner holds the project's sync lock."""
    def __init__(self, holder: dict):
        self.holder = holder or {}


class _LockUnavailable(Exception):
    """DynamoDB couldn't be reached to acquire the lock."""


class _LockCtx:
    def __init__(self, dynamo, abort_check, locked):
        self.dynamo = dynamo
        self.abort_check = abort_check
        self.locked = locked


@contextlib.contextmanager
def _sync_lock(project_name: str, *, no_lock: bool):
    """Acquire the global per-project sync lock and heartbeat its 60s lease,
    yielding a _LockCtx with `.dynamo` and an `.abort_check` that raises
    SyncLockLost once the lease is lost. EVERY manifest/KB writer (sync AND
    forget) must run inside this — the manifest is a single-writer artifact, so
    a lock-free writer races a concurrent runner and loses writes (last-writer-
    wins on processed_docs.json). `no_lock` is the fully-local escape hatch:
    no DynamoDB at all (single-user, nothing to race)."""
    import threading

    from .ingest import SyncLockLost

    if no_lock:
        print("--no-lock: running without DynamoDB (no lock, events, or pending queue)")
        yield _LockCtx(dynamo=None, abort_check=_noop_abort, locked=False)
        return

    try:
        from .dynamo import Dynamo
        dynamo = Dynamo()
        run_id = str(ULID())
        locked = dynamo.acquire_sync_lock(project_name, run_id)
    except Exception as e:
        raise _LockUnavailable() from e
    if not locked:
        raise _LockBusy(dynamo.lock_holder(project_name) or {})

    from .dynamo import LOCK_LEASE_SECONDS
    stop_hb = threading.Event()
    lock_lost = threading.Event()
    # Local copy of the lease deadline (wall clock, matching the Dynamo lease),
    # refreshed ONLY on a successful heartbeat. abort_check() trips on it even
    # when the heartbeat thread never recorded a failure — the case the failure
    # flag alone misses: the WHOLE process suspended past the lease (laptop
    # sleep, SIGSTOP, VM pause). On resume the wall clock is already past the
    # deadline, so we abort before writing, even though another runner may have
    # acquired the expired lease while we were frozen.
    lease = {"deadline": time.time() + LOCK_LEASE_SECONDS}

    def _hb() -> None:
        while not stop_hb.wait(LOCK_LEASE_SECONDS / 2):
            try:
                dynamo.heartbeat_sync_lock(project_name, run_id)
                lease["deadline"] = time.time() + LOCK_LEASE_SECONDS
            except Exception:
                lock_lost.set()
                return
    threading.Thread(target=_hb, daemon=True).start()

    def abort_check() -> None:
        if lock_lost.is_set():
            raise SyncLockLost(
                "sync lock heartbeat failed — another runner may hold the "
                "lock; aborting before further writes")
        if time.time() >= lease["deadline"]:
            raise SyncLockLost(
                f"sync lock lease expired (process likely paused past the "
                f"{LOCK_LEASE_SECONDS}s lease) — another runner may hold the "
                "lock; aborting before further writes")

    try:
        yield _LockCtx(dynamo=dynamo, abort_check=abort_check, locked=True)
    finally:
        stop_hb.set()
        dynamo.release_sync_lock(project_name, run_id)


def cmd_init(args) -> int:
    cfg = _load_cfg(args)
    from .environ import current_env, resource_prefix
    print(f"environment: {current_env()} → resources {resource_prefix()}-*")
    from .dynamo import Dynamo
    d = Dynamo()
    created = d.ensure_tables()
    if created:
        print("created tables:")
        for t in created:
            print(f"  {t}")
    else:
        print("all tables present")
    import os
    if os.environ.get("PINECONE_API_KEY"):
        from .vectors import VectorStoreError, ensure_index
        try:
            print(f"pinecone index: {ensure_index()} (ready)")
        except VectorStoreError as e:
            print(f"pinecone: {e}", file=sys.stderr)
    else:
        print("pinecone: PINECONE_API_KEY not set — skipping index bootstrap")
    print(f"workspace: {cfg.workspace} · projects: {', '.join(sorted(cfg.projects))}")
    return 0


def cmd_fathom(args) -> int:
    cfg = _load_cfg(args)
    project = args.project or configmod.active_project(cfg)
    from .fathom import FathomError, capture_transcript
    from .ingest import load_manifest
    from .kbstore import DriveKBStore, LocalKBStore

    if args.local_kb:
        store = LocalKBStore(args.local_kb)
        dynamo = None
    else:
        from .drive import DriveClient
        from .dynamo import Dynamo
        store = DriveKBStore(DriveClient(), cfg.kb_root_folder_id)
        dynamo = Dynamo()
    manifest = load_manifest(store)
    try:
        result = capture_transcript(meeting_id=args.meeting_id, project=project,
                                    store=store, manifest=manifest, dynamo=dynamo)
    except FathomError as e:
        print(f"fathom error: {e}", file=sys.stderr)
        return 2
    if result.status == "captured":
        print(f"captured transcript {result.title!r} → {result.path} "
              f"(project {project}; ingested at next kb sync)")
    elif result.status == "duplicate":
        print(f"duplicate — already captured at {result.path}; pending re-checked")
    else:
        print("this transcript was forgotten (tombstoned) — refusing to re-capture")
        if result.rolled_back and getattr(store, "retains_deleted_revisions", False):
            print(f"note: a Drive revision was created and trashed for {result.path} "
                  f"— purge its revisions/trash manually to complete erasure")
    return 0


def cmd_projects(args) -> int:
    cfg = _load_cfg(args)
    active = configmod.active_project(cfg)
    print(f"Active project: {active}\n")
    print(f"{'PROJECT':<20} {'TYPE':<8} {'PARENT':<14} {'CLIENT':<7}")
    for p in cfg.projects.values():
        kind = "parent" if p.parent is None else "sub"
        print(f"{p.name:<20} {kind:<8} {p.parent or '—':<14} {'yes' if p.client else 'no':<7}")
    return 0


def cmd_use(args) -> int:
    cfg = _load_cfg(args)
    configmod.set_active_project(cfg, args.project)
    print(f"Active project: {args.project}")
    return 0


def cmd_status(args) -> int:
    cfg = _load_cfg(args)
    active = configmod.active_project(cfg)
    from .environ import current_env, resource_prefix
    print(f"environment: {current_env()} (resources: {resource_prefix()}-*)")
    print(f"workspace: {cfg.workspace}")
    print(f"active project: {active}")
    try:
        from .dynamo import Dynamo
        d = Dynamo()
        cursor = d.pending_cursor(active)
        holder = d.lock_holder(active)
        print(f"pending files: {cursor['pending_count']}"
              + (f" (oldest {cursor['oldest_detected']})" if cursor["oldest_detected"] else ""))
        print(f"sync lock: {'held by ' + holder['host'] if holder else 'free'}")
    except Exception as e:  # AWS not configured yet is a normal early state
        print(f"dynamo: unavailable ({type(e).__name__}: {e})")

    # Out-of-band deletions of forgotten raw files (capture rollback / sync
    # self-heal) leave bytes in Drive revisions/trash — surface the durable
    # manual-purge obligation so erasure can be completed.
    try:
        from .ingest import load_manifest
        from .kbstore import DriveKBStore, LocalKBStore
        if args.local_kb:
            store = LocalKBStore(args.local_kb)
        else:
            from .drive import DriveClient
            store = DriveKBStore(DriveClient(), cfg.kb_root_folder_id)
        purge = load_manifest(store).pending_manual_purge()
        if purge:
            print(f"manual Drive purge pending ({len(purge)} file(s) deleted "
                  f"out-of-band — purge their revisions/trash, then "
                  f"`kb purge-ack`):")
            for p in purge:
                print(f"  {p}")
    except KBDivergenceError as e:
        # The one command that must survive divergence — it's the diagnostic that
        # tells the operator how to recover when every other command fails closed.
        print(f"manifest divergence: {e}")
        print("→ run `kb repair-manifest` to reconcile (safe union of tombstones).")
    except Exception:
        pass  # store/creds unavailable — best-effort, skip
    return 0


def cmd_ingest(args) -> int:
    cfg = _load_cfg(args)
    project_name = args.project or configmod.active_project(cfg)
    project = cfg.project(project_name)
    folder_id = args.folder_id or project.drive_folder_id
    if not folder_id or folder_id == "TBD":
        folder_id = None  # snippet/transcript-only run — valid without Drive sources

    from .ingest import SyncLockLost, run_ingest
    from .kbstore import DriveKBStore, LocalKBStore

    # Drive is only constructed when actually needed (source folder or Drive
    # KB store) — local KB + snippet ingestion must work without Google creds.
    drive = None
    if folder_id or not args.local_kb:
        from .drive import DriveClient
        drive = DriveClient()
    store = (LocalKBStore(args.local_kb) if args.local_kb
             else DriveKBStore(drive, cfg.kb_root_folder_id))
    if folder_id is None:
        print(f"note: project {project_name!r} has no drive_folder_id — "
              f"ingesting KB intake (snippets/transcripts) only")

    provider = cfg.provider("batch")
    model = cfg.env.get("LLM_MODEL_FAST", "claude-haiku-4-5")

    def llm_call(system_prompt: str, user_message: str) -> llm.LLMResult:
        return llm.call(system_prompt, user_message, model=model, provider=provider)

    # Sync lock: one writer, whoever it is (Mac, launchd, EC2). --no-lock is the
    # fully-local escape hatch (no DynamoDB at all).
    try:
        with _sync_lock(project_name, no_lock=args.no_lock) as lk:
            from .events import DynamoEventSink, NullSink
            sink = DynamoEventSink(lk.dynamo) if lk.dynamo is not None else NullSink()

            run_store = run_loader = None
            if lk.dynamo is not None:
                from .replacement import ReplacementRun

                def run_store(run):  # noqa: F811 — intentional rebind
                    lk.dynamo.replacement_run_save(project_name, run.to_item())

                def run_loader(source_doc_id):  # noqa: F811
                    return ReplacementRun.from_item(
                        lk.dynamo.replacement_run_load(project_name, source_doc_id))

            report = run_ingest(
                project=project_name,
                store=store,
                extract_content_date=llm_content_date_extractor(llm_call),
                drive=drive,
                folder_id=folder_id,
                source_folder_name=args.folder_name or project.display,
                abort_check=lk.abort_check,
                events=sink,
                replacement_run_store=run_store,
                replacement_run_loader=run_loader,
            )
            if lk.dynamo is not None:
                # Finalization is still inside the locked critical section
                # (design: the lock covers pending updates, cursor recompute, and
                # mirror export), so every write is gated — a lost lease stops
                # here too, checked immediately before each destructive op.
                for item in lk.dynamo.pending_list(project_name):
                    if item["source_doc_id"] in report.settled_doc_ids:
                        lk.abort_check()
                        lk.dynamo.pending_consume(project_name, item["source_doc_id"])
                # Unextractable docs stay pending — they are not settled.
                lk.abort_check()
                lk.dynamo.pending_recompute_cursor(project_name)
                lk.abort_check()
                lk.dynamo.export_mirrors(store, project_name)
    except _LockBusy as e:
        print(f"sync already running on {e.holder.get('host', 'unknown')!r} — exiting")
        return 3
    except _LockUnavailable as e:
        print(f"error: cannot reach DynamoDB for the sync lock "
              f"({type(e.__cause__).__name__}) — run `kb init` / check AWS, or "
              f"pass --no-lock for local-only development", file=sys.stderr)
        return 2
    except SyncLockLost as e:
        print(f"error: {e}", file=sys.stderr)
        return 3

    print(report.summary())
    if report.replaced:
        print("content changes — replacement cascade ran for: "
              + ", ".join(report.replaced))
    if report.unextractable:
        print("unextractable (no text path yet): " + ", ".join(report.unextractable))
    if report.manual_purge:
        print("\ncleaned up forgotten raw files; their bytes survive in Drive "
              "revisions/trash — purge manually (also tracked in `kb status`):")
        for path in report.manual_purge:
            print(f"  {path}")
    return 0


def cmd_feed(args) -> int:
    cfg = _load_cfg(args)
    project = args.project or configmod.active_project(cfg)
    text = args.text if args.text else sys.stdin.read()

    from .feed import capture_snippet, detect_snippet_type
    from .ingest import load_manifest
    from .kbstore import DriveKBStore, LocalKBStore

    if args.local_kb:
        store = LocalKBStore(args.local_kb)
        dynamo = None
    else:
        from .drive import DriveClient
        from .dynamo import Dynamo
        store = DriveKBStore(DriveClient(), cfg.kb_root_folder_id)
        dynamo = Dynamo()

    manifest = load_manifest(store)
    result = capture_snippet(
        text=text, project=project, store=store, manifest=manifest, dynamo=dynamo,
    )
    kind = detect_snippet_type(text)
    if result.status == "captured":
        print(f"captured {kind} → {result.path} (processed at next kb sync; "
              f"snippet authority — facts enter via review)")
    elif result.status == "duplicate":
        print(f"duplicate — already captured at {result.path}; no-op")
    else:
        print("this content was forgotten (tombstoned) — refusing to re-ingest")
        if result.rolled_back and getattr(store, "retains_deleted_revisions", False):
            print(f"note: a Drive revision was created and trashed for {result.path} "
                  f"— purge its revisions/trash manually to complete erasure")
    return 0


def cmd_forget(args) -> int:
    cfg = _load_cfg(args)
    project = args.project or configmod.active_project(cfg)

    from .events import DynamoEventSink, NullSink
    from .forget import ForgetRun, run_forget
    from .ingest import SyncLockLost, load_manifest, save_manifest
    from .kbstore import DriveKBStore, LocalKBStore

    # forget is a manifest writer, so it must serialize with sync under the same
    # global lock. --local-kb is the fully-local single-user path: no DynamoDB,
    # hence no lock and no concurrent runner to race.
    no_lock = bool(args.local_kb)
    if args.local_kb:
        store = LocalKBStore(args.local_kb)
    else:
        from .drive import DriveClient
        store = DriveKBStore(DriveClient(), cfg.kb_root_folder_id)

    def _persist(m) -> None:
        save_manifest(store, m)

    try:
        with _sync_lock(project, no_lock=no_lock) as lk:
            sink = DynamoEventSink(lk.dynamo) if lk.dynamo is not None else NullSink()
            run_store = run_loader = None
            if lk.dynamo is not None:
                def run_store(run):  # noqa: F811 — intentional rebind
                    lk.dynamo.forget_run_save(project, run.to_item())

                def run_loader(source_doc_id):  # noqa: F811
                    return ForgetRun.from_item(
                        lk.dynamo.forget_run_load(project, source_doc_id))

            manifest = load_manifest(store)
            result = run_forget(
                source_doc_id=args.source, project=project, manifest=manifest,
                store=store, events=sink, dynamo=lk.dynamo,
                run_store=run_store, run_loader=run_loader,
                redact_events=args.redact_events, abort_check=lk.abort_check,
                persist_manifest=_persist,
            )
            # No trailing save: run_forget persists every manifest mutation
            # (content + entry tombstone) via _persist before its checkpoint, so
            # an extra ungated save here would be both redundant and a write
            # outside the gated path.
    except _LockBusy as e:
        print(f"sync already running on {e.holder.get('host', 'unknown')!r} — "
              f"forget must wait for it; retry shortly")
        return 3
    except _LockUnavailable as e:
        print(f"error: cannot reach DynamoDB for the sync lock "
              f"({type(e.__cause__).__name__}) — run `kb init` / check AWS, or "
              f"use --local-kb for local-only development", file=sys.stderr)
        return 2
    except SyncLockLost as e:
        print(f"error: {e}", file=sys.stderr)
        return 3

    if result.status == "already_forgotten":
        print(f"{args.source} is already forgotten — no-op")
        return 0
    label = ("forgotten before ingestion" if result.status == "pre_ingest_forgotten"
             else "forgotten")
    print(f"{args.source}: {label} (project {project}"
          + ("; events redacted" if result.events_redacted else "") + ")")
    if args.redact_events and not result.events_redacted:
        print("note: --redact-events recorded but no content-bearing events exist "
              "yet (event-content redaction lands with the fact store in Phase 1)")
    if result.purge_checklist:
        print("\nDrive keeps old revisions and trashed files under its own "
              "retention — for true purge, delete prior revisions / empty trash for:")
        for path in result.purge_checklist:
            print(f"  {path}")
    return 0


def _kb_store(args, cfg):
    """Build the KB store for a command (local dir or Drive), mirroring feed/forget."""
    from .kbstore import DriveKBStore, LocalKBStore
    if args.local_kb:
        return LocalKBStore(args.local_kb)
    from .drive import DriveClient
    return DriveKBStore(DriveClient(), cfg.kb_root_folder_id)


def cmd_repair_manifest(args) -> int:
    cfg = _load_cfg(args)
    project = args.project or configmod.active_project(cfg)
    from .ingest import SyncLockLost
    from .kbstore import MANIFEST_PATH
    from .manifest import Manifest

    store = _kb_store(args, cfg)
    try:
        with _sync_lock(project, no_lock=bool(args.local_kb)) as lk:
            copies = store.read_all_text(MANIFEST_PATH)  # bypasses fail-closed
            if len({*copies}) <= 1:
                print("no manifest divergence — nothing to reconcile")
                return 0
            merged = Manifest.reconcile([Manifest.loads(c) for c in copies])
            lk.abort_check()
            # Write-before-delete: the merged copy is made durable in the
            # canonical folder FIRST, then the stale duplicates are removed. A
            # delete-all-then-write would leave a crash window with NO manifest,
            # which reads as empty and drops every tombstone — the exact erasure
            # regression repair exists to prevent. A crash mid-consolidate leaves
            # the merged copy plus some stale dups (still divergent → re-run).
            store.consolidate(MANIFEST_PATH, merged.dumps(), abort_check=lk.abort_check)
            print(f"reconciled {len(copies)} divergent manifest copies into one "
                  f"(union of content tombstones; forgotten-wins per doc). "
                  f"{len(merged.pending_manual_purge())} manual-purge obligation(s) "
                  f"carried forward.")
    except _LockBusy as e:
        print(f"sync running on {e.holder.get('host', 'unknown')!r} — retry shortly")
        return 3
    except _LockUnavailable as e:
        print(f"error: cannot reach DynamoDB for the sync lock "
              f"({type(e.__cause__).__name__}) — or use --local-kb", file=sys.stderr)
        return 2
    except SyncLockLost as e:
        print(f"error: {e}", file=sys.stderr)
        return 3
    return 0


def cmd_purge_ack(args) -> int:
    cfg = _load_cfg(args)
    project = args.project or configmod.active_project(cfg)
    from .ingest import SyncLockLost, load_manifest, save_manifest

    if not args.all and not args.path:
        print("specify a path to acknowledge, or --all", file=sys.stderr)
        return 2
    store = _kb_store(args, cfg)
    try:
        with _sync_lock(project, no_lock=bool(args.local_kb)) as lk:
            m = load_manifest(store)
            before = len(m.pending_manual_purge())
            lk.abort_check()
            m.ack_manual_purge(None if args.all else args.path)
            save_manifest(store, m)
            print(f"acknowledged {before - len(m.pending_manual_purge())} "
                  f"manual-purge obligation(s)")
    except _LockBusy as e:
        print(f"sync running on {e.holder.get('host', 'unknown')!r} — retry shortly")
        return 3
    except _LockUnavailable as e:
        print(f"error: cannot reach DynamoDB for the sync lock "
              f"({type(e.__cause__).__name__}) — or use --local-kb", file=sys.stderr)
        return 2
    except SyncLockLost as e:
        print(f"error: {e}", file=sys.stderr)
        return 3
    return 0


def _stub(name: str, row: str):
    def run(args) -> int:
        print(f"kb {name}: not built yet — arrives with build-order {row} "
              f"(see docs/design.md §17)")
        return 4
    return run


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="kb", description="Twashta — executive memory + investigation")
    parser.add_argument("--config", help="path to twashta.yaml")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create DynamoDB tables, validate config").set_defaults(fn=cmd_init)
    sub.add_parser("projects", help="list projects").set_defaults(fn=cmd_projects)

    p_use = sub.add_parser("use", help="switch active project")
    p_use.add_argument("project")
    p_use.set_defaults(fn=cmd_use)

    p_status = sub.add_parser("status", help="workspace status")
    p_status.add_argument("--local-kb", help="local KB dir instead of Drive (dev/testing)")
    p_status.set_defaults(fn=cmd_status)

    for alias, help_text in (
        ("sync", "ingest all sources — Drive folder + captured snippets/transcripts (idempotent)"),
        ("ingest", "alias of sync"),
    ):
        p_ing = sub.add_parser(alias, help=help_text)
        p_ing.add_argument("--project")
        p_ing.add_argument("--folder-id", help="override the project's Drive folder id")
        p_ing.add_argument("--folder-name", help="display name for source_folder")
        p_ing.add_argument("--local-kb", help="local KB dir instead of Drive (dev/testing)")
        p_ing.add_argument("--no-lock", action="store_true",
                           help="skip the DynamoDB sync lock — SINGLE-RUNNER local "
                                "development only; never run concurrently with another "
                                "sync/forget (no lock = no safety)")
        p_ing.set_defaults(fn=cmd_ingest)

    p_fathom = sub.add_parser("fathom", help="capture a Fathom meeting transcript")
    fathom_sub = p_fathom.add_subparsers(dest="fathom_cmd", required=True)
    p_pull = fathom_sub.add_parser("pull", help="fetch one meeting transcript into the KB intake")
    p_pull.add_argument("meeting_id")
    p_pull.add_argument("--project")
    p_pull.add_argument("--local-kb")
    p_pull.set_defaults(fn=cmd_fathom)

    p_feed = sub.add_parser("feed", help="capture a pasted email/chat snippet")
    p_feed.add_argument("--text", help="snippet text (default: stdin)")
    p_feed.add_argument("--project")
    p_feed.add_argument("--local-kb")
    p_feed.set_defaults(fn=cmd_feed)

    p_forget = sub.add_parser("forget", help="right-to-forget: erase a source doc and its derived artifacts")
    p_forget.add_argument("--source", required=True,
                          help="source_doc_id to forget (e.g. drive://... or kb://_raw/snippets/...)")
    p_forget.add_argument("--project")
    p_forget.add_argument("--local-kb")
    p_forget.add_argument("--redact-events", action="store_true",
                          help="also rewrite content-bearing events to salted hashes (identity erasure)")
    p_forget.set_defaults(fn=cmd_forget)

    p_repair = sub.add_parser("repair-manifest",
                              help="reconcile divergent duplicate manifests (Drive --no-lock race)")
    p_repair.add_argument("--project")
    p_repair.add_argument("--local-kb")
    p_repair.set_defaults(fn=cmd_repair_manifest)

    p_purge = sub.add_parser("purge-ack",
                             help="acknowledge a completed manual Drive revision/trash purge")
    p_purge.add_argument("path", nargs="?", help="the purged path (omit with --all)")
    p_purge.add_argument("--all", action="store_true", help="acknowledge every pending purge")
    p_purge.add_argument("--project")
    p_purge.add_argument("--local-kb")
    p_purge.set_defaults(fn=cmd_purge_ack)

    for name, row in [
        ("today", "row 6"), ("missed", "row 7"),
        ("followups", "row 5"), ("investigate", "row 8"), ("draft", "row 9"),
        ("review", "row 2"),
    ]:
        p = sub.add_parser(name)
        p.add_argument("rest", nargs="*")
        p.set_defaults(fn=_stub(name, row))

    args = parser.parse_args(argv)
    try:
        return args.fn(args)
    except configmod.ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2
    except llm.LLMError as e:
        print(f"llm error: {e}", file=sys.stderr)
        return 2
    except KBDivergenceError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
