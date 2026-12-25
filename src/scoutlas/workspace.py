from __future__ import annotations

"""Canonical workspace discovery, selection persistence and safe restore.

This module never chooses a legacy database as the active database.  A legacy
database is inventory-only until the user explicitly requests a restore into
the canonical workspace.  Restore copies data, creates a verified rollback
backup, and leaves the source database and source imports untouched.
"""

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .errors import ContainerError
from .storage import ensure_free_space, open_shared, readonly_uri


RESTORE_CONFIRMATION = "RESTORE_DATABASE"


def default_workspace() -> Path:
    """Return the canonical Windows user-data workspace, or SCOUTLAS_WORKSPACE override.

    When running from a portable installation (e.g. `<install>/app/Scoutlas.exe`
    with a sibling `<install>/data` folder that holds a Scoutlas history), prefer that portable data directory so
    all database, imports, backups, and WebView state stay portable.
    """

    import sys
    env_override = os.environ.get("SCOUTLAS_WORKSPACE")
    if env_override:
        return Path(env_override).expanduser().resolve()

    exe_path = sys.executable or ""
    if getattr(sys, "frozen", False) and exe_path:
        exe_dir = Path(exe_path).resolve().parent
        if (exe_dir / "data").is_dir():
            return (exe_dir / "data").resolve()
        # A folder next to the install folder counts only when it holds a Scoutlas history: "D:\\data" may be anyone's.
        if (exe_dir.parent / "data" / "db" / "history.sqlite").is_file():
            return (exe_dir.parent / "data").resolve()
    # Support running from source inside a portable layout (<root>/source/src/scoutlas/workspace.py -> <root>/data)
    try:
        portable_sibling = Path(__file__).resolve().parents[3] / "data"
        if portable_sibling.is_dir() and (portable_sibling / "db" / "history.sqlite").is_file():
            return portable_sibling.resolve()
    except IndexError:
        pass

    local_app_data = os.environ.get("LOCALAPPDATA")
    root = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"

    return (root / "Scoutlas").resolve()


def default_fc27_save_directory() -> Path:
    """Return the default EA SPORTS FC 27 settings save directory on Windows."""

    local_app_data = os.environ.get("LOCALAPPDATA")
    root = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
    return (root / "EA SPORTS FC 27" / "settings").resolve()


def default_save_directory_for(workspace: Path | str) -> Path:
    """Default save folder for any workspace: always FC 27, the only supported game.

    The workspace name says nothing about the game (portable installs use
    ``data``), so it does not affect the choice. A folder the user picked is
    stored in settings and still takes precedence.
    """

    return default_fc27_save_directory()



def _database_id(path: Path) -> str:
    return hashlib.sha256(str(path.resolve()).casefold().encode("utf-8")).hexdigest()[:16]


def _readonly_connection(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(readonly_uri(path) + "&immutable=1", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def inspect_history_database(path: Path) -> dict[str, Any]:
    """Return a compact, read-only inventory without creating or migrating DBs."""

    resolved = path.expanduser().resolve()
    result: dict[str, Any] = {
        "database_id": _database_id(resolved),
        "path": str(resolved),
        "exists": resolved.is_file(),
        "size_bytes": resolved.stat().st_size if resolved.is_file() else 0,
        "snapshot_count": 0,
        "career_count": 0,
        "branch_count": 0,
        "unassigned_snapshot_count": 0,
        "latest_snapshot_id": None,
        "source_hashes": set(),
        "error": None,
    }
    if not resolved.is_file():
        return result
    try:
        with closing(_readonly_connection(resolved)) as connection:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            if "snapshots" in tables:
                snapshot_columns = {
                    row[1] for row in connection.execute("PRAGMA table_info(snapshots)")
                }
                rows = connection.execute(
                    "SELECT snapshot_id, source_sha256"
                    + (", career_id" if "career_id" in snapshot_columns else "")
                    + " FROM snapshots ORDER BY snapshot_id"
                ).fetchall()
                result["snapshot_count"] = len(rows)
                result["latest_snapshot_id"] = int(rows[-1]["snapshot_id"]) if rows else None
                result["source_hashes"] = {
                    str(row["source_sha256"]) for row in rows if row["source_sha256"]
                }
                if "career_id" in snapshot_columns:
                    result["unassigned_snapshot_count"] = sum(
                        row["career_id"] is None for row in rows
                    )
            if "careers" in tables:
                result["career_count"] = int(
                    connection.execute("SELECT COUNT(*) FROM careers").fetchone()[0]
                )
            if "branches" in tables:
                result["branch_count"] = int(
                    connection.execute("SELECT COUNT(*) FROM branches").fetchone()[0]
                )
    except sqlite3.Error as error:
        result["error"] = str(error)
    return result


def _public_inventory(inventory: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in inventory.items() if key != "source_hashes"}


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _copy_verified(source: Path, destination: Path, expected_hash: str) -> None:
    """Copy one immutable import atomically and verify its source hash."""

    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_file():
        if _sha256_file(destination) != expected_hash:
            raise ContainerError(
                f"Canonical import already exists with a different hash: {destination}"
            )
        return
    ensure_free_space(destination.parent, source.stat().st_size)
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".partial", dir=destination.parent
    )
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        with source.open("rb") as source_handle, temporary.open("wb") as target_handle:
            shutil.copyfileobj(source_handle, target_handle, length=1024 * 1024)
            target_handle.flush()
            os.fsync(target_handle.fileno())
        if _sha256_file(temporary) != expected_hash:
            raise ContainerError(f"Import copy hash verification failed: {source}")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def _sqlite_backup(source: Path, destination: Path) -> None:
    """Create an integrity-checked SQLite backup without modifying the source."""

    destination.parent.mkdir(parents=True, exist_ok=True)
    ensure_free_space(destination.parent, source.stat().st_size)
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".partial", dir=destination.parent
    )
    os.close(fd)
    temporary = Path(temporary_name)
    temporary.unlink(missing_ok=True)
    try:
        source_connection = sqlite3.connect(
            readonly_uri(source), uri=True
        )
        try:
            target_connection = sqlite3.connect(temporary)
            try:
                source_connection.backup(target_connection)
                target_connection.commit()
                check = target_connection.execute("PRAGMA integrity_check").fetchone()
                if not check or check[0] != "ok":
                    raise ContainerError(f"SQLite backup integrity check failed: {source}")
            finally:
                target_connection.close()
        finally:
            source_connection.close()
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


