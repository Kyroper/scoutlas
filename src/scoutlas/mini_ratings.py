"""FC27 Mini Update rating layer: OVR and POT of every world player, stored per update.

The six-field mini projection only knows where a player plays. The save, however, carries the
current OVR/POT of all ~22k players, so each applied Mini Update also stores them (one compressed
blob, roughly 100 KB). Readers use the newest applied update's map to show current ratings and to
draw rating histories. Nothing here touches full snapshot tables.
"""
from __future__ import annotations

import json
import sqlite3
import zlib
from typing import Any, Iterable, Mapping

TABLE = """CREATE TABLE IF NOT EXISTS mini_update_ratings(
    mini_update_id INTEGER PRIMARY KEY, player_count INTEGER NOT NULL, row_zlib BLOB NOT NULL)"""

Ratings = Mapping[int, tuple]


def clean(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = int(value)
    return number if 1 <= number <= 99 else None


def ratings_from_players(players: Iterable[Mapping[str, Any]]) -> dict[int, tuple]:
    """(OVR, POT) per player id from decoded save rows; a player seen twice keeps the first row."""
    result: dict[int, tuple] = {}
    for player in players:
        pid = player.get("player_id")
        if type(pid) is not int or pid in result:
            continue
        fields = player.get("fields") or {}
        ovr, pot = clean(fields.get("overall_rating")), clean(fields.get("potential"))
        if ovr is None and pot is None:
            continue
        result[pid] = (ovr, pot)
    return result


def pack(ratings: Ratings) -> bytes:
    rows = [[pid, ovr, pot] for pid, (ovr, pot) in sorted(ratings.items())]
    return zlib.compress(json.dumps(rows, separators=(",", ":")).encode("utf-8"), 6)


def unpack(blob: bytes) -> dict[int, tuple]:
    return {int(pid): (ovr, pot) for pid, ovr, pot in json.loads(zlib.decompress(blob).decode("utf-8"))}


def write_ratings(connection: sqlite3.Connection, update_id: int, ratings: Ratings | None) -> int:
    if not ratings:
        return 0
    connection.execute(TABLE)
    connection.execute("INSERT OR REPLACE INTO mini_update_ratings(mini_update_id,player_count,row_zlib) VALUES(?,?,?)",
                       (update_id, len(ratings), pack(ratings)))
    return len(ratings)


def has_table(connection: sqlite3.Connection) -> bool:
    return connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mini_update_ratings'").fetchone() is not None


def latest(connection: sqlite3.Connection, snapshot_id: int, career_id: int, branch_id: int,
           allowed_ids: Iterable[int] | None = None) -> dict[str, Any] | None:
    """Newest applied update (on this anchor snapshot) that stored ratings, or None."""
    if not has_table(connection):
        return None
    allowed = None if allowed_ids is None else set(allowed_ids)
    rows = connection.execute(
        "SELECT m.mini_update_id, m.patch_date, r.row_zlib FROM mini_updates m "
        "JOIN mini_update_ratings r ON r.mini_update_id=m.mini_update_id "
        "WHERE m.previous_snapshot_id=? AND m.career_id=? AND m.branch_id=? AND m.status='APPLIED' "
        "AND m.projection_version IS NOT NULL ORDER BY m.patch_date DESC, m.mini_update_id DESC",
        (snapshot_id, career_id, branch_id)).fetchall()
    for update_id, patch_date, blob in rows:
        if allowed is not None and update_id not in allowed:
            continue
        try:
            return {"mini_update_id": update_id, "patch_date": patch_date, "ratings": unpack(blob)}
        except (zlib.error, ValueError, TypeError):
            continue
    return None


def previous_ratings(connection: sqlite3.Connection, base: Any) -> dict[int, tuple]:
    """Ratings the next update is compared with: newest applied update, else the full snapshot."""
    found = latest(connection, base.snapshot_id, base.career_id, base.branch_id)
    return found["ratings"] if found else dict(getattr(base, "ratings", None) or {})


def diff(previous: Ratings, incoming: Ratings, limit: int = 40) -> dict[str, Any]:
    """Players present in both maps whose OVR or POT differs; biggest movers first."""
    changed = []
    counts = {"ovr_up": 0, "ovr_down": 0, "pot_up": 0, "pot_down": 0}
    for pid, (ovr, pot) in incoming.items():
        before = previous.get(pid)
        if before is None:
            continue
        d_ovr = None if ovr is None or before[0] is None else ovr - before[0]
        d_pot = None if pot is None or before[1] is None else pot - before[1]
        if not d_ovr and not d_pot:
            continue
        if d_ovr:
            counts["ovr_up" if d_ovr > 0 else "ovr_down"] += 1
        if d_pot:
            counts["pot_up" if d_pot > 0 else "pot_down"] += 1
        changed.append({"player_id": pid, "ovr": [before[0], ovr], "pot": [before[1], pot],
                        "d_ovr": d_ovr or 0, "d_pot": d_pot or 0})
    changed.sort(key=lambda r: (-(abs(r["d_ovr"]) * 2 + abs(r["d_pot"])), r["player_id"]))
    # The movers a scout cares about: anyone who is, or was, rated 75+ in OVR or POT. Fall back to everyone.
    notable = [r for r in changed if max(r["ovr"][0] or 0, r["ovr"][1] or 0, r["pot"][0] or 0, r["pot"][1] or 0) >= 75]
    return {"count": len(changed), **counts, "notable_count": len(notable), "players": (notable or changed)[:limit]}
