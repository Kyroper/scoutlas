"""Read-only mini source/scope gate; never creates a review/approval record."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .mini_projection import VERSION
from .save_scanner import SaveHeaderInfo, hash_save_source, read_save_header


def confirmed_context(connection: sqlite3.Connection, career_id: int, branch_id: int,
                      fingerprint: tuple | None, has_mini_updates: bool) -> tuple[int | None, int] | None:
    """Read (slot_number_or_None, managed_club_id) from the last verified, assigned FC27 save."""
    full = connection.execute(
        "SELECT snapshot_id,snapshot_path,source_sha256,career_date,career_date_status "
        "FROM snapshots WHERE career_id=? AND branch_id=? ORDER BY snapshot_id DESC LIMIT 1",
        (career_id, branch_id),
    ).fetchone()
    if full is None:
        return None
    _, path, source_hash, game_date, date_status = full
    if has_mini_updates:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(mini_updates)")}
        version = "projection_version" if "projection_version" in columns else "NULL"
        mini = connection.execute(
            f"SELECT source_path,source_sha256,patch_date,patch_date_status,{version} "
            "FROM mini_updates WHERE career_id=? AND branch_id=? AND previous_snapshot_id=? "
            "AND status='APPLIED' ORDER BY patch_date DESC,mini_update_id DESC LIMIT 1",
            (career_id, branch_id, full[0]),
        ).fetchone()
        if mini is not None:
            m_path, m_hash, m_date, m_status, projection_version = mini
            if projection_version == VERSION and full[3] and m_date and m_date >= full[3] and m_path and Path(m_path).is_file():
                path, source_hash, game_date, date_status = m_path, m_hash, m_date, m_status
    if not path or not source_hash or not game_date or date_status != "VERIFIED":
        return None
    try:
        source = Path(path)
        before = source.stat()
        if hash_save_source(source) != source_hash:
            return None
        header = read_save_header(source)
        after = source.stat()
    except (OSError, ValueError):
        return None
    if ((before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns)
            or header.error or header.game_version != "fc27"
            or (fingerprint is not None and header.composite_fingerprint != fingerprint)
            or header.calendar_date_status != "VERIFIED" or header.valid_in_game_date != game_date
            or not header.current_club_id):
        return None
    return header.save_slot_number, header.current_club_id


_confirmed_context = confirmed_context


def check_source_scope(connection: sqlite3.Connection, header: SaveHeaderInfo,
                       career_id: int, branch_id: int, source_sha256: str | None = None,
                       contexts: dict | None = None) -> str:
    """``contexts`` lets one read-only pass over many saves reuse each career's confirmed slot and club."""
    def context(scope):
        if contexts is None:
            return confirmed_context(connection, *scope, fingerprint, has_mini_updates)
        if scope not in contexts:
            contexts[scope] = confirmed_context(connection, *scope, fingerprint, has_mini_updates)
        return contexts[scope]

    if type(career_id) is not int or type(branch_id) is not int:
        return "REJECTED_WRONG_SCOPE"
    keys = ("manager_id", "manager_head_id", "career_epoch", "manager_name")
    rows = []
    for table, key, value in (("careers", "career_id", career_id), ("branches", "branch_id", branch_id)):
        row = connection.execute(f"SELECT {','.join(keys)},fingerprint_json,career_id FROM {table} WHERE {key}=?", (value,)).fetchone()
        if row is None or row[5] != career_id:
            return "REJECTED_WRONG_SCOPE"
        rows.append(row)
    if header.error or header.manager_id is None:
        return "MANUAL_REVIEW"
    for row in rows:
        try:
            stored = json.loads(row[4] or "{}")
            recorded = tuple(stored.get(k) for k in keys)
        except (TypeError, ValueError, AttributeError):
            return "MANUAL_REVIEW"
        if row[0] is None or recorded[0] is None:
            return "MANUAL_REVIEW"
        if tuple(row[:4]) != recorded:
            return "MANUAL_REVIEW"
        if recorded != header.composite_fingerprint:
            return "REJECTED_WRONG_SCOPE"
    # A known hash is stronger than slot and club metadata.
    target = (career_id, branch_id)
    has_mini_updates = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='mini_updates'",
    ).fetchone() is not None
    if source_sha256:
        tables = ("snapshots", "mini_updates") if has_mini_updates else ("snapshots",)
        bindings = {
            tuple(row)
            for table in tables
            for row in connection.execute(
                f"SELECT career_id,branch_id FROM {table} WHERE source_sha256=?", (source_sha256,),
            )
        }
        if bindings:
            if target not in bindings:
                return "REJECTED_WRONG_SCOPE"
            return "SCOPE_MATCHED" if bindings == {target} else "MANUAL_REVIEW"

    fingerprint = header.composite_fingerprint
    matching_scopes = [
        tuple(row) for row in connection.execute(
            "SELECT career_id,branch_id FROM branches WHERE manager_id IS ? AND manager_head_id IS ? "
            "AND career_epoch IS ? AND manager_name IS ?", fingerprint,
        )
    ]

    # Non-FC27 saves: preserve legacy single-scope behavior.
    if header.game_version != "fc27":
        return "SCOPE_MATCHED" if matching_scopes == [target] else "MANUAL_REVIEW"

    if not source_sha256:
        return "MANUAL_REVIEW"

    # For FC27, ALWAYS verify managed club + save slot against the active career's own
    # last verified save — even when only one career with this manager name exists in DB,
    # because the user's EA FC 27 folder can hold other careers sharing the same manager name.
    target_ctx = context(target)
    if target_ctx is None:
        return "MANUAL_REVIEW"
    target_slot, target_club = target_ctx

    other_contexts: dict[tuple[int, int], tuple[int | None, int]] = {}
    for scope in matching_scopes:
        if scope == target:
            continue
        ctx = context(scope)
        if ctx is not None:
            other_contexts[scope] = ctx

    in_slot = header.save_slot_number
    in_club = header.current_club_id
    if in_club is None:
        return "MANUAL_REVIEW"

    other_clubs = {club for _, club in other_contexts.values()}
    other_slots = {slot for slot, _ in other_contexts.values() if slot is not None}

    if in_club != target_club:
        # Another career's club, a different manual slot, or an autosave for a different club
        # must never be matched to this career.
        if in_club in other_clubs or in_slot is None or (target_slot is not None and in_slot != target_slot):
            return "REJECTED_WRONG_SCOPE"
        # Same manual save slot with a new club could be an in-career job change -> require explicit review.
        return "MANUAL_REVIEW"

    # Same club as target career:
    if in_slot is not None and in_slot in other_slots and in_slot != target_slot:
        return "REJECTED_WRONG_SCOPE"
    if target_club in other_clubs:
        # Two careers share the exact same club and manager; require exact distinct manual slot match.
        if target_slot is not None and in_slot == target_slot and target_slot not in other_slots:
            return "SCOPE_MATCHED"
        return "MANUAL_REVIEW"
    # Club uniquely identifies this career; keep different manual backup slots from silently mixing.
    if target_slot is not None and in_slot is not None and in_slot != target_slot:
        return "MANUAL_REVIEW"
    return "SCOPE_MATCHED"
