"""Protection for the user's saves and disk.

- EA saves are opened read-only and with full sharing, so the game can still replace them.
- Every large write checks the free space first.
- Only files Scoutlas created itself, inside its own workspace, are ever removed.
"""
from __future__ import annotations

import errno
import gzip
import logging
import os
import shutil
import sqlite3
import tempfile
import time
from contextlib import closing
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import quote

from .errors import ContainerError

MB = 1024 * 1024
SAFETY_RESERVE = 300 * MB
# One full snapshot adds roughly 150 MB of rows; the rollback journal needs room as well.
FULL_IMPORT_SPACE = 500 * MB
MINI_UPDATE_SPACE = 100 * MB
# Interrupted writes are only cleaned once no running import can still own them.
LEFTOVER_AGE_SECONDS = 60 * 60
VIEW_CACHES_KEPT = 6
ROLLING_BACKUP = "history-latest.sqlite.gz"
ROLLING_BACKUP_AGE_SECONDS = 7 * 24 * 60 * 60

DISK_FULL_MESSAGE = (
    "Not enough free disk space. Free up some space on the Scoutlas drive and try again. Your saves were not changed."
)
WORKSPACE_IN_SAVE_FOLDER_MESSAGE = "Scoutlas cannot keep its data in the game's save folder. Choose another folder."

_LOG = logging.getLogger("scoutlas.desktop")


class DiskSpaceError(ContainerError):
    """There is not enough room to finish the write safely."""


# --- reading saves ---------------------------------------------------------------------------------------------------

def open_shared(path: Path | str) -> BinaryIO:
    """Open a file for reading without stopping the game from removing it.

    Python's own ``open`` does not share delete access on Windows. Overwriting an open file stays impossible there,
    so saves are read with ``read_shared``, which holds the file only for one short read.
    """
    if os.name != "nt":
        return open(path, "rb")
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel32.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    generic_read, share_all, open_existing, sequential_scan = 0x80000000, 0x1 | 0x2 | 0x4, 3, 0x08000000
    handle = create(str(path), generic_read, share_all, None, open_existing, sequential_scan, None)
    if handle is None or handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        kernel32.CloseHandle(wintypes.HANDLE(handle))
        raise
    return os.fdopen(descriptor, "rb")


def read_shared(path: Path | str) -> bytes:
    with open_shared(path) as handle:
        return handle.read()


def readonly_uri(path: Path | str) -> str:
    """SQLite read-only URI that also works for folders whose name contains #, ? or %."""
    return f"file:{quote(Path(path).as_posix(), safe='/:')}?mode=ro"


# --- free space ------------------------------------------------------------------------------------------------------

def _existing_parent(path: Path) -> Path:
    path = path.expanduser().resolve()
    while not path.exists() and path.parent != path:
        path = path.parent
    return path


def free_bytes(path: Path) -> int | None:
    try:
        return shutil.disk_usage(_existing_parent(path)).free
    except OSError:
        return None


def ensure_free_space(directory: Path, needed: int, reserve: int = SAFETY_RESERVE) -> None:
    """Refuse a write that would fill the drive. An unreadable drive is left to the write itself to report."""
    free = free_bytes(directory)
    if free is not None and free < needed + reserve:
        raise DiskSpaceError(DISK_FULL_MESSAGE)


def is_disk_full(error: BaseException) -> bool:
    if isinstance(error, DiskSpaceError):
        return True
    if isinstance(error, sqlite3.Error):
        return "disk is full" in str(error).lower()
    return isinstance(error, OSError) and (
        error.errno == errno.ENOSPC or getattr(error, "winerror", None) in (39, 112)
    )


def error_text(error: BaseException | str) -> str:
    return DISK_FULL_MESSAGE if isinstance(error, BaseException) and is_disk_full(error) else str(error)


# --- workspace location ----------------------------------------------------------------------------------------------

def _is_inside(path: Path, folder: Path) -> bool:
    return path == folder or folder in path.parents


def assert_workspace_outside_saves(workspace: Path) -> None:
    """The workspace holds files Scoutlas writes and removes, so it must never overlap EA's save folder."""
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return
    workspace = workspace.expanduser().resolve()
    for game in ("EA SPORTS FC 27", "EA SPORTS FC 26"):
        if _is_inside(workspace, (Path(local) / game).resolve()):
            raise ContainerError(WORKSPACE_IN_SAVE_FOLDER_MESSAGE)


