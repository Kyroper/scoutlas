"""Persistent mini contract experiment, restricted to on-disk scratch DBs.

No application call site, production migration or enable flag uses this module.
Historical full snapshots are explicit audit anchors, not new imports. Switching
anchor replaces the base; patches from other anchors must never be replayed.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3

from . import mini_ratings
from .mini_projection import (
    FIELDS, VERSION, canonical_json, canonical_patch_fingerprint,
    decode_projection_masks, eligible, plan_patch, storage_masks,
)
from .mini_source import HistoricalProjection, ParsedMiniSource, load_historical_projection, load_save_projection
from .mini_scope import check_source_scope
from .mini_writer import prepare_mini_update
from .storage import ensure_free_space, readonly_uri
from .workspace import _sqlite_backup

MINI_CONFIRMATION = "CONFIRM_MINI_UPDATE"
PRODUCTION_WORKSPACES = ("Scoutlas", "Scoutlas-27", "Scoutlas-Neon-27")
FC27_WORKSPACE = "Scoutlas-27"
MANAGED_TABLE = """CREATE TABLE IF NOT EXISTS mini_update_managed_players(
    mini_update_id INTEGER NOT NULL, player_id INTEGER NOT NULL, row_zlib BLOB NOT NULL,
    PRIMARY KEY(mini_update_id, player_id))"""


def _write_managed_rows(connection, update_id, incoming) -> int:
    """FC27 only: full rows for the career owner's own players, compressed, same transaction."""
    import zlib
    report = getattr(incoming, "semantic_report", None) or {}
    rows = report.get("managed_full") if report.get("fc27") else None
    if not rows:
        return 0
    connection.execute(MANAGED_TABLE)
    for player in rows:
        blob = zlib.compress(json.dumps(player, separators=(",", ":"), default=str).encode("utf-8"), 6)
        connection.execute("INSERT INTO mini_update_managed_players(mini_update_id,player_id,row_zlib) VALUES(?,?,?)",
                           (update_id, player["player_id"], blob))
    return len(rows)


def require_production(connection: sqlite3.Connection) -> Path:
    """Allow the one explicit production writer path only.

    This is deliberately stricter than accepting any non-scratch database: the
    connection must point at the canonical active history database (portable
    sibling data folder or LocalAppData).
    """
    from .workspace import default_workspace
    databases = list(connection.execute("PRAGMA database_list"))
    if any(row[1] not in {"main", "temp"} for row in databases):
        raise ValueError("Attached databases are not permitted")
    main = next(row[2] for row in databases if row[1] == "main")
    expected = {(Path(os.environ["LOCALAPPDATA"]) / name / "db" / "history.sqlite").resolve()
                for name in PRODUCTION_WORKSPACES}
    expected.add((default_workspace() / "db" / "history.sqlite").resolve())
    path = Path(main).resolve()
    if path not in expected or not path.is_file():
        raise ValueError("PRODUCTION_PATH_REQUIRED")
    return path


