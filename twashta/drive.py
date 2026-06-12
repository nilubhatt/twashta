"""Google Drive access — service-account, least-privilege.

The service account is shared read-only into external source folders and has
write access only to the twashta-kb/ folder. Listing returns the fields the
two-tier idempotency check needs (headRevisionId/version, md5Checksum) so an
unchanged corpus costs one listing and nothing else.
"""

from __future__ import annotations

import hashlib
import io
import os
from dataclasses import dataclass
from pathlib import Path

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseDownload, MediaIoBaseUpload

from . import embedded

FOLDER_MIME = "application/vnd.google-apps.folder"

# The OAuth scope is `drive` because the same service account must WRITE the
# twashta-kb/ folder; Google offers no per-folder scopes. The real enforcement
# boundary is SHARING, per the least-privilege design (docs/design.md §15):
# external source folders are shared to this account as Viewer (read-only —
# writes are denied by Drive regardless of scope), and only twashta-kb/ is
# shared as Editor. Compromise of this credential is bounded by what the
# folders' owners shared, not by the scope string.
SCOPES = ["https://www.googleapis.com/auth/drive"]

GOOGLE_NATIVE_EXPORTS = {
    "application/vnd.google-apps.document": "text/plain",
    "application/vnd.google-apps.presentation": "text/plain",
    "application/vnd.google-apps.spreadsheet": "text/csv",
}
TEXTUAL_MIME_PREFIXES = ("text/",)
TEXTUAL_MIMES = {"application/json", "application/xml"}

LIST_FIELDS = (
    "nextPageToken, files(id, name, mimeType, createdTime, modifiedTime, "
    "headRevisionId, version, md5Checksum, parents, trashed)"
)


@dataclass(frozen=True)
class DriveFile:
    id: str
    name: str
    mime_type: str
    created_time: str
    modified_time: str
    head_revision_id: str
    version: str
    md5_checksum: str
    folder_path: str = ""  # path under the source root, e.g. "Transcripts/Q2"

    @property
    def source_doc_id(self) -> str:
        return f"drive://{self.id}"

    @property
    def revision_id(self) -> str:
        """The cheap-guard revision: headRevisionId for binaries, version for
        Google-native files (which expose no headRevisionId)."""
        return self.head_revision_id or f"v{self.version}"

    @property
    def is_google_native(self) -> bool:
        return self.mime_type.startswith("application/vnd.google-apps.")


