from __future__ import annotations

"""Canonical FC27 reference adapter.

The adapter deliberately produces the same semantic player report consumed by
``write_history_snapshot`` and ``Store``.  It is reference data only: the
normalized career identity is not treated as a current-save team or roster
state, and unsupported values remain UNKNOWN.
"""

import hashlib
import gzip
import json
import os
import re
import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .container import ContainerError
from .game_data import (
    _decode_game_data_players,
    _decode_leagues,
    _decode_names,
    _decode_nations,
    _decode_teams,
    _load_database,
    _tables,
)
from .history import write_history_snapshot
from .resources import resource_path
from .workspace import WorkspaceRegistry


FC27_REFERENCE_PROFILE = "FC27_REFERENCE"
FC27_REFERENCE_RESOURCE_DIR = "fc27_reference_resources"
FC27_REFERENCE_SCHEMA_ID = "fc27-reference-czmgr-v1"
FC27_SAVE_SCHEMA_ID = "fc27-cmmgr-structural-v1"
FC27_REFERENCE_DB_SHA256 = "92938136ad6a0e1ba272cecf5df07ddc2a38bbe18913df5c5b253206acb18641"
FC27_REFERENCE_DB_GZ_SHA256 = "d2949e41f52e292c5e6e3fbc4c9f1b1ff222d99013e6162f86b4d98e308d01dd"
FC27_REFERENCE_MAPPING_SHA256 = "7075cbbd9532ed89598ad4184e805f89df774c43a28cb50614a39e2674c4fbce"
FC27_REFERENCE_NAMES_SHA256 = "866e8ae6821bfce0028c2fc5d524744200d8ad8a206e05f8d0b726a5608da233"
FC27_REFERENCE_EXCLUDED_IDS = frozenset({83216})
FC27_REFERENCE_WOMEN_LEAGUE_KEYS = frozenset({2135, 2214, 2215, 2217, 2220, 2221, 2225})
FC27_REFERENCE_UNKNOWN_LEAGUE_KEYS = frozenset({110, 381, 382, 383, 1999, 2027, 2091, 2239, 2241, 2256, 2261, 2262})
FC27_REFERENCE_LEAGUE_SUFFIX_RE = re.compile(r"\s+\(\d+\)$")


def _reference_gender_for_league(league_key: Any) -> str:
    if league_key in FC27_REFERENCE_WOMEN_LEAGUE_KEYS:
        return "WOMEN"
    if league_key in FC27_REFERENCE_UNKNOWN_LEAGUE_KEYS or not isinstance(league_key, int):
        return "UNKNOWN"
    return "MEN"


def _reference_display_league_name(raw_name: Any) -> str | None:
    """Derive a user-facing league label from a verified terminal index suffix."""
    if not isinstance(raw_name, str) or not raw_name.strip():
        return None
    return FC27_REFERENCE_LEAGUE_SUFFIX_RE.sub("", raw_name).strip() or raw_name


def default_fc27_workspace() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    root = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
    return (root / "Scoutlas-FC27").resolve()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verified_json(path: Path, expected_hash: str) -> dict[str, Any]:
    if not path.is_file() or _sha256(path) != expected_hash:
        raise ContainerError(f"FC27 reference mapping hash validation failed: {path}")
    try:
        raw = gzip.decompress(path.read_bytes()) if path.suffix == ".gz" else path.read_bytes()
        payload = json.loads(raw.decode("utf-8-sig"))
    except (OSError, json.JSONDecodeError) as error:
        raise ContainerError(f"FC27 reference mapping is invalid: {path}") from error
    if not isinstance(payload, dict) or not isinstance(payload.get("records"), list):
        raise ContainerError(f"FC27 reference mapping has no records array: {path}")
    return payload