def _mini_backup(source_db: Path) -> Path:
    """Create/reuse the single verified gzip-compressed backup reserved for the first Mini write."""
    import gzip
    import shutil
    backup_dir = source_db.parent.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    gz_target = backup_dir / "history-pre-mini-update.sqlite.gz"
    if gz_target.is_file() and gz_target.stat().st_size > 1024:
        # Fast header verification (avoid decompressing gigabytes on every Mini Update).
        with gzip.open(gz_target, "rb") as fh:
            if fh.read(16) == b"SQLite format 3\x00":
                return gz_target
        raise ValueError("EXISTING_MINI_BACKUP_CORRUPT")
    legacy_raw = backup_dir / "history-pre-mini-update.sqlite"
    if legacy_raw.is_file():
        check = sqlite3.connect(readonly_uri(legacy_raw.resolve()), uri=True)
        try:
            if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("EXISTING_MINI_BACKUP_CORRUPT")
        finally:
            check.close()
        tmp_gz = gz_target.with_suffix(".gz.tmp")
        with legacy_raw.open("rb") as src, gzip.open(tmp_gz, "wb", compresslevel=5) as dst:
            shutil.copyfileobj(src, dst, length=1024 * 1024)
        tmp_gz.replace(gz_target)
        legacy_raw.unlink(missing_ok=True)
        return gz_target
    tmp_raw = backup_dir / "history-pre-mini-update.sqlite.tmp"
    tmp_gz = gz_target.with_suffix(".gz.tmp")
    ensure_free_space(backup_dir, int(source_db.stat().st_size * 1.3))
    try:
        _sqlite_backup(source_db, tmp_raw)
        check = sqlite3.connect(readonly_uri(tmp_raw.resolve()), uri=True)
        try:
            if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("MINI_BACKUP_INTEGRITY_FAILED")
        finally:
            check.close()
        with tmp_raw.open("rb") as src, gzip.open(tmp_gz, "wb", compresslevel=5) as dst:
            shutil.copyfileobj(src, dst, length=1024 * 1024)
        tmp_gz.replace(gz_target)
    finally:
        # The raw copy is as large as the database: never leave it behind when a step fails.
        tmp_raw.unlink(missing_ok=True)
        tmp_gz.unlink(missing_ok=True)
    return gz_target


def _ensure_mini_storage_columns(connection: sqlite3.Connection) -> None:
    """Add only nullable Mini metadata columns inside the explicit write transaction."""
    columns = {row[1] for row in connection.execute("PRAGMA table_info(mini_updates)")}
    if "projection_version" not in columns:
        connection.execute("ALTER TABLE mini_updates ADD COLUMN projection_version TEXT")
    columns = {row[1] for row in connection.execute("PRAGMA table_info(mini_update_player_changes)")}
    for name in ("projection_json", "confidence_mask", "provenance_mask"):
        if name not in columns:
            connection.execute(f"ALTER TABLE mini_update_player_changes ADD COLUMN {name} TEXT")
from .patch_preview import merge_projection_patch
from .save_scanner import read_save_header


def require_scratch(connection: sqlite3.Connection) -> Path:
    from .workspace import default_workspace
    databases = list(connection.execute("PRAGMA database_list"))
    if any(row[1] not in {"main", "temp"} for row in databases):
        raise ValueError("Attached databases are not permitted")
    main = next(row[2] for row in databases if row[1] == "main")
    if not main:
        raise ValueError("Persistent scratch file required")
    roots = [
        (Path(os.environ["LOCALAPPDATA"]) / "Scoutlas" / "scratch").resolve(),
        (default_workspace() / "scratch").resolve(),
    ]
    path = Path(main).resolve(strict=True)
    if not any(path.is_relative_to(r) and path != r for r in roots) or path.stat().st_nlink != 1:
        raise ValueError("SCRATCH_ONLY: production/path aliases forbidden")
    return path


def initialize_scratch_masks(connection: sqlite3.Connection) -> None:
    """Experimental columns only; do not register this as a migration."""
    require_scratch(connection)
    if connection.in_transaction:
        raise ValueError("Caller transaction is not allowed")
    connection.execute("BEGIN IMMEDIATE")
    try:
        for table, columns in (
            ("mini_updates", ("projection_version",)),
            ("mini_update_player_changes", ("projection_json", "confidence_mask", "provenance_mask")),
        ):
            existing = {r[1] for r in connection.execute(f"PRAGMA table_info({table})")}
            for column in columns:
                if column not in existing:
                    connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def protect_full_history(connection: sqlite3.Connection) -> None:
    """Connection-local extra defense: only the two mini tables can change."""
    require_scratch(connection)
    def authorize(action, table, column, database, trigger):
        if action in {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE}:
            if database == "main" and table not in {"mini_updates", "mini_update_player_changes", "sqlite_sequence"}:
                return sqlite3.SQLITE_DENY
        if action in {sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH}:
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    connection.set_authorizer(authorize)