class WorkspaceRegistry:
    """Describe the active workspace and safely restore registered alternatives."""

    def __init__(
        self,
        workspace: Path,
        history_db: Path,
        legacy_databases: Iterable[Path] = (),
    ) -> None:
        self.workspace = workspace.expanduser().resolve()
        self.history_db = history_db.expanduser().resolve()
        seen: set[Path] = {self.history_db}
        alternatives: list[Path] = []
        for candidate in legacy_databases:
            resolved = candidate.expanduser().resolve()
            if resolved not in seen:
                seen.add(resolved)
                alternatives.append(resolved)
        self.legacy_databases = alternatives
        self.settings_path = self.workspace / "settings.json"

    def info(self) -> dict[str, Any]:
        active = inspect_history_database(self.history_db)
        alternatives: list[dict[str, Any]] = []
        for path in self.legacy_databases:
            candidate = inspect_history_database(path)
            if not candidate["exists"]:
                continue
            overlap = len(active["source_hashes"] & candidate["source_hashes"])
            candidate["overlap_snapshot_count"] = overlap
            candidate["different_from_active"] = (
                candidate["source_hashes"] != active["source_hashes"]
            )
            alternatives.append(_public_inventory(candidate))
        meaningful_alternatives = [
            item for item in alternatives if item["snapshot_count"] > 0
        ]
        if meaningful_alternatives and not active["exists"]:
            state = "restore_available_before_initialization"
        elif any(item["different_from_active"] for item in meaningful_alternatives):
            state = "different_database_available"
        elif active["exists"]:
            state = "ready"
        else:
            state = "clean"
        canonical = default_workspace()
        return {
            "status": state,
            "canonical_workspace_path": str(canonical),
            "active_workspace_path": str(self.workspace),
            "active_database_path": str(self.history_db),
            "is_canonical_workspace": self.workspace == canonical,
            "active": _public_inventory(active),
            "alternatives": alternatives,
            "backup_directory": str(self.workspace / "backups"),
            "cache_rebuildable": True,
            "source_saves_read_only": True,
        }

    def has_restore_candidate_before_initialization(self) -> bool:
        info = self.info()
        return (
            not info["active"]["exists"]
            and any(item["snapshot_count"] > 0 for item in info["alternatives"])
        )

    def load_active_scope(self) -> tuple[int, int] | None:
        try:
            payload = json.loads(self.settings_path.read_text(encoding="utf-8"))
            career_id = payload.get("active_career_id")
            branch_id = payload.get("active_branch_id")
            if isinstance(career_id, int) and isinstance(branch_id, int):
                return career_id, branch_id
        except (OSError, json.JSONDecodeError):
            pass
        return None

    def save_active_scope(self, career_id: int | None, branch_id: int | None) -> None:
        if (career_id is None) != (branch_id is None):
            raise ContainerError("career_id and branch_id must be saved together")
        payload = {}
        try:
            payload = json.loads(self.settings_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
        payload["active_career_id"] = career_id
        payload["active_branch_id"] = branch_id
        payload["updated_at"] = datetime.now(timezone.utc).isoformat()
        self._write_settings(payload)

    def load_save_directory(self) -> Path:
        """Return the user-configured FC save directory or profile-aware fallback."""
        try:
            payload = json.loads(self.settings_path.read_text(encoding="utf-8"))
            saved = payload.get("fc26_save_directory") or payload.get("save_directory")
            if saved and isinstance(saved, str):
                path = Path(saved).expanduser().resolve()
                if path.is_dir():
                    return path
        except (OSError, json.JSONDecodeError):
            pass
        return default_save_directory_for(self.workspace)

    def save_save_directory(self, directory: Path) -> None:
        """Persist user-configured FC 26 save directory atomically in settings.json."""
        resolved = directory.expanduser().resolve()
        payload = {}
        try:
            payload = json.loads(self.settings_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
        payload["fc26_save_directory"] = str(resolved)
        payload["updated_at"] = datetime.now(timezone.utc).isoformat()
        self._write_settings(payload)

    def _write_settings(self, payload: dict[str, Any]) -> None:
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary_name = tempfile.mkstemp(
            prefix=f".{self.settings_path.name}.",
            suffix=".partial",
            dir=self.settings_path.parent,
        )
        os.close(fd)
        temporary = Path(temporary_name)
        try:
            with temporary.open("w", encoding="utf-8") as handle:
                handle.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.settings_path)
        finally:
            temporary.unlink(missing_ok=True)

    def restore(self, database_id: str, confirmation: str) -> dict[str, Any]:

        """Restore a registered DB into canonical storage with rollback backup."""

        if confirmation != RESTORE_CONFIRMATION:
            raise ContainerError("Explicit restore confirmation is required")
        candidates = {
            _database_id(path): path for path in self.legacy_databases if path.is_file()
        }
        source = candidates.get(database_id)
        if source is None:
            raise ContainerError("The requested restore database is not registered")
        if self.workspace != default_workspace():
            raise ContainerError("Database restore is allowed only into the canonical workspace")

        source_inventory = inspect_history_database(source)
        if source_inventory["error"] or source_inventory["snapshot_count"] <= 0:
            raise ContainerError("The restore database has no readable snapshots")

        self.history_db.parent.mkdir(parents=True, exist_ok=True)
        imports_directory = self.workspace / "imports"
        fd, staged_name = tempfile.mkstemp(
            prefix=".history.restore.", suffix=".sqlite.partial", dir=self.history_db.parent
        )
        os.close(fd)
        staged = Path(staged_name)
        staged.unlink(missing_ok=True)
        copied_imports = 0
        backup_path: Path | None = None
        try:
            _sqlite_backup(source, staged)
            connection = sqlite3.connect(staged)
            connection.row_factory = sqlite3.Row
            try:
                rows = connection.execute(
                    "SELECT snapshot_id, source_sha256, snapshot_path FROM snapshots ORDER BY snapshot_id"
                ).fetchall()
                for row in rows:
                    source_import = Path(str(row["snapshot_path"])).expanduser().resolve()
                    target_import = imports_directory / source_import.name
                    if not source_import.is_file():
                        if not target_import.is_file():
                            raise ContainerError(
                                f"Snapshot {row['snapshot_id']} import copy is missing: {source_import}"
                            )
                        if _sha256_file(target_import) != str(row["source_sha256"]):
                            raise ContainerError(
                                f"Snapshot {row['snapshot_id']} canonical import hash does not match"
                            )
                    else:
                        existed = target_import.is_file()
                        _copy_verified(source_import, target_import, str(row["source_sha256"]))
                        copied_imports += 0 if existed else 1
                    connection.execute(
                        "UPDATE snapshots SET snapshot_path = ? WHERE snapshot_id = ?",
                        (str(target_import.resolve()), int(row["snapshot_id"])),
                    )
                connection.commit()
                check = connection.execute("PRAGMA integrity_check").fetchone()
                if not check or check[0] != "ok":
                    raise ContainerError("Restored SQLite database failed integrity_check")
            finally:
                connection.close()

            if self.history_db.is_file():
                stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
                backup_path = self.workspace / "backups" / f"history-{stamp}-pre-restore.sqlite"
                if backup_path.exists():
                    backup_path = backup_path.with_name(
                        f"{backup_path.stem}-{os.getpid()}{backup_path.suffix}"
                    )
                _sqlite_backup(self.history_db, backup_path)
            staged.replace(self.history_db)
            self.save_active_scope(None, None)
        finally:
            staged.unlink(missing_ok=True)

        return {
            "status": "restored",
            "source_database_path": str(source),
            "active_database_path": str(self.history_db),
            "backup_path": str(backup_path) if backup_path else None,
            "copied_import_count": copied_imports,
            "source_preserved": True,
            "workspace": self.info(),
        }
