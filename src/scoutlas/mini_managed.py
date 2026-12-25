"""Full rows for the career owner's own players, stored by an FC27 Mini Update.

Everyone else stays on the sparse six-field patch. These rows replace the matching
full-snapshot rows when the roster is read, so My Team reflects the newer save.
"""
from __future__ import annotations

import json
import sqlite3
import zlib
from typing import Any

from . import shared_texts
from .history import _content_hash, _decode_field_evidence
from .identity import IDENTITY_FIELDS


def _row_from_player(player: dict[str, Any], *, compact: bool) -> dict[str, Any]:
    content_hash, fields_json, links_json, status_json, evidence_json, identity_json = _content_hash(player)
    fields = json.loads(fields_json)
    status = shared_texts.read_status(status_json)
    identity = json.loads(identity_json) if identity_json else {}
    player_id = player.get("player_id")
    row = {
        "occurrence_key": f"{player_id}:0",
        "player_id": player_id,
        "content_hash": content_hash,
        "display_name": identity.get("display_name") or player.get("display_name"),
        "name_status": identity.get("name_resolution_status") or player.get("name_status") or "UNKNOWN",
        "fields": fields,
        "links": json.loads(links_json),
        "field_status": status,
        "field_evidence": _decode_field_evidence(evidence_json, fields, status, compact_evidence=compact),
        "field_evidence_compact": compact,
        "from_mini_update": True,
    }
    row.update({key: identity.get(key) for key in IDENTITY_FIELDS})
    return row


def load_managed_rows(connection: sqlite3.Connection, snapshot_id: int, career_id: int, branch_id: int,
                      *, compact: bool = True) -> dict[str, dict[str, Any]]:
    """Rows of the newest applied Mini Update anchored to this snapshot, keyed by occurrence key."""
    tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"mini_updates", "mini_update_managed_players"} <= tables:
        return {}
    latest = connection.execute(
        "SELECT mini_update_id FROM mini_updates WHERE previous_snapshot_id=? AND career_id=? AND branch_id=? "
        "AND status='APPLIED' AND projection_version IS NOT NULL ORDER BY patch_date DESC, mini_update_id DESC LIMIT 1",
        (snapshot_id, career_id, branch_id)).fetchone()
    if latest is None:
        return {}
    result = {}
    for player_id, blob in connection.execute(
            "SELECT player_id,row_zlib FROM mini_update_managed_players WHERE mini_update_id=?", (latest[0],)):
        try:
            player = json.loads(zlib.decompress(blob).decode("utf-8"))
        except (zlib.error, ValueError):
            continue
        if isinstance(player, dict) and player.get("player_id") == player_id:
            row = _row_from_player(player, compact=compact)
            result[row["occurrence_key"]] = row
    return result


def merge_managed_rows(connection: sqlite3.Connection, snapshot_id: int, career_id: int, branch_id: int,
                       rows: dict[str, dict[str, Any]], *, compact: bool = True) -> int:
    """Replace matching snapshot rows in place. Players absent from the snapshot are not added."""
    merged = 0
    for key, row in load_managed_rows(connection, snapshot_id, career_id, branch_id, compact=compact).items():
        if key in rows:
            if row["name_status"] != "VERIFIED" and rows[key].get("name_status") == "VERIFIED":
                # Read while the game's names were unavailable: keep the name already known for this player.
                row.update({name: rows[key].get(name) for name in ("display_name", "name_status", *IDENTITY_FIELDS)})
            rows[key] = row
            merged += 1
    return merged


def add_missing_managed_rows(connection: sqlite3.Connection, snapshot_id: int, career_id: int, branch_id: int,
                             rows: dict[str, dict[str, Any]], *, compact: bool = True) -> int:
    """Add own-club rows (senior, youth, scouted prospects) the full snapshot has never seen.

    Players found or generated after the snapshot (new academy intake, scouted youth) exist only in the
    Mini Update's own-club rows; without this they are invisible to My Team and the catalog. Matching rows
    are left alone (merge_managed_rows replaces those).
    """
    known = {row.get("player_id") for row in rows.values()}
    added = 0
    for key, row in load_managed_rows(connection, snapshot_id, career_id, branch_id, compact=compact).items():
        if key not in rows and row.get("player_id") not in known:
            rows[key] = row
            known.add(row.get("player_id"))
            added += 1
    return added


def missing_managed_count(connection: sqlite3.Connection, snapshot_id: int, career_id: int, branch_id: int) -> int:
    """How many own-club rows add_missing_managed_rows will add (players the full snapshot has never seen).

    The loading bootstrap reports the catalog size before the catalog exists; it must include these or the
    UI's catalog parity check fails.
    """
    tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"mini_updates", "mini_update_managed_players"} <= tables:
        return 0
    latest = connection.execute(
        "SELECT mini_update_id FROM mini_updates WHERE previous_snapshot_id=? AND career_id=? AND branch_id=? "
        "AND status='APPLIED' AND projection_version IS NOT NULL ORDER BY patch_date DESC, mini_update_id DESC LIMIT 1",
        (snapshot_id, career_id, branch_id)).fetchone()
    if latest is None:
        return 0
    return int(connection.execute(
        "SELECT COUNT(DISTINCT m.player_id) FROM mini_update_managed_players m WHERE m.mini_update_id=? "
        "AND NOT EXISTS (SELECT 1 FROM snapshot_players sp WHERE sp.snapshot_id=? AND sp.player_id=m.player_id)",
        (latest[0], snapshot_id)).fetchone()[0] or 0)