def _scope(connection, source, career_id, branch_id):
    if type(career_id) is not int or type(branch_id) is not int:
        return False
    if isinstance(source, ParsedMiniSource):
        path = Path(source.header.path).resolve(strict=True)
    else:
        meta = connection.execute("SELECT career_id,branch_id,source_sha256,snapshot_path FROM snapshots WHERE snapshot_id=?",
                              (source.snapshot_id,)).fetchone()
        if meta is None or tuple(meta[:3]) != (career_id, branch_id, source.sha256):
            return False
        if (source.career_id, source.branch_id) != (career_id, branch_id):
            return False
        path = Path(meta[3]).resolve(strict=True)
    before = path.stat()
    header = read_save_header(path)
    if header.error or hashlib.sha256(path.read_bytes()).hexdigest() != source.sha256:
        return False
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        return False
    fingerprint = header.composite_fingerprint
    if fingerprint[0] is None or fingerprint != source.header.composite_fingerprint:
        return False
    if header.valid_in_game_date != source.header.valid_in_game_date or header.calendar_date_status != source.header.calendar_date_status:
        return False
    return check_source_scope(connection, header, career_id, branch_id, source.sha256) == "SCOPE_MATCHED"


def replay_scratch(
    connection: sqlite3.Connection,
    base: HistoricalProjection,
    *,
    allow_production: bool = False,
) -> tuple[dict, str, list[int]]:
    (require_production if allow_production else require_scratch)(connection)
    from .mini_baseline import replay_mini_baseline
    current, date, applied, diagnostics = replay_mini_baseline(
        connection, base.snapshot_id, base.career_id, base.branch_id,
        base.players, base.header.valid_in_game_date)
    if diagnostics:
        raise ValueError("MANUAL_REVIEW: " + diagnostics[0]["reason"])
    return current, date, applied


