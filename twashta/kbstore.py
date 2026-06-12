"""KB artifact storage — the twashta-kb/ tree.

Drive in production (human-readable, version history); a local directory for
tests and offline development. Same paths, same contract.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from .drive import DriveClient
from .manifest import Manifest

MANIFEST_PATH = "_manifest/processed_docs.json"


def forgotten_in_any_manifest(store, source_doc_id: str, body_hash: str) -> bool:
    """True if ANY duplicate manifest copy marks this doc forgotten or tombstones
    its body hash. The lock-free capture erasure guards (fathom/feed) must NOT use
    a lenient read here: under divergent _manifest/ folders a racing `kb forget`'s
    tombstone may live in a copy the write-convergent (min-folder) read skips, so a
    lenient read would miss the erasure and resurrect forgotten content. Reading
    every copy and treating forgotten-in-ANY as forgotten is the fail-safe
    direction — worst case a benign capture is rolled back, never a forget defeated.
    Honors both tombstone forms (bare body hash + the doc-id entry tombstone)."""
    for raw in store.read_all_text(MANIFEST_PATH):
        fm = Manifest.loads(raw)
        entry = fm.get(source_doc_id)
        if fm.is_content_tombstoned(body_hash) or (
                entry is not None and entry.state == "forgotten"):
            return True
    return False


class KBDivergenceError(Exception):
    """A path resolved to MULTIPLE duplicate copies with DIFFERENT content. Only
    the Drive backend can hit this (duplicate folders from a lock-free / --no-lock
    create race). For content-addressed artifacts duplicates are byte-identical
    so it never fires; for the MUTABLE manifest it means two divergent ledgers
    exist and the system cannot know which is authoritative — so reads FAIL CLOSED
    rather than silently pick one and overwrite the other (which could drop
    tombstones and resurrect forgotten content). The operator reconciles by
    deleting the stale duplicate folder."""

    def __init__(self, path: str, copies: int):
        super().__init__(
            f"{path}: {copies} duplicate copies with divergent content — refusing "
            f"to read a mutable file with no authoritative version. Reconcile by "
            f"removing the stale duplicate folder in Drive, then retry.")
        self.path = path
        self.copies = copies


class KBStore(Protocol):
    # A STRICT read may raise KBDivergenceError (Drive backend, divergent
    # duplicate copies of a mutable canonical file — the manifest). A lenient
    # (default) read resolves divergence to the write-convergent copy instead.
    retains_deleted_revisions: bool
    def read_text(self, path: str, *, strict: bool = False) -> str | None: ...
    def read_all_text(self, path: str) -> list[str]: ...  # every duplicate copy (repair)
    def write_text(self, path: str, content: str) -> None: ...
    def consolidate(self, path: str, content: str, abort_check=...) -> int: ...  # write-before-delete repair
    def delete(self, path: str) -> bool: ...
    def list_names(self, dir_path: str) -> list[str]: ...


class DriveKBStore:
    # Drive keeps prior revisions + a trash on delete, so a deleted file leaves
    # content behind until the owner purges it — out-of-band deletions must
    # surface a manual-purge obligation.
    retains_deleted_revisions = True

    def __init__(self, client: DriveClient, root_folder_id: str):
        if not root_folder_id or root_folder_id == "TBD":
            raise ValueError("kb_store.drive_root_folder_id is not set in twashta.yaml")
        self._client = client
        self._root = root_folder_id

    def read_text(self, path: str, *, strict: bool = False) -> str | None:
        return self._client.read_text_by_path(self._root, path, strict=strict)

    def read_all_text(self, path: str) -> list[str]:
        return self._client.read_all_text_by_path(self._root, path)

    def write_text(self, path: str, content: str) -> None:
        self._client.write_text_by_path(self._root, path, content)

    def consolidate(self, path: str, content: str, abort_check=lambda: None) -> int:
        return self._client.consolidate_by_path(self._root, path, content, abort_check)

    def delete(self, path: str) -> bool:
        return self._client.delete_by_path(self._root, path)

    def list_names(self, dir_path: str) -> list[str]:
        return self._client.list_names_by_path(self._root, dir_path)


class LocalKBStore:
    # A local unlink leaves nothing behind — no revisions, no trash — so there
    # is never a manual-purge obligation.
    retains_deleted_revisions = False

    def __init__(self, root: str | Path):
        self._root = Path(root).expanduser()
        self._root.mkdir(parents=True, exist_ok=True)

    def _p(self, path: str) -> Path:
        p = (self._root / path.strip("/")).resolve()
        if not p.is_relative_to(self._root.resolve()):
            raise ValueError(f"path escapes KB root: {path}")
        return p

    def read_text(self, path: str, *, strict: bool = False) -> str | None:
        # A local path is unique — never diverges — so `strict` is a no-op here.
        p = self._p(path)
        return p.read_text() if p.exists() else None

    def read_all_text(self, path: str) -> list[str]:
        # A local path is unique — never diverges — so there is at most one copy.
        t = self.read_text(path)
        return [t] if t is not None else []

    def write_text(self, path: str, content: str) -> None:
        p = self._p(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)

    def consolidate(self, path: str, content: str, abort_check=lambda: None) -> int:
        # A local path is unique — never diverges — so consolidation is just a
        # write of the merged content; there are no stale duplicate copies to gate.
        self.write_text(path, content)
        return 0

    def delete(self, path: str) -> bool:
        p = self._p(path)
        if p.exists():
            p.unlink()
            return True
        return False

    def list_names(self, dir_path: str) -> list[str]:
        d = self._p(dir_path)
        if not d.is_dir():
            return []
        return sorted(f.name for f in d.iterdir() if f.is_file())