def is_import_copy(path: Path | str, workspace: Path) -> bool:
    """True only for a Scoutlas save copy directly inside ``<workspace>/imports``."""
    try:
        resolved = Path(path).expanduser().resolve()
    except (OSError, ValueError):
        return False
    return resolved.parent == (workspace.expanduser().resolve() / "imports") and resolved.name.endswith(".snapshot")


# --- cleaning Scoutlas's own files -----------------------------------------------------------------------------------

_LEFTOVER_PATTERNS = {
    "imports": (".scoutlas-*.partial", ".*.snapshot.*.partial"),
    "db": (".history.*.partial", ".history.*.partial-journal"),
    "backups": ("*.tmp", "*.tmp-journal", ".history*.partial", ".history*.partial-journal"),
    "cache": ("*.tmp", ".*.partial"),
    "reports": (".*.partial",),
    "save-facts": ("*.tmp",),
}


def _unlink(path: Path) -> int:
    try:
        size = path.stat().st_size
        path.unlink()
        return size
    except OSError:
        return 0


def remove_leftovers(workspace: Path, *, older_than: float = LEFTOVER_AGE_SECONDS) -> int:
    """Remove half-written temporary files that a crash or power cut left behind. Returns the bytes freed."""
    limit = time.time() - older_than
    freed = 0
    for folder, patterns in _LEFTOVER_PATTERNS.items():
        root = workspace / folder
        if not root.is_dir():
            continue
        for path in {match for pattern in patterns for match in root.glob(pattern)}:
            try:
                if path.is_file() and path.stat().st_mtime < limit:
                    freed += _unlink(path)
            except OSError:
                continue
    return freed


def prune_view_caches(cache_dir: Path, keep: int = VIEW_CACHES_KEPT) -> int:
    """Keep the newest prepared views. Older ones are rebuilt from the database when they are needed again."""
    freed = 0
    for prefix in ("bootstrap-", "player-catalog-"):
        groups: dict[str, list[tuple[float, Path]]] = {}
        for path in cache_dir.glob(f"{prefix}*.json*"):
            if path.suffix in (".tmp", ".partial"):     # being written right now
                continue
            try:
                groups.setdefault(path.name.split(".")[0], []).append((path.stat().st_mtime, path))
            except OSError:
                continue
        newest_first = sorted(groups.values(), key=lambda files: max(item[0] for item in files), reverse=True)
        freed += sum(_unlink(path) for files in newest_first[keep:] for _, path in files)
    return freed