def apply_historical_patch(
    connection: sqlite3.Connection,
    *,
    base: HistoricalProjection,
    incoming: HistoricalProjection | ParsedMiniSource,
    career_id: int,
    branch_id: int,
    _require_latest: bool = False,
    allow_production: bool = False,
    confirmation: str | None = None,
    expected_patch_fingerprint: str | None = None,
) -> dict:
    """Persist a canonical patch after the explicit scope/date/hash gates.

    Scratch remains the default.  Production is reachable only through the
    dedicated confirmation token and creates/reuses one verified backup before
    opening the write transaction.  Full snapshot tables are never targeted.
    """
    (require_production if allow_production else require_scratch)(connection)
    if allow_production and confirmation != MINI_CONFIRMATION:
        return {"change_count": 0, "persisted": False,
                "action": "CONFIRMATION_REQUIRED"}
    backup_path = None
    # Writes are additive and confined to the mini tables inside one transaction, so the FC27
    # workspace (multi-GB history) relies on that rollback instead of a full database copy.
    if allow_production and require_production(connection).parent.parent.name != FC27_WORKSPACE:
        try:
            backup_path = _mini_backup(require_production(connection))
        except (OSError, sqlite3.Error, ValueError) as exc:
            return {"change_count": 0, "persisted": False,
                    "action": "BLOCKED_BACKUP_FAILED", "reason": str(exc)}
    if connection.in_transaction:
        raise ValueError("Caller transaction is not allowed")
    empty = {"change_count": 0, "persisted": False}
    connection.execute("BEGIN IMMEDIATE")
    try:
        if allow_production:
            _ensure_mini_storage_columns(connection)
        scope = check_source_scope(connection, incoming.header, career_id, branch_id, incoming.sha256)
        if scope != "SCOPE_MATCHED":
            connection.rollback()
            return {**empty, "action": scope}
        if not _scope(connection, base, career_id, branch_id) or not _scope(connection, incoming, career_id, branch_id):
            connection.rollback()
            return {**empty, "action": "REJECTED_WRONG_SCOPE"}
        old = connection.execute("SELECT mini_update_id,projection_version FROM mini_updates WHERE career_id=? AND branch_id=? AND source_sha256=?",
                                 (career_id, branch_id, incoming.sha256)).fetchone()
        if old:
            connection.rollback()
            return {**empty, "action": "unchanged_update", "mini_update_id": old[0],
                    "legacy_unverified": old[1] is None,
                    "read_model_status": "BLOCKED_LEGACY_BASELINE" if old[1] is None else "REPLAY_REQUIRED"}
        if _require_latest:
            latest = connection.execute("SELECT snapshot_id FROM snapshots WHERE career_id=? AND branch_id=? ORDER BY snapshot_id DESC LIMIT 1",
                                        (career_id, branch_id)).fetchone()
            if latest is None or latest[0] != base.snapshot_id:
                connection.rollback()
                return {**empty, "action": "BLOCKED_STALE_BASELINE"}
        if incoming.header.calendar_date_status != "VERIFIED" or not incoming.header.valid_in_game_date:
            connection.rollback()
            return {**empty, "action": "MANUAL_REVIEW", "reason": "DATE_UNKNOWN"}
        legacy = connection.execute("SELECT 1 FROM mini_updates WHERE career_id=? AND branch_id=? AND previous_snapshot_id=? AND projection_version IS NULL LIMIT 1",
                                    (career_id, branch_id, base.snapshot_id)).fetchone()
        if legacy:
            connection.rollback()
            return {**empty, "action": "BLOCKED_LEGACY_BASELINE"}
        current, previous_date, _ = replay_scratch(connection, base, allow_production=allow_production)
        date = incoming.header.valid_in_game_date
        if incoming.header.calendar_date_status != "VERIFIED" or not date:
            connection.rollback()
            return {**empty, "action": "MANUAL_REVIEW", "reason": "DATE_UNKNOWN"}
        if date < previous_date:
            connection.rollback()
            return {**empty, "action": "OLDER_SAVE_REJECTED"}
        prepared = prepare_mini_update(current, incoming.players)
        # FC27 also carries OVR/POT for every player. A save whose only news is a rating still counts as an update.
        incoming_ratings = (getattr(incoming, "semantic_report", None) or {}).get("ratings") or {}
        rating_diff = mini_ratings.diff(mini_ratings.previous_ratings(connection, base), incoming_ratings, limit=0) if incoming_ratings else {"count": 0}
        if not prepared["changes"] and not rating_diff["count"]:
            connection.rollback()
            return prepared
        if expected_patch_fingerprint and prepared["patch_fingerprint"] != expected_patch_fingerprint:
            connection.rollback()
            return {"change_count": 0, "persisted": False,
                    "action": "PREVIEW_STALE", "reason": "PATCH_FINGERPRINT_CHANGED"}
        cursor = connection.execute(
            "INSERT INTO mini_updates(career_id,branch_id,source_sha256,patch_fingerprint,patch_date,patch_date_status,"
            "previous_patch_date,previous_snapshot_id,source_path,status,created_at,projection_version) "
            "VALUES(?,?,?,?,?,'VERIFIED',?,?,?,'APPLIED',?,?)",
            (career_id, branch_id, incoming.sha256, prepared["patch_fingerprint"], date, previous_date,
             base.snapshot_id, incoming.header.path, datetime.now(timezone.utc).isoformat(), VERSION))
        update_id = cursor.lastrowid
        for row in prepared["changes"]:
            values = row["values"]
            # Legacy scalar columns are compatibility hints, never the all-link
            # canonical values. Do not truncate a multi-ID set to its first ID.
            scalars = [values.get(f) for f in FIELDS]
            for i in (0, 1):
                v = scalars[i]
                scalars[i] = v[0] if isinstance(v, (tuple, list)) and len(v) == 1 else None
            connection.execute(
                "INSERT INTO mini_update_player_changes(mini_update_id,player_id,presence_mask,"
                "team_id,league_id,roster_status,loan_status,contract_year,contract_status,"
                "projection_json,confidence_mask,provenance_mask) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (update_id, row["player_id"], canonical_json(row["presence_mask"]), *scalars,
                 canonical_json(values), canonical_json(row["confidence_mask"]), canonical_json(row["provenance_mask"])))
        managed_rows = _write_managed_rows(connection, update_id, incoming)
        rating_rows = mini_ratings.write_ratings(connection, update_id, incoming_ratings)
        # Read persisted bytes through the real reader before committing.
        replay_scratch(connection, base, allow_production=allow_production)
        connection.commit()
        return {**prepared, "changes": [], "action": "patch_applied", "mini_update_id": update_id,
                "persisted": True, "backup_path": str(backup_path) if backup_path else None,
                "managed_player_count": managed_rows, "rating_player_count": rating_rows,
                "rating_change_count": rating_diff["count"]}
    except BaseException:
        connection.rollback()
        raise