def _copy_verified(source: Path, destination: Path, expected_hash: str) -> None:
    if not source.is_file() or _sha256(source) != expected_hash:
        raise ContainerError(f"FC27 reference source hash validation failed: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_file():
        if _sha256(destination) != expected_hash:
            raise ContainerError(f"FC27 workspace reference copy has a different hash: {destination}")
        return
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".partial", dir=destination.parent
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        with source.open("rb") as source_handle, temporary.open("wb") as target_handle:
            shutil.copyfileobj(source_handle, target_handle, length=1024 * 1024)
            target_handle.flush()
            os.fsync(target_handle.fileno())
        if _sha256(temporary) != expected_hash:
            raise ContainerError("FC27 reference copy hash validation failed")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def _reference_resources() -> tuple[Path, Path, Path]:
    root = resource_path(FC27_REFERENCE_RESOURCE_DIR)
    return (
        root / "reference_fc27_cas08.db.gz",
        root / "verified_partial_career_identity_mapping.json.gz",
        root / "verified_partial_career_identity_names.json.gz",
    )


def _load_reference_database(path: Path) -> tuple[bytes, Any]:
    if path.suffix != ".gz":
        return _load_database(path)
    raw = gzip.decompress(path.read_bytes())
    descriptor, temporary_name = tempfile.mkstemp(prefix="scoutlas-fc27-reference-", suffix=".db")
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        temporary.write_bytes(raw)
        return _load_database(temporary)
    finally:
        temporary.unlink(missing_ok=True)


def _reference_player_rows() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    db_path, mapping_path, names_path = _reference_resources()
    mapping_payload = _verified_json(mapping_path, FC27_REFERENCE_MAPPING_SHA256)
    names_payload = _verified_json(names_path, FC27_REFERENCE_NAMES_SHA256)
    mapping_rows = mapping_payload["records"]
    names_by_id = {
        int(row["player_id"]): row
        for row in names_payload["records"]
        if isinstance(row, dict) and isinstance(row.get("player_id"), int)
    }
    mapping_by_id = {
        int(row["normalized_player_id"]): row
        for row in mapping_rows
        if isinstance(row, dict) and isinstance(row.get("normalized_player_id"), int)
    }
    if len(mapping_by_id) != int(mapping_payload.get("record_count", 0)):
        raise ContainerError("FC27 identity mapping contains duplicate or invalid normalized IDs")
    if set(mapping_by_id) != set(names_by_id):
        raise ContainerError("FC27 identity and name mappings do not have the same scope")

    raw_data, database = _load_reference_database(db_path)
    tables = _tables(database)
    required = {"BGwe", "lyxL", "RrqT", "qdZF", "onMQ", "Crbb", "CZUM"}
    missing = sorted(required - set(tables))
    if missing:
        raise ContainerError(f"FC27 reference database is missing tables: {', '.join(missing)}")
    names, name_validation = _decode_names(raw_data, tables["BGwe"])
    teams, team_validation = _decode_teams(raw_data, database)
    leagues, league_validation = _decode_leagues(raw_data, database)
    nations, nation_validation = _decode_nations(raw_data, database)
    decoded = _decode_game_data_players(
        raw_data, tables, names, teams, leagues, nations,
        schema_id="fc27-cmmgr-structural-v1",
    )
    by_normalized_id = {
        int(player["player_id"]) - 1: player
        for player in decoded
        if isinstance(player.get("player_id"), int) and player["player_id"] > 0
    }

    rows: list[dict[str, Any]] = []
    for normalized_id in sorted(mapping_by_id):
        if normalized_id in FC27_REFERENCE_EXCLUDED_IDS:
            continue
        mapping = mapping_by_id[normalized_id]
        name_row = names_by_id[normalized_id]
        reference = by_normalized_id.get(normalized_id)
        resolved_name = (
            name_row.get("display_name")
            if name_row.get("name_status") == "RESOLVED"
            and name_row.get("name_confidence") == "VERIFIED_GAME_REFERENCE"
            and name_row.get("name_provenance") == "GAME_REFERENCE"
            else None
        )
        if reference:
            fields = dict(reference.get("fields") or {})
            field_status = dict(reference.get("field_status") or {})
            field_evidence = dict(reference.get("field_evidence") or {})
            raw_player_id = fields.get("player_id")
            fields["player_id"] = normalized_id
            field_status["player_id"] = "VERIFIED"
            field_evidence["player_id"] = {
                "value": normalized_id,
                "status": "VERIFIED",
                "source": "verified identity mapping + reference CZUM.ykFq - 1",
                "provenance": "GAME_REFERENCE",
                "raw_ykFq": raw_player_id,
            }
            for key, evidence in list(field_evidence.items()):
                if not isinstance(evidence, dict):
                    continue
                evidence["provenance"] = "GAME_REFERENCE"
                evidence["source"] = f"reference_fc27_cas08.db :: {evidence.get('source', key)}"
            links = list(reference.get("links") or [])
            club = next(
                (link for link in links if link.get("league_name") not in {"International", "International Women"}),
                links[0] if links else None,
            )
            if club:
                reference_gender = (
                    club.get("gender_scope")
                    or club.get("gender")
                    or _reference_gender_for_league(club.get("league_key"))
                )
                reference_club = {
                    "team_id": club.get("team_id"),
                    "team_name": club.get("team_name"),
                    "league_id": club.get("league_id"),
                    "league_key": club.get("league_key"),
                    "league_name": club.get("league_name"),
                    "league_display_name": _reference_display_league_name(club.get("league_name")),
                    "jersey_number": club.get("jersey_number"),
                    "position": club.get("position"),
                }
                field_evidence["reference_club"] = {
                    "value": reference_club,
                    "status": "VERIFIED",
                    "source": "reference_fc27_cas08.db :: RrqT.mCXg -> lyxL/onMQ",
                    "provenance": "GAME_REFERENCE",
                }
                fields["reference_club"] = reference_club
                field_status["reference_club"] = "VERIFIED"
                raw_league_name = reference_club.get("league_name")
                display_league_name = reference_club.get("league_display_name")
                field_status["reference_league"] = "COMPUTED" if display_league_name else "UNKNOWN"
                fields["reference_league"] = display_league_name
                field_evidence["reference_league_raw"] = {
                    "value": raw_league_name,
                    "status": "VERIFIED" if raw_league_name else "UNKNOWN",
                    "source": "reference_fc27_cas08.db :: onMQ.HEQX raw league name",
                    "provenance": "GAME_REFERENCE",
                }
                field_evidence["reference_league"] = {
                    "value": display_league_name,
                    "status": field_status["reference_league"],
                    "source": "reference_fc27_cas08.db :: onMQ.HEQX raw -> terminal (n) suffix normalization",
                    "provenance": "GAME_REFERENCE_DERIVED",
                    "raw_value": raw_league_name,
                }
                if reference_gender in {"MEN", "WOMEN"}:
                    field_status["gender"] = "COMPUTED"
                    field_evidence["gender"] = {
                        "value": reference_gender,
                        "status": "COMPUTED",
                        "source": "reference_fc27_cas08.db :: league gender classification",
                        "provenance": "GAME_REFERENCE_DERIVED",
                    }
                else:
                    field_status["gender"] = "UNKNOWN"
                    field_evidence["gender"] = {
                        "value": None,
                        "status": "UNKNOWN",
                        "source": "FC27 reference league gender is not independently classified",
                        "provenance": "GAME_REFERENCE_DERIVED",
                    }
            display_first = name_row.get("first_name") or reference.get("first_name")
            display_last = name_row.get("last_name") or reference.get("last_name")
            display_common = name_row.get("common_name") or reference.get("common_name")
        else:
            fields = {"player_id": normalized_id}
            field_status = {"player_id": "VERIFIED"}
            field_evidence = {
                "player_id": {
                    "value": normalized_id,
                    "status": "VERIFIED",
                    "source": "verified identity mapping",
                    "provenance": "GAME_REFERENCE",
                }
            }
            display_first = display_last = display_common = None

        name_status = "VERIFIED" if resolved_name else "UNKNOWN"
        field_status.update({
            "display_name": name_status,
            "team": "UNKNOWN",
            "team_id": "UNKNOWN",
            "league": "UNKNOWN",
        })
        field_evidence["display_name"] = {
            "value": resolved_name,
            "status": name_status,
            "source": "verified FC27 reference name mapping" if resolved_name else "verified identity scope has no resolved reference name",
            "provenance": "GAME_REFERENCE" if resolved_name else "UNKNOWN",
        }
        field_evidence["team"] = {
            "value": None,
            "status": "UNKNOWN",
            "source": "FC27 current career team is not present in reference catalog",
            "provenance": "UNKNOWN",
        }
        rows.append({
            "player_id": normalized_id,
            "display_name": resolved_name or "UNKNOWN",
            "name_status": name_status,
            "first_name": display_first,
            "last_name": display_last,
            "common_name": display_common,
            "first_name_id": name_row.get("first_name_id") or (reference or {}).get("first_name_id"),
            "last_name_id": name_row.get("last_name_id") or (reference or {}).get("last_name_id"),
            "common_name_id": name_row.get("common_name_id") or (reference or {}).get("common_name_id"),
            "search_aliases": [resolved_name] if resolved_name else [],
            "name_resolution_status": name_status,
            "name_resolution_kind": "GAME_REFERENCE" if resolved_name else "UNRESOLVED",
            "name_resolution_completeness": "FULL" if resolved_name else "NONE",
            "name_resolution_source": {
                "mapping_sha256": FC27_REFERENCE_MAPPING_SHA256,
                "names_sha256": FC27_REFERENCE_NAMES_SHA256,
            },
            "identity_provenance": mapping.get("provenance", "VERIFIED_PARTIAL"),
            "fields": fields,
            "field_status": field_status,
            "field_evidence": field_evidence,
            # Reference clubs are retained in field_evidence only.  They are
            # not current career team links and must not feed normal team UI.
            "links": [],
            "gender_scope": (
                field_evidence.get("gender", {}).get("value")
                if field_evidence.get("gender", {}).get("status") == "COMPUTED"
                else "UNKNOWN"
            ),
        })

    metadata = {
        "status": "game_data_supported",
        "source": {
            "db_path": str(db_path),
            "db_sha256": FC27_REFERENCE_DB_SHA256,
            "db_size": db_path.stat().st_size,
            "reference_kind": "FC27_REFERENCE_BASE",
        },
        "names": name_validation | {"decoded_count": len(names)},
        "teams": team_validation | {"decoded_count": len(teams)},
        "leagues": league_validation | {"decoded_count": len(leagues)},
        "nations": nation_validation | {"decoded_count": len(nations)},
        "static_only": True,
        "writes_to_game_install": False,
        "identity_scope_count": len(mapping_by_id),
        "catalog_count": len(rows),
        "excluded_ids": sorted(FC27_REFERENCE_EXCLUDED_IDS),
        "reference_join": "reference CZUM.ykFq - 1",
    }
    return rows, metadata


def build_fc27_save_report(
    snapshot: Any,
    *,
    career_date: str,
    manager_profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the normal full-snapshot report for one FC27 save.

    FC27 current-team semantics are not resolved by the verified partial
    mapping.  The selected save therefore supplies the immutable source copy
    and hash, while the existing verified FC27 reference rows supply the
    catalog fields.  Reference club/league evidence remains in separate
    fields and ``links`` stays empty so it cannot become current-career truth.
    """

    rows, game_data = _reference_player_rows()
    return {
        "status": "semantic_supported",
        "schema_id": FC27_SAVE_SCHEMA_ID,
        "source_sha256": snapshot.snapshot_sha256,
        "source_path": snapshot.source_path,
        "snapshot_path": snapshot.snapshot_path,
        "player_count": len(rows),
        "linked_player_count": 0,
        "duplicate_player_id_count": 0,
        "name_resolution": "verified_fc27_reference_mapping",
        "team_resolution": "current_team_unknown_reference_club_separate",
        "market_value": "not_stored_in_reference",
        "game_data": game_data,
        "manager_profile": manager_profile or {},
        "career_date_provenance": "USER_CONFIRMED_IN_GAME",
        "players": rows,
    }


def _ensure_reference_scope(connection: sqlite3.Connection) -> tuple[int, int]:
    row = connection.execute(
        "SELECT career_id FROM careers WHERE label = ? ORDER BY career_id LIMIT 1",
        ("FC27 Reference",),
    ).fetchone()
    now = datetime.now(timezone.utc).isoformat()
    if row:
        career_id = int(row[0])
        branch = connection.execute(
            "SELECT branch_id FROM branches WHERE career_id = ? AND label = ? ORDER BY branch_id LIMIT 1",
            (career_id, "reference"),
        ).fetchone()
        if branch:
            return career_id, int(branch[0])
    else:
        cursor = connection.execute(
            "INSERT INTO careers(label, created_at, gender_scope, scope_source, scope_status, competition_scope) VALUES (?, ?, 'UNKNOWN', 'FC27_REFERENCE', 'REFERENCE_CATALOG', 'UNKNOWN')",
            ("FC27 Reference", now),
        )
        career_id = int(cursor.lastrowid)
    cursor = connection.execute(
        "INSERT INTO branches(career_id, label, created_at, gender_scope, scope_source, scope_status, competition_scope) VALUES (?, 'reference', ?, 'UNKNOWN', 'FC27_REFERENCE', 'REFERENCE_CATALOG', 'UNKNOWN')",
        (career_id, now),
    )
    return career_id, int(cursor.lastrowid)


def ensure_fc27_reference_seed(history_db: Path, workspace: Path) -> dict[str, Any]:
    """Seed the isolated canonical FC27 reference snapshot exactly once."""

    db_resource, _, _ = _reference_resources()
    compressed_copy = workspace / "reference" / "fc27_cas08.db.gz"
    _copy_verified(compressed_copy if compressed_copy.is_file() else db_resource, compressed_copy, FC27_REFERENCE_DB_GZ_SHA256)
    reference_copy = workspace / "reference" / "fc27_cas08.db"
    if not reference_copy.is_file() or _sha256(reference_copy) != FC27_REFERENCE_DB_SHA256:
        raw_db = gzip.decompress(compressed_copy.read_bytes())
        descriptor, temporary_name = tempfile.mkstemp(prefix=".fc27_cas08.", suffix=".partial", dir=reference_copy.parent)
        os.close(descriptor)
        temporary = Path(temporary_name)
        try:
            temporary.write_bytes(raw_db)
            if _sha256(temporary) != FC27_REFERENCE_DB_SHA256:
                raise ContainerError("FC27 reference database decompression hash validation failed")
            temporary.replace(reference_copy)
        finally:
            temporary.unlink(missing_ok=True)
    rows, game_data = _reference_player_rows()
    with closing(sqlite3.connect(history_db)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        career_id, branch_id = _ensure_reference_scope(connection)
        existing = connection.execute(
            "SELECT snapshot_id FROM snapshots WHERE source_sha256 = ? AND career_id = ? AND branch_id = ?",
            (FC27_REFERENCE_DB_SHA256, career_id, branch_id),
        ).fetchone()
        connection.commit()
    registry = WorkspaceRegistry(workspace, history_db)
    registry.save_active_scope(career_id, branch_id)
    if existing:
        return {
            "status": "existing",
            "snapshot_id": int(existing[0]),
            "career_id": career_id,
            "branch_id": branch_id,
            "player_count": len(rows),
            "game_data": game_data,
        }

    report = {
        "status": "semantic_supported",
        "schema_id": FC27_REFERENCE_SCHEMA_ID,
        "source_sha256": FC27_REFERENCE_DB_SHA256,
        "source_path": str(reference_copy),
        "snapshot_path": str(reference_copy),
        "player_count": len(rows),
        "linked_player_count": 0,
        "duplicate_player_id_count": 0,
        "name_resolution": "verified_fc27_reference_mapping",
        "team_resolution": "reference_only_not_current_career",
        "market_value": "not_stored_in_reference",
        "game_data": game_data,
        "players": rows,
    }
    _, diff = write_history_snapshot(
        report,
        history_db,
        career_date=None,
        career_date_source="FC27_REFERENCE_CATALOG",
        career_date_status="UNKNOWN",
        career_id=career_id,
        branch_id=branch_id,
    )
    registry.save_active_scope(career_id, branch_id)
    return {
        "status": "created",
        "snapshot_id": diff.get("snapshot_id"),
        "career_id": career_id,
        "branch_id": branch_id,
        "player_count": len(rows),
        "game_data": game_data,
    }