def _tables(connection: sqlite3.Connection) -> set[str]:
    return {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _key(path: Path | str) -> str:
    return os.path.normcase(str(Path(path).expanduser().resolve()))


def referenced_copies(connection: sqlite3.Connection) -> set[str]:
    tables = _tables(connection)
    paths: set[str] = set()
    if "snapshots" in tables:
        paths.update(_key(row[0]) for row in connection.execute("SELECT snapshot_path FROM snapshots") if row[0])
    if "mini_updates" in tables:
        paths.update(_key(row[0]) for row in connection.execute("SELECT source_path FROM mini_updates") if row[0])
    return paths


def discard_unreferenced_copy(connection: sqlite3.Connection, workspace: Path, path: Path | str) -> bool:
    """Remove the copy of an import that did not reach the database."""
    if not is_import_copy(path, workspace) or _key(path) in referenced_copies(connection):
        return False
    return _unlink(Path(path)) > 0


def superseded_mini_copies(connection: sqlite3.Connection) -> list[tuple[Path, str]]:
    """Copies of Mini Update saves that a newer Mini Update on the same snapshot has replaced.

    Full snapshots and the newest Mini Update of every snapshot stay: later updates and club names read them.
    """
    if not {"mini_updates", "snapshots"} <= _tables(connection):
        return []
    kept = {_key(row[0]) for row in connection.execute("SELECT snapshot_path FROM snapshots") if row[0]}
    rows = connection.execute(
        "SELECT previous_snapshot_id, source_path, source_sha256, CASE WHEN patch_date IS NULL THEN 'UNDATED' ELSE status END "
        "FROM mini_updates "
        "ORDER BY previous_snapshot_id, patch_date DESC, mini_update_id DESC").fetchall()
    newest_seen: set[Any] = set()
    candidates: dict[str, tuple[Path, str]] = {}
    for snapshot_id, path, sha, status in rows:
        if not path or not sha:
            continue
        if status != "APPLIED" or snapshot_id not in newest_seen:
            kept.add(_key(path))
            if status == "APPLIED":
                newest_seen.add(snapshot_id)
            continue
        candidates[_key(path)] = (Path(path), str(sha))
    return [item for key, item in candidates.items() if key not in kept]


def _folder_bytes(path: Path) -> int:
    total = 0
    for root, _, names in os.walk(path):
        for name in names:
            try:
                total += (Path(root) / name).stat().st_size
            except OSError:
                continue
    return total


def _reusable_bytes(connection: sqlite3.Connection) -> int:
    return (int(connection.execute("PRAGMA freelist_count").fetchone()[0])
            * int(connection.execute("PRAGMA page_size").fetchone()[0]))


def cleanable_copies(connection: sqlite3.Connection, workspace: Path) -> list[tuple[Path, str | None]]:
    items: list[tuple[Path, str | None]] = [
        (path, sha) for path, sha in superseded_mini_copies(connection)
        if is_import_copy(path, workspace) and path.is_file()
    ]
    referenced = referenced_copies(connection)
    limit = time.time() - LEFTOVER_AGE_SECONDS
    imports = workspace / "imports"
    if imports.is_dir():
        for path in imports.glob("*.snapshot"):
            try:
                if _key(path) not in referenced and path.stat().st_mtime < limit:
                    items.append((path, None))
            except OSError:
                continue
    return items


def usage(connection: sqlite3.Connection, workspace: Path, history_db: Path) -> dict[str, Any]:
    copies = cleanable_copies(connection, workspace)
    reusable = _reusable_bytes(connection)
    sizes = {
        "database": _folder_bytes(history_db.parent),
        "save_copies": _folder_bytes(workspace / "imports"),
        "backups": _folder_bytes(workspace / "backups"),
        "cache": sum(_folder_bytes(workspace / name) for name in ("cache", "reports", "assets", "save-facts")),
    }
    copy_bytes = 0
    for path, _ in copies:
        try:
            copy_bytes += path.stat().st_size
        except OSError:
            continue
    return {
        **sizes, "total": sum(sizes.values()), "free": free_bytes(workspace), "folder": str(workspace),
        "cleanable": {"files": len(copies), "bytes": copy_bytes, "database_bytes": reusable},
    }


def compact_database(history_db: Path) -> int:
    """Return freed database pages to the drive. Skipped when there is little to gain or no room for the rewrite."""
    with closing(sqlite3.connect(history_db, timeout=30)) as connection:
        if _reusable_bytes(connection) < 50 * MB:
            return 0
        before = history_db.stat().st_size
        ensure_free_space(history_db.parent, before * 2)
        ensure_free_space(Path(tempfile.gettempdir()), before)   # SQLite writes the new file there first
        connection.execute("VACUUM")
    return max(0, before - history_db.stat().st_size)


# --- rolling backup --------------------------------------------------------------------------------------------------

def refresh_rolling_backup(history_db: Path, workspace: Path) -> bool:
    """Keep one compressed, verified copy of the history database that is at most about a week old."""
    target = workspace / "backups" / ROLLING_BACKUP
    try:
        if not history_db.is_file():
            return False
        if target.is_file() and time.time() - target.stat().st_mtime < ROLLING_BACKUP_AGE_SECONDS:
            return False
        ensure_free_space(target.parent, int(history_db.stat().st_size * 1.3))
        target.parent.mkdir(parents=True, exist_ok=True)
        raw, packed = target.with_name("history-latest.sqlite.tmp"), target.with_name("history-latest.gz.tmp")
        raw.unlink(missing_ok=True)
        try:
            with closing(sqlite3.connect(history_db, timeout=30)) as source, closing(sqlite3.connect(raw)) as copy:
                # Small steps release the read lock in between, so an update started meanwhile is not blocked.
                source.backup(copy, pages=4096, sleep=0.005)
                if copy.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ContainerError("Backup verification failed.")
            with raw.open("rb") as plain, gzip.open(packed, "wb", compresslevel=1) as compressed:
                shutil.copyfileobj(plain, compressed, length=MB)
            packed.replace(target)
        finally:
            raw.unlink(missing_ok=True)
            packed.unlink(missing_ok=True)
        return True
    except (OSError, sqlite3.Error, ContainerError) as error:
        _LOG.warning("Rolling backup was not refreshed: %s", type(error).__name__)
        return False