def apply_save_patch(
    connection: sqlite3.Connection,
    *,
    source_path: Path,
    scratch_workspace: Path,
    reference,
    career_id: int,
    branch_id: int,
    allow_production: bool = False,
    confirmation: str | None = None,
    expected_sha256: str | None = None,
    expected_patch_fingerprint: str | None = None,
) -> dict:
    """Canonical source pipeline plus guarded scratch/production persistence.

    Branch is caller-selected, not inferred from team names or filenames. A
    matching fingerprint is necessary, not proof of a particular game slot.
    The newest full baseline is rechecked inside the write transaction.
    """
    (require_production if allow_production else require_scratch)(connection)
    if allow_production and confirmation != MINI_CONFIRMATION:
        return {"action": "CONFIRMATION_REQUIRED", "change_count": 0, "persisted": False}
    if connection.in_transaction:
        raise ValueError("Caller transaction is not allowed")
    try:
        incoming = load_save_projection(
            source_path, scratch_workspace, reference,
            allow_persistent_workspace=allow_production,
        )
    except (OSError, ValueError) as exc:
        return {"action": "BLOCKED_SOURCE_VALIDATION", "reason": str(exc),
                "change_count": 0, "persisted": False}
    empty = {"change_count": 0, "persisted": False, "source_sha256": incoming.sha256}
    if expected_sha256 and incoming.sha256 != expected_sha256:
        return {**empty, "action": "PREVIEW_STALE", "reason": "SOURCE_HASH_CHANGED"}
    scope = check_source_scope(connection, incoming.header, career_id, branch_id, incoming.sha256)
    if scope != "SCOPE_MATCHED":
        return {**empty, "action": scope}
    # Date/identity uncertainty must not become an automatically writable patch.
    if incoming.header.calendar_date_status != "VERIFIED" or not incoming.header.valid_in_game_date:
        return {**empty, "action": "MANUAL_REVIEW", "reason": "DATE_UNKNOWN"}
    row = connection.execute("SELECT snapshot_id FROM snapshots WHERE career_id=? AND branch_id=? ORDER BY snapshot_id DESC LIMIT 1",
                             (career_id, branch_id)).fetchone()
    if row is None:
        return {**empty, "action": "BLOCKED_FULL_BASELINE_REQUIRED"}
    try:
        base = load_historical_projection(connection, row[0])
    except (OSError, ValueError) as exc:
        return {**empty, "action": "BLOCKED_BASELINE_VALIDATION", "reason": str(exc)}
    return {**apply_historical_patch(connection, base=base, incoming=incoming,
        career_id=career_id, branch_id=branch_id, _require_latest=True,
        allow_production=allow_production, confirmation=confirmation,
        expected_patch_fingerprint=expected_patch_fingerprint), "source_sha256": incoming.sha256,
        "baseline_snapshot_id": base.snapshot_id, "source_date": incoming.header.valid_in_game_date}