class DriveClient:
    def __init__(self, service_account_path: str | None = None):
        path = Path(
            service_account_path
            or os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "~/.twashta/drive-service-account.json")
        ).expanduser()
        if not path.exists():
            raise FileNotFoundError(
                f"Drive service account JSON not found at {path} — "
                "set GOOGLE_SERVICE_ACCOUNT_JSON in .env"
            )
        creds = service_account.Credentials.from_service_account_file(str(path), scopes=SCOPES)
        self._svc = build("drive", "v3", credentials=creds, cache_discovery=False)

    # ---- listing ----
    def list_folder(self, folder_id: str, *, recursive: bool = True) -> list[DriveFile]:
        files: list[DriveFile] = []
        folders: list[tuple[str, str]] = [(folder_id, "")]  # (id, path under root)
        seen: set[str] = set()
        while folders:
            fid, path = folders.pop()
            if fid in seen:
                continue
            seen.add(fid)
            page_token = None
            while True:
                resp = self._svc.files().list(
                    q=f"'{fid}' in parents and trashed = false",
                    fields=LIST_FIELDS,
                    pageSize=1000,
                    pageToken=page_token,
                ).execute()
                for f in resp.get("files", []):
                    if f["mimeType"] == "application/vnd.google-apps.folder":
                        if recursive:
                            sub = f"{path}/{f.get('name', '')}".strip("/")
                            folders.append((f["id"], sub))
                        continue
                    files.append(DriveFile(
                        id=f["id"],
                        name=f.get("name", ""),
                        mime_type=f.get("mimeType", ""),
                        created_time=f.get("createdTime", ""),
                        modified_time=f.get("modifiedTime", ""),
                        head_revision_id=f.get("headRevisionId", ""),
                        version=str(f.get("version", "")),
                        md5_checksum=f.get("md5Checksum", ""),
                        folder_path=path,
                    ))
                page_token = resp.get("nextPageToken")
                if not page_token:
                    break
        return files

    # ---- content ----
    def fetch_content(self, f: DriveFile) -> tuple[str | None, bytes | None]:
        """(normalized_text, raw_bytes) for a file — one download, reused for
        both text extraction and embedded-metadata reads. text is None when
        the type isn't extractable (reported upstream, never silently dropped);
        bytes is None for Google-native files (no binary original exists)."""
        if f.is_google_native:
            export_mime = GOOGLE_NATIVE_EXPORTS.get(f.mime_type)
            if not export_mime:
                return None, None
            data = self._svc.files().export(fileId=f.id, mimeType=export_mime).execute()
            text = data.decode("utf-8", errors="replace") if isinstance(data, bytes) else str(data)
            return text, None
        raw = self.download_bytes(f.id)
        if f.mime_type in TEXTUAL_MIMES or f.mime_type.startswith(TEXTUAL_MIME_PREFIXES):
            return raw.decode("utf-8", errors="replace"), raw
        return embedded.extract_text(raw, f.mime_type), raw

    def export_text(self, f: DriveFile) -> str | None:
        return self.fetch_content(f)[0]

    def download_bytes(self, file_id: str) -> bytes:
        request = self._svc.files().get_media(fileId=file_id)
        buf = io.BytesIO()
        downloader = MediaIoBaseDownload(buf, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()
        return buf.getvalue()

    def content_hash(self, f: DriveFile, exported_text: str | None) -> str:
        """Binary files: Drive's md5. Google-native: hash of exported text."""
        if f.md5_checksum:
            return f"md5:{f.md5_checksum}"
        if exported_text is None:
            raise ValueError(f"no checksum and no exported text for {f.source_doc_id}")
        return "sha256:" + hashlib.sha256(exported_text.encode("utf-8", errors="replace")).hexdigest()

    # ---- KB-folder access (twashta-kb/ only, by sharing scope) ----
    #
    # Drive permits duplicate names AND duplicate folders, so a lock-free
    # first-time capture race can create shadow copies of an intake directory.
    # To keep erasure complete, list/delete ALL span every duplicate parent
    # (_resolve_dirs). Duplicate copies fall into two classes:
    #   - content-addressed (snippets `_raw/snippets/<hash>`, chunks) — the path
    #     IS the content, so duplicates are byte-identical; any copy reads fine.
    #   - MUTABLE (`_manifest/processed_docs.json`, and `_raw/transcripts/<meeting>`
    #     since transcripts are now keyed on meeting_id and overwritten on a Fathom
    #     correction) — duplicates CAN diverge under a concurrent lock-free write.
    # read_text handles both: a STRICT read (the manifest) FAILS CLOSED on
    # divergence so `kb repair-manifest` can union-reconcile (divergence there =
    # lost tombstones); a lenient read (everything else, incl. transcripts) returns
    # the WRITE-CONVERGENT (min-folder) copy — the same copy the next write
    # targets — so a benign transcript divergence resolves deterministically
    # instead of bricking sync. A forget still spans all copies (delete), so a
    # divergent shadow copy is never stranded past erasure.
    #
    # Every Google Drive API call funnels through the leaf primitives below
    # (_list_children / _create_folder / _create_file / _update_file /
    # _delete_one / download_bytes); the duplicate-folder traversal is built on
    # those, so it is unit-testable against an in-memory fake (test_drive_kb).

    def _list_children(self, parent_id: str, name: str | None = None) -> list[dict]:
        """Non-trashed children as {id, name, mime}. The single list primitive.
        When `name` is given the filter is pushed SERVER-SIDE (`name = '...'`) so
        a targeted lookup stays O(1) on its result set — without it, resolving a
        path under a directory holding thousands of files would refetch them all
        per component (O(N²) on the sync hot path). `name = None` lists the whole
        directory (for listing). The in-memory fake applies the same name filter,
        so the single surface stays fully testable."""
        q = f"'{parent_id}' in parents and trashed = false"
        if name is not None:
            q += f" and name = '{name.replace(chr(92), chr(92) * 2).replace(chr(39), chr(92) + chr(39))}'"
        out: list[dict] = []
        page_token = None
        while True:
            resp = self._svc.files().list(
                q=q,
                fields="nextPageToken, files(id, name, mimeType)",
                pageSize=1000,
                pageToken=page_token,
            ).execute()
            out.extend({"id": f["id"], "name": f["name"], "mime": f["mimeType"]}
                       for f in resp.get("files", []))
            page_token = resp.get("nextPageToken")
            if not page_token:
                break
        return out

    def _create_folder(self, parent_id: str, name: str) -> str:
        return self._svc.files().create(
            body={"name": name, "mimeType": FOLDER_MIME, "parents": [parent_id]},
            fields="id",
        ).execute()["id"]

    def _create_file(self, parent_id: str, name: str, content: str) -> str:
        media = MediaIoBaseUpload(io.BytesIO(content.encode("utf-8")), mimetype="text/plain")
        return self._svc.files().create(
            body={"name": name, "parents": [parent_id]}, media_body=media, fields="id",
        ).execute()["id"]

    def _update_file(self, file_id: str, content: str) -> None:
        media = MediaIoBaseUpload(io.BytesIO(content.encode("utf-8")), mimetype="text/plain")
        self._svc.files().update(fileId=file_id, media_body=media).execute()

    def _delete_one(self, file_id: str) -> None:
        """Delete, treating an already-gone file as success — the lock-free
        capture path can race a concurrent delete (duplicate collapse / forget)."""
        try:
            self._svc.files().delete(fileId=file_id).execute()
        except HttpError as e:
            if getattr(e, "resp", None) is None or e.resp.status != 404:
                raise

    # ---- name/path resolution (built on _list_children) ----
    def _find_files(self, parent_id: str, name: str) -> list[str]:
        """Non-folder child ids with this name. Excludes folders so a read/delete
        of `dir/x` never downloads or targets a FOLDER that happens to be named
        `x` (a stray would otherwise crash download_bytes)."""
        return [c["id"] for c in self._list_children(parent_id, name)
                if c["mime"] != FOLDER_MIME]

    def _find_child_folders(self, parent_id: str, name: str) -> list[str]:
        return [c["id"] for c in self._list_children(parent_id, name)
                if c["mime"] == FOLDER_MIME]

    def _resolve_dirs(self, root_id: str, parts: list[str]) -> list[str]:
        """ALL leaf folder ids matching this directory path — Drive allows
        duplicate folders, so a path can resolve to several subtrees, and
        deletion/listing/read must visit every one or forgotten raw text hides in
        a shadow directory."""
        current = [root_id]
        for part in parts:
            nxt: list[str] = []
            for parent in current:
                nxt.extend(self._find_child_folders(parent, part))
            if not nxt:
                return []
            current = nxt
        return current

    def _ensure_folders(self, root_id: str, folder_parts: list[str]) -> str:
        current = root_id
        for part in folder_parts:
            folders = self._find_child_folders(current, part)
            # min(id) → concurrent writers converge on one folder for future
            # writes even if a duplicate exists; deletes span all dups regardless.
            current = min(folders) if folders else self._create_folder(current, part)
        return current

    def _resolve_min_dir(self, root_id: str, parts: list[str]) -> str | None:
        """The leaf folder reached by taking min(id) at each level — the SAME
        choice _ensure_folders makes, so it is the WRITE TARGET. Read-only (no
        create); None if the path doesn't exist. A lenient read prefers this copy
        so reads track writes when duplicate folders exist."""
        current = root_id
        for part in parts:
            folders = self._find_child_folders(current, part)
            if not folders:
                return None
            current = min(folders)
        return current

    # ---- KB-store API (path-based; every op handles duplicate folders) ----
    def read_all_text_by_path(self, root_folder_id: str, path: str) -> list[str]:
        """EVERY duplicate copy's content across all shadow parents (deduped by
        file id). The repair path uses this to reconcile divergent manifests;
        read_text_by_path layers the fail-closed divergence check on top."""
        parts = path.strip("/").split("/")
        dir_parts, leaf = parts[:-1], parts[-1]
        parents = (self._resolve_dirs(root_folder_id, dir_parts)
                   if dir_parts else [root_folder_id])
        contents: list[str] = []
        seen_ids: set[str] = set()
        for parent in parents:
            for fid in self._find_files(parent, leaf):
                if fid in seen_ids:
                    continue
                seen_ids.add(fid)
                contents.append(self.download_bytes(fid).decode("utf-8", errors="replace"))
        return contents

    def read_text_by_path(self, root_folder_id: str, path: str,
                          strict: bool = False) -> str | None:
        # STRICT (the manifest): FAIL CLOSED on divergence — duplicate
        # `_manifest/` copies hold different ledgers, and silently picking one
        # would drop the other's tombstones and resurrect forgotten content, so
        # we raise and let `kb repair-manifest` union-reconcile.
        if strict:
            contents = self.read_all_text_by_path(root_folder_id, path)
            if len({*contents}) > 1:
                from .kbstore import KBDivergenceError
                raise KBDivergenceError(path, len(contents))
            return contents[0] if contents else None
        # LENIENT (everything else): return the WRITE-CONVERGENT (min-folder)
        # copy, falling back to spanning shadow folders. Content-addressed
        # duplicates are byte-identical so this is immaterial; for a MUTABLE
        # transcript a benign concurrent-pull divergence resolves to the same copy
        # the next write targets, rather than bricking sync — and forget still
        # spans every copy on delete, so a shadow copy is never stranded.
        parts = path.strip("/").split("/")
        dir_parts, leaf = parts[:-1], parts[-1]
        ordered: list[str] = []
        primary = self._resolve_min_dir(root_folder_id, dir_parts)
        if primary is not None:
            ordered.append(primary)
        for p in (self._resolve_dirs(root_folder_id, dir_parts) if dir_parts
                  else [root_folder_id]):
            if p not in ordered:
                ordered.append(p)
        for parent in ordered:
            ids = self._find_files(parent, leaf)
            if ids:
                return self.download_bytes(ids[0]).decode("utf-8", errors="replace")
        return None

    def write_text_by_path(self, root_folder_id: str, path: str, content: str) -> str:
        parts = path.strip("/").split("/")
        parent = self._ensure_folders(root_folder_id, parts[:-1])
        existing = self._find_files(parent, parts[-1])
        if existing:
            # Write `content` to the surviving copy and drop the rest. For a
            # content-addressed file the duplicates are byte-identical; for a
            # MUTABLE transcript this is latest-write-wins (the new content
            # becomes the survivor) — the correct collapse for a corrected pull,
            # not an arbitrary pick, since we overwrite before deleting.
            self._update_file(existing[0], content)
            for dup in existing[1:]:
                self._delete_one(dup)
            return existing[0]
        return self._create_file(parent, parts[-1], content)

    def list_names_by_path(self, root_folder_id: str, dir_path: str) -> list[str]:
        parts = [p for p in dir_path.strip("/").split("/") if p]
        dirs = self._resolve_dirs(root_folder_id, parts) if parts else [root_folder_id]
        # Span every duplicate copy of the directory; dedup names (one entry
        # suffices since delete_by_path spans every duplicate parent).
        names = [c["name"] for fid in dirs for c in self._list_children(fid)
                 if c["mime"] != FOLDER_MIME]
        return sorted(set(names))

    def delete_by_path(self, root_folder_id: str, path: str) -> bool:
        parts = path.strip("/").split("/")
        parents = (self._resolve_dirs(root_folder_id, parts[:-1])
                   if len(parts) > 1 else [root_folder_id])
        deleted = False
        for parent in parents:
            for fid in self._find_files(parent, parts[-1]):
                self._delete_one(fid)
                deleted = True
        return deleted

    def consolidate_by_path(self, root_folder_id: str, path: str, content: str,
                            abort_check=lambda: None) -> int:
        """WRITE-BEFORE-DELETE consolidation of a divergent file into one copy.
        Writes `content` to the canonical (min-folder) copy FIRST — durably — and
        only then deletes every OTHER duplicate copy. This ordering is the whole
        point for the mutable manifest: a delete-all-then-write would leave a
        crash window with NO live copy, and a missing manifest reads as empty,
        dropping tombstones and resurrecting forgotten content. Returns the count
        of stale copies removed. A crash after the write but before/among the
        deletes leaves the canonical copy durable plus some stale duplicates —
        still divergent, so repair is simply re-run; no window without a copy.

        `abort_check` is called before each stale-copy delete so a lost sync lease
        stops the cleanup (the deletes run inside the locked critical section). The
        canonical is already durable by then, so aborting just defers convergence
        to the next repair — never corrupts."""
        parts = path.strip("/").split("/")
        dir_parts, leaf = parts[:-1], parts[-1]
        canonical = self.write_text_by_path(root_folder_id, path, content)
        parents = (self._resolve_dirs(root_folder_id, dir_parts)
                   if dir_parts else [root_folder_id])
        removed = 0
        for parent in parents:
            for fid in self._find_files(parent, leaf):
                if fid != canonical:  # keep exactly the copy we just wrote
                    abort_check()
                    self._delete_one(fid)
                    removed += 1
        return removed
