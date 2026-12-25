from __future__ import annotations

"""Compact, idempotent snapshot history for semantic Scoutlas reports."""

import hashlib
import json
import os
import sqlite3
import tempfile
import threading
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from collections.abc import Mapping
from typing import Any

from .errors import ContainerError
from .storage import ensure_free_space, readonly_uri
from .identity import IDENTITY_FIELDS, hashable_identity, identity_from_player
from .migration import ensure_migrations
from . import shared_texts
from .semantic import field_evidence_for_fields
from .workspace import _sqlite_backup


def classify_managed_roster_status(
    current_team_id: Any,
    managed_club_id: Any,
    is_on_loan: Any,
    loan_status: str | None,
    parent_club_id: Any,
    parent_club_status: str | None,
    previous_status: str | None = None,
    previous_parent_club_id: Any = None,
    *,
    loan_end_date: str | None = None,
    career_date: str | None = None,
    scouted: bool = False,
) -> str:
    """Classify managed-club membership from explicit team and loan evidence.

    ``previous_status`` and ``previous_parent_club_id`` are intentionally
    optional so older callers retain the original contract.  They provide the
    one historical transition that cannot be reconstructed from the current
    ZrAO row alone: a verified managed-club loan returning to its parent.
    """

    current_verified = isinstance(current_team_id, int)
    parent_verified = parent_club_status == "VERIFIED" and isinstance(parent_club_id, int)

    if current_team_id == 112263:
        return "SCOUTED" if scouted else "YOUTH_SQUAD"

    previous_parent_verified = isinstance(previous_parent_club_id, int)
    if (
        previous_status == "LOANED_IN"
        and current_verified
        and current_team_id != managed_club_id
        and previous_parent_verified
        and current_team_id == previous_parent_club_id
    ):
        return "RETURNED_TO_PARENT"

    effective_is_on_loan = is_on_loan
    effective_loan_status = loan_status

    if effective_loan_status != "VERIFIED" or effective_is_on_loan is None:
        if parent_verified:
            if loan_end_date and career_date:
                effective_is_on_loan = bool(loan_end_date >= career_date)
                effective_loan_status = "VERIFIED"
            elif parent_club_id == managed_club_id and current_verified and current_team_id != managed_club_id:
                effective_is_on_loan = True
                effective_loan_status = "VERIFIED"
            elif parent_club_id != managed_club_id and current_verified and current_team_id == managed_club_id:
                effective_is_on_loan = False
                effective_loan_status = "VERIFIED"

    if effective_loan_status == "VERIFIED" and effective_is_on_loan is True:
        if not parent_verified:
            return "CONFLICTING_EVIDENCE"
        if not current_verified:
            return "UNKNOWN"
        if current_team_id == managed_club_id:
            return "CONFLICTING_EVIDENCE" if parent_club_id == managed_club_id else "LOANED_IN"
        return "LOANED_OUT" if parent_club_id == managed_club_id else "TRANSFERRED"

    if effective_loan_status == "VERIFIED" and effective_is_on_loan is False:
        if parent_verified and current_team_id == managed_club_id and parent_club_id != managed_club_id:
            return "ACTIVE"
        if not current_verified:
            return "UNKNOWN"
        return "ACTIVE" if current_team_id == managed_club_id else "TRANSFERRED"

    # Team membership is independently known even when ownership/loan type is not.
    if current_verified:
        return "ACTIVE" if current_team_id == managed_club_id else "TRANSFERRED"
    return "UNKNOWN"


def _snapshot_player_loan_row(
    connection: sqlite3.Connection,
    snapshot_id: int,
    player_id: int,
) -> dict[str, Any] | None:
    """Read only the team/loan evidence needed by history classification."""

    version_columns = {row[1] for row in connection.execute("PRAGMA table_info(player_versions)")}
    if "field_evidence_json" not in version_columns:
        return None
    shared_texts.load(connection)
    row = connection.execute(
        """
        SELECT pv.links_json, pv.field_evidence_json
        FROM snapshot_players AS sp
        JOIN player_versions AS pv
          ON pv.player_id IS sp.player_id AND pv.content_hash = sp.content_hash
        WHERE sp.snapshot_id = ? AND sp.player_id = ?
        ORDER BY sp.occurrence_key
        LIMIT 1
        """,
        (snapshot_id, player_id),
    ).fetchone()
    if row is None:
        return None
    evidence = _decode_field_evidence(row[1], {}, {}, compact_evidence=True)
    return {
        "links": json.loads(row[0] or "[]"),
        "field_evidence": evidence,
    }


def historical_returned_parents(
    connection: sqlite3.Connection,
    career_id: int | None,
    branch_id: int | None,
    snapshot_id: int,
    player_ids: set[int],
    managed_club_id: int,
) -> dict[int, int]:
    """Find verified managed-loan returns within one career/branch.

    This is read-only and deliberately follows snapshot evidence rather than
    trusting a potentially stale ``career_roster_history.status`` value.
    The returned mapping contains only players whose latest observed
    post-loan club still matches the known parent club.
    """

    if not player_ids or career_id is None:
        return {}
    shared_texts.load(connection)
    # One bounded join instead of player_count * snapshot_count point queries.
    # Import previously called this for the entire world roster (~250k queries).
    rows_by_player: dict[int, list[dict[str, Any]]] = {}
    for row in connection.execute(
        "SELECT sp.player_id, sp.snapshot_id, pv.links_json, pv.field_evidence_json, "
        "COUNT(*) OVER (PARTITION BY sp.snapshot_id, sp.player_id) AS occurrences "
        "FROM snapshots s JOIN snapshot_players sp ON sp.snapshot_id=s.snapshot_id "
        "JOIN player_versions pv ON pv.player_id IS sp.player_id AND pv.content_hash=sp.content_hash "
        "WHERE s.career_id=? AND s.branch_id IS ? AND s.snapshot_id<=? "
        "AND sp.player_id IN (SELECT value FROM json_each(?)) "
        "AND (pv.field_evidence_json LIKE '%\"value\":\"ON_LOAN\"%' "
        "OR pv.field_evidence_json LIKE '%\"value\": \"ON_LOAN\"%') ORDER BY sp.snapshot_id",
        (career_id, branch_id, snapshot_id, json.dumps(sorted(player_ids))),
    ):
        if row[0] not in player_ids or row[4] != 1:
            continue
        evidence = _decode_field_evidence(row[3], {}, {}, compact_evidence=True)
        loan = evidence.get('loan_status', {})
        if loan.get('status') == 'VERIFIED' and loan.get('value') == 'ON_LOAN':
            rows_by_player.setdefault(row[0], [])
    # Normally empty with ZrAO-only evidence. Fetch chronological transitions
    # only for independently proven loans, never for every player in the world.
    if not rows_by_player:
        return {}
    ids = sorted(rows_by_player)
    for offset in range(0, len(ids), 400):
        batch = ids[offset:offset + 400]
        for row in connection.execute(
            "SELECT sp.player_id, pv.links_json, pv.field_evidence_json, "
            "COUNT(*) OVER (PARTITION BY sp.snapshot_id, sp.player_id) "
            "FROM snapshots s JOIN snapshot_players sp ON sp.snapshot_id=s.snapshot_id "
            "JOIN player_versions pv ON pv.player_id IS sp.player_id AND pv.content_hash=sp.content_hash "
            "WHERE s.career_id=? AND s.branch_id IS ? AND s.snapshot_id<=? "
            f"AND sp.player_id IN ({','.join('?' for _ in batch)}) ORDER BY sp.snapshot_id",
            (career_id, branch_id, snapshot_id, *batch),
        ):
            rows_by_player[row[0]].append({
                'links': json.loads(row[1]),
                'field_evidence': _decode_field_evidence(row[2], {}, {}, compact_evidence=True) if row[3] == 1 else {},
            })
    result: dict[int, int] = {}
    for player_id, player_rows in rows_by_player.items():
        active_loan_parent: int | None = None
        returned_parent: int | None = None
        for row in player_rows:
            if not row:
                continue
            links = row.get("links") or []
            primary_link = links[0] if links else {}
            current_team_id = primary_link.get("team_id")
            evidence = row.get("field_evidence") or {}
            loan_item = evidence.get("loan_status") if isinstance(evidence.get("loan_status"), dict) else {}
            parent_item = evidence.get("parent_club_id") if isinstance(evidence.get("parent_club_id"), dict) else {}
            is_on_loan = (
                loan_item.get("value") == "ON_LOAN"
                if loan_item.get("status") == "VERIFIED" else None
            )
            parent_club_id = parent_item.get("value")
            parent_verified = parent_item.get("status") == "VERIFIED" and isinstance(parent_club_id, int)
            if (
                current_team_id == managed_club_id
                and is_on_loan is True
                and parent_verified
                and parent_club_id != managed_club_id
            ):
                active_loan_parent = parent_club_id
                returned_parent = None
                continue
            if active_loan_parent is not None and current_team_id != managed_club_id:
                returned_parent = active_loan_parent if current_team_id == active_loan_parent else None
                active_loan_parent = None
            elif returned_parent is not None and current_team_id != returned_parent:
                returned_parent = None
        if returned_parent is not None:
            result[player_id] = returned_parent
    return result


def club_scope(connection, career_id, branch_id, club_id):
    """Tenure scope of one club inside a career that has had (or is about to have) more than one club.

    Returns None for single-club careers, so they behave exactly as before. Otherwise the tenure ids of
    ``club_id`` and the snapshot ranges they cover (the first tenure also owns the snapshots before it started).
    """
    if connection is None or career_id is None or club_id is None:
        return None
    rows = connection.execute(
        'SELECT tenure_id, club_id, start_snapshot_id, end_snapshot_id FROM career_club_tenures '
        'WHERE career_id=? AND branch_id IS ? ORDER BY start_snapshot_id', (career_id, branch_id)).fetchall()
    if len({r[1] for r in rows} | {club_id}) < 2:
        return None
    ranges = []
    for index, row in enumerate(rows):
        if row[1] == club_id:
            ranges.append((0 if index == 0 else row[2], row[3]))
    return {'tenure_ids': {r[0] for r in rows if r[1] == club_id}, 'ranges': ranges}


def snapshot_in_scope(scope, snapshot_id):
    return any(snapshot_id is not None and snapshot_id >= lo and (hi is None or snapshot_id <= hi)
               for lo, hi in scope['ranges'])


def recover_roster_history(connection, career_id, branch_id, snapshot_id, managed_club_id, stored):
    """Recover the union of observed members, including pre-migration saves.

    Read-only and bounded by the selected snapshot. No later snapshot or other
    branch can supply membership or overwrite the selected historical view.
    """
    scope = club_scope(connection, career_id, branch_id, managed_club_id)
    if scope is not None:
        # Another club's players are not this club's records, even if they are in the same career.
        stored = [r for r in stored if r.get('tenure_id') is None or r.get('tenure_id') in scope['tenure_ids']]
    result = {r['player_id']: dict(r) for r in stored
              if r.get('first_seen_snapshot_id') is not None
              and r['first_seen_snapshot_id'] <= snapshot_id}
    if career_id is None:
        return list(result.values())
    from .managed_club import resolve_managed_club_source
    # Historical membership uses the SAME rule for each immutable source.
    # Never sweep the global youth pool or reuse today's club for past jobs.
    observed = []
    snapshots = connection.execute(
        'SELECT snapshot_id,career_date,snapshot_path,source_sha256 FROM snapshots '
        'WHERE career_id=? AND branch_id IS ? AND snapshot_id<=? ORDER BY snapshot_id',
        (career_id, branch_id, snapshot_id)).fetchall()
    for sid, day, path, source_hash in snapshots:
        proof = resolve_managed_club_source(path, source_hash)
        if scope is not None and proof.get('status') == 'VERIFIED_CANDIDATE' and proof.get('club_id') != managed_club_id:
            continue
        members = set(proof.get('current_youth_player_ids') or [])
        if proof.get('status') == 'VERIFIED_CANDIDATE':
            members.update(proof.get('current_senior_player_ids') or [])
        if not members:
            continue
        observed.extend(connection.execute(
            'SELECT sp.player_id,?, ?,pv.display_name,pv.fields_json,pv.links_json '
            'FROM snapshot_players sp JOIN player_versions pv '
            'ON pv.player_id IS sp.player_id AND pv.content_hash=sp.content_hash '
            'WHERE sp.snapshot_id=? AND sp.player_id IN (SELECT value FROM json_each(?))',
            (sid, day, sid, json.dumps(sorted(members)))).fetchall())
    mini_columns = {r[1] for r in connection.execute('PRAGMA table_info(mini_updates)')}
    if {'source_path', 'source_sha256', 'patch_date'} <= mini_columns:
        selected_day = snapshots[-1][1] if snapshots else None
        for sid, day, path, source_hash in connection.execute(
            "SELECT previous_snapshot_id,patch_date,source_path,source_sha256 FROM mini_updates "
            "WHERE career_id=? AND branch_id IS ? AND previous_snapshot_id<=? AND status='APPLIED' "
            "AND patch_date_status='VERIFIED' ORDER BY patch_date,mini_update_id",
            (career_id, branch_id, snapshot_id)):
            if sid != snapshot_id and selected_day and day > selected_day:
                continue
            proof = resolve_managed_club_source(path, source_hash)
            if scope is not None and proof.get('status') == 'VERIFIED_CANDIDATE' and proof.get('club_id') != managed_club_id:
                continue
            members = set(proof.get('current_youth_player_ids') or [])
            if proof.get('status') == 'VERIFIED_CANDIDATE':
                members.update(proof.get('current_senior_player_ids') or [])
            if not members:
                continue
            observed.extend(connection.execute(
                'SELECT sp.player_id,?,?,pv.display_name,pv.fields_json,pv.links_json '
                'FROM snapshot_players sp JOIN player_versions pv '
                'ON pv.player_id IS sp.player_id AND pv.content_hash=sp.content_hash '
                'WHERE sp.snapshot_id=? AND sp.player_id IN (SELECT value FROM json_each(?))',
                (sid, day, sid, json.dumps(sorted(members)))).fetchall())
    observed.sort(key=lambda row: (row[1], row[2] or ''))
    for row in observed:
        pid, sid, day, name, raw_fields, raw_links = row
        fields, links = json.loads(raw_fields), json.loads(raw_links)
        item = result.setdefault(pid, {'player_id': pid, 'status': 'NOT_VISIBLE'})
        if item.get('first_seen_snapshot_id') is None or sid < item['first_seen_snapshot_id']:
            item['first_seen_snapshot_id'], item['first_seen_career_date'] = sid, day
        # Reconstruct historical metrics from the selected time horizon, not
        # the mutable roster table's latest values.
        item.update(display_name=name, last_seen_in_club_snapshot_id=sid,
                    last_seen_in_club_career_date=day, last_known_overall=fields.get('overall_rating'),
                    last_known_potential=fields.get('potential'),
                    last_known_position=fields.get('preferred_position_1_label'),
                    birthdate=fields.get('birthdate'), contract_year=fields.get('contract_year'))
        item['current_team_id'] = None
        item['current_team_name'] = None
        item['status'], item['departure_type'] = 'NOT_VISIBLE', None
    return list(result.values())


_canonical = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode


_COMPACT_EVIDENCE_FIELDS = {
    "loan_status", "parent_club_id", "loan_end_date", "club_contract", "weekly_wage", "nationality",
    "reference_club", "reference_league", "reference_league_raw", "gender",
}


def _decode_field_evidence(
    raw_evidence: str | bytes | None,
    fields: Mapping[str, Any],
    field_status: Mapping[str, Any],
    *,
    compact_evidence: bool = False,
) -> dict[str, dict[str, Any]]:
    """Decode stored field evidence through one canonical reader.

    Formats 2 and 3 store only custom evidence; 3 keeps its repeating texts in ``shared_texts``.
    Both the catalog and profile paths must unpack that ``custom`` object before
    deriving loan state; otherwise the profile path silently treats a stored
    ON_LOAN value as absent.  Compact mode keeps only the fields needed for
    roster/history classification, while full mode restores the manifest
    evidence and overlays all custom entries.
    """
    if not raw_evidence:
        return {} if compact_evidence else field_evidence_for_fields(fields, field_status)
    try:
        parsed = json.loads(raw_evidence)
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    if parsed.get("_fmt") in {2, 3}:
        if parsed["_fmt"] == 3:
            custom, default_prov = shared_texts.read_evidence(
                parsed, fields, _COMPACT_EVIDENCE_FIELDS if compact_evidence else None)
        else:
            custom, default_prov = parsed.get("custom") or {}, parsed.get("_prov")
            if not isinstance(custom, dict):
                custom = {}
        if compact_evidence:
            evidence = {
                key: value for key, value in custom.items()
                if key in _COMPACT_EVIDENCE_FIELDS and isinstance(value, dict)
            }
            _downgrade_unverified_loan_presence(evidence)
            return evidence
        evidence = field_evidence_for_fields(fields, field_status)
        if isinstance(default_prov, str) and default_prov:
            for item in evidence.values():
                if isinstance(item, dict):
                    item["provenance"] = default_prov
        evidence.update({key: value for key, value in custom.items() if isinstance(value, dict)})
        _downgrade_unverified_loan_presence(evidence)
        return evidence
    if compact_evidence:
        evidence = {
            key: value for key, value in parsed.items()
            if key in _COMPACT_EVIDENCE_FIELDS and isinstance(value, dict)
        }
        _downgrade_unverified_loan_presence(evidence)
        return evidence
    evidence = {key: value for key, value in parsed.items() if isinstance(value, dict)}
    _downgrade_unverified_loan_presence(evidence)
    return evidence


def _downgrade_unverified_loan_presence(evidence: dict[str, dict[str, Any]]) -> None:
    """Keep legacy ZrAO-only loan claims fail-closed at read time if unverified.

    Preserves parent_club_id and loan_end_date for active-loan evaluation.
    """
    item = evidence.get("loan_status")
    if not isinstance(item, dict):
        return
    source = str(item.get("source") or "")
    independent = item.get("independent_status") or item.get("independent_evidence") or evidence.get("loan_end_date")
    if "ZrAO" in source and not independent and not evidence.get("parent_club_id"):
        evidence["loan_status"] = {
            **item,
            "value": None,
            "status": "UNKNOWN",
            "reason": "ZrAO presence alone does not independently prove an active loan.",
        }


_STANDARD_EVIDENCE_KEYS = frozenset({"value", "status", "source", "provenance"})


@lru_cache(maxsize=None)
def _standard_source(name: str) -> str | None:
    """Evidence source of a manifest field; None when the field has no standard evidence."""
    return field_evidence_for_fields({name: 0}).get(name, {}).get("source")


# Club-contract coverage belongs to one save, not to the player: it is stored, but does not make a new version.
_SAVE_ONLY_EVIDENCE = ("weekly_wage", "club_contract")


def _encode_compact_evidence(player: dict[str, Any]) -> tuple[str, str]:
    """Encode field_evidence in compact schema format 3: (text to store, text that identifies the player version).

    Retains custom/overridden evidence (e.g. loan_status, parent_club_id, weekly_wage, club_contract,
    nationality, or non-standard sources/statuses/details); standard manifest evidence is left out because
    the reader rebuilds it. Detects shared provenance (e.g. FC27 SAVE_DERIVED) so standard fields never
    count as custom.
    """
    field_evidence = player.get("field_evidence", {})
    fields = player.get("fields", {})
    field_status = player.get("field_status", {})
    sources = {key: _standard_source(key) for key in fields}
    if "join_date" not in fields and isinstance(fields.get("join_date_lilian_day"), int):
        sources["join_date"] = _standard_source("join_date")     # the reader derives it from the stored day

    # Detect dominant provenance among standard fields (FC27 uses SAVE_DERIVED).
    prov_counts: dict[str, int] = {}
    for key, source in sources.items():
        ev = field_evidence.get(key) if source else None
        if isinstance(ev, dict) and isinstance(ev.get("provenance"), str):
            prov_counts[ev["provenance"]] = prov_counts.get(ev["provenance"], 0) + 1
    default_prov = max(prov_counts, key=prov_counts.get) if prov_counts else "SAVE"

    custom: dict[str, Any] = {}
    for key, ev in field_evidence.items():
        if not isinstance(ev, dict):
            continue
        source = sources.get(key)
        if source and ev.get("source") == source and ev.get("provenance") == default_prov and _STANDARD_EVIDENCE_KEYS.issuperset(ev):
            status = field_status.get(key) or field_evidence_for_fields(fields, field_status)[key]["status"]
            if ev.get("status") == status:
                continue
        custom[key] = ev
    save_only = {key: custom.pop(key) for key in _SAVE_ONLY_EVIDENCE if key in custom}
    return shared_texts.pack_evidence(custom, save_only, default_prov if default_prov != "SAVE" else None, fields)


def _content_hash(player: dict[str, Any]) -> tuple[str, str, str, str, str, str]:
    fields_json = _canonical(player.get("fields", {}))
    links_json = "[" + ",".join(sorted(map(_canonical, player.get("links", [])))) + "]"
    field_status_json = _canonical(player.get("field_status", {}))
    identity = identity_from_player(player)
    evidence_json, version_evidence = _encode_compact_evidence(player)
    # Everything that is stored for this player, except the evidence that belongs to one save.
    payload = "\n".join((fields_json, links_json, field_status_json, version_evidence, _canonical(hashable_identity(identity))))
    return (
        hashlib.sha256(payload.encode("utf-8")).hexdigest(),
        fields_json,
        links_json,
        shared_texts.pack_status(field_status_json),
        evidence_json,
        _canonical(identity),
    )


# The rows an import has just read back, for the screens that are prepared right after it. Taken once, never kept.
_fresh_rows: dict[tuple[str, int, str], dict[str, dict[str, Any]]] = {}
_FRESH_SECONDS = 120


def _fresh_key(connection: sqlite3.Connection, snapshot_id: int) -> tuple[str, int, str]:
    path = connection.execute("PRAGMA database_list").fetchone()[2]
    row = connection.execute("SELECT source_sha256 FROM snapshots WHERE snapshot_id = ?", (snapshot_id,)).fetchone()
    return os.path.normcase(os.path.realpath(path)), snapshot_id, str(row[0]) if row else ""


def _offer_rows(connection: sqlite3.Connection, rows_by_snapshot: dict[int, dict[str, dict[str, Any]]]) -> None:
    for snapshot_id, rows in rows_by_snapshot.items():
        _fresh_rows[_fresh_key(connection, snapshot_id)] = rows
    timer = threading.Timer(_FRESH_SECONDS, _fresh_rows.clear)
    timer.daemon = True
    timer.start()


def take_snapshot_rows(connection: sqlite3.Connection, snapshot_id: int) -> dict[str, dict[str, Any]]:
    """Rows with compact evidence; the caller may change them. Read from the database unless an import just did."""
    rows = _fresh_rows.pop(_fresh_key(connection, snapshot_id), None) if _fresh_rows else None
    if rows is None:
        return _snapshot_rows(connection, snapshot_id, compact_evidence=True)
    # The import may still be writing its comparison from these objects.
    return {key: {**row, "fields": dict(row["fields"]), "links": [dict(link) for link in row["links"]],
                  "field_status": dict(row["field_status"]),
                  "field_evidence": {name: dict(item) for name, item in row["field_evidence"].items()}}
            for key, row in rows.items()}


def _occurrences(players: list[dict[str, Any]]) -> list[tuple[str, int | None, int, dict[str, Any]]]:
    counters: dict[int | None, int] = {}
    result: list[tuple[str, int | None, int, dict[str, Any]]] = []
    for ordinal, player in enumerate(players):
        raw_id = player.get("player_id")
        player_id = raw_id if isinstance(raw_id, int) else None
        occurrence = counters.get(player_id, 0)
        counters[player_id] = occurrence + 1
        key = f"{player_id if player_id is not None else 'unknown'}:{occurrence}"
        result.append((key, player_id, occurrence, player))
    return result


def _init_schema(connection: sqlite3.Connection) -> None:
    """Create the base schema and apply versioned migrations atomically.

    ``executescript`` implicitly commits before running its script.  That made
    a failed v003 migration capable of leaving the base schema persisted while
    the migration was only half applied.  Keep every DDL statement on the same
    connection transaction instead; SQLite DDL is transactional when issued
    through ``execute``.
    """
    connection.execute("PRAGMA foreign_keys = ON")
    savepoint = "history_schema"
    connection.execute(f"SAVEPOINT {savepoint}")
    try:
        for statement in (
            """
            CREATE TABLE IF NOT EXISTS snapshots (
            snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_sha256 TEXT NOT NULL UNIQUE,
            source_path TEXT NOT NULL,
            snapshot_path TEXT NOT NULL,
            imported_at TEXT NOT NULL,
            career_date TEXT,
            schema_version TEXT,
            game_data_sha256 TEXT,
            game_data_name_count INTEGER,
            game_data_team_count INTEGER,
            player_count INTEGER NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS player_versions (
            version_id INTEGER PRIMARY KEY AUTOINCREMENT,
            player_id INTEGER,
            content_hash TEXT NOT NULL,
            display_name TEXT,
            name_status TEXT NOT NULL,
            fields_json TEXT NOT NULL,
            links_json TEXT NOT NULL,
            field_status_json TEXT NOT NULL,
            identity_json TEXT,
            field_evidence_json TEXT,
            UNIQUE(player_id, content_hash)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS snapshot_players (
            snapshot_id INTEGER NOT NULL,
            occurrence_key TEXT NOT NULL,
            player_id INTEGER,
            occurrence INTEGER NOT NULL,
            content_hash TEXT NOT NULL,
            PRIMARY KEY(snapshot_id, occurrence_key),
            FOREIGN KEY(snapshot_id) REFERENCES snapshots(snapshot_id) ON DELETE CASCADE
            )
            """,
            shared_texts.TABLE,
            "CREATE INDEX IF NOT EXISTS snapshot_players_player_idx ON snapshot_players(player_id)",
            "CREATE INDEX IF NOT EXISTS snapshot_players_hash_idx ON snapshot_players(content_hash)",
            "CREATE INDEX IF NOT EXISTS player_versions_player_idx ON player_versions(player_id)",
        ):
            connection.execute(statement)
        columns = {row[1] for row in connection.execute("PRAGMA table_info(snapshots)")}
        if "schema_version" not in columns:
            connection.execute("ALTER TABLE snapshots ADD COLUMN schema_version TEXT")
        if "game_data_name_count" not in columns:
            connection.execute("ALTER TABLE snapshots ADD COLUMN game_data_name_count INTEGER")
        if "game_data_team_count" not in columns:
            connection.execute("ALTER TABLE snapshots ADD COLUMN game_data_team_count INTEGER")
        version_columns = {row[1] for row in connection.execute("PRAGMA table_info(player_versions)")}
        if "field_status_json" not in version_columns:
            connection.execute("ALTER TABLE player_versions ADD COLUMN field_status_json TEXT NOT NULL DEFAULT '{}'")
        if "identity_json" not in version_columns:
            connection.execute("ALTER TABLE player_versions ADD COLUMN identity_json TEXT")
        if "field_evidence_json" not in version_columns:
            connection.execute("ALTER TABLE player_versions ADD COLUMN field_evidence_json TEXT")
        ensure_migrations(connection)
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
    except Exception:
        connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
        raise


def _backup_before_identity_migration(destination: Path) -> Path | None:
    """Create one verified SQLite backup before any persisted migration."""

    if not destination.is_file():
        return None
    source = sqlite3.connect(readonly_uri(destination), uri=True)
    try:
        columns = {row[1] for row in source.execute("PRAGMA table_info(player_versions)")}
        if not columns:
            return None
        career_columns = {row[1] for row in source.execute("PRAGMA table_info(careers)")}
        branch_columns = {row[1] for row in source.execute("PRAGMA table_info(branches)")}
        if "gender_scope" not in career_columns or "gender_scope" not in branch_columns:
            backup = destination.with_name(f"{destination.name}.pre-scope-v1.backup")
            backup_label = "Scope migration"
        elif "identity_json" not in columns:
            backup = destination.with_name(f"{destination.name}.pre-identity-v1.backup")
            backup_label = "Identity migration"
        elif "field_evidence_json" not in columns:
            backup = destination.with_name(f"{destination.name}.pre-evidence-v1.backup")
            backup_label = "Evidence migration"
        else:
            return None
        if backup.is_file():
            return backup
        backup.parent.mkdir(parents=True, exist_ok=True)
        ensure_free_space(backup.parent, destination.stat().st_size)
        fd, temporary = tempfile.mkstemp(prefix=f".{backup.name}.", suffix=".partial", dir=backup.parent)
        os.close(fd)
        Path(temporary).unlink(missing_ok=True)
        try:
            target = sqlite3.connect(temporary)
            try:
                source.backup(target)
                check = target.execute("PRAGMA integrity_check").fetchone()
                if not check or check[0] != "ok":
                    raise ContainerError(f"{backup_label} backup failed SQLite integrity_check")
            finally:
                target.close()
            Path(temporary).replace(backup)
        finally:
            Path(temporary).unlink(missing_ok=True)
        return backup
    finally:
        source.close()


def _backup_before_schema_migration(destination: Path) -> Path | None:
    """Make one recoverable backup before the first versioned schema upgrade."""

    if not destination.is_file():
        return None
    backup = destination.with_name(f"{destination.name}.pre-schema-v003.backup")
    if backup.is_file():
        return backup
    # Older releases already created a verified pre-scope copy.  Reuse it as
    # the recoverable checkpoint instead of copying a large DB a second time.
    legacy_backup = destination.with_name(f"{destination.name}.pre-scope-v1.backup")
    if legacy_backup.is_file():
        return legacy_backup
    backup.parent.mkdir(parents=True, exist_ok=True)
    ensure_free_space(backup.parent, destination.stat().st_size)
    fd, temporary = tempfile.mkstemp(
        prefix=f".{backup.name}.", suffix=".partial", dir=backup.parent
    )
    os.close(fd)
    Path(temporary).unlink(missing_ok=True)
    source = sqlite3.connect(readonly_uri(destination), uri=True)
    try:
        target = sqlite3.connect(temporary)
        try:
            source.backup(target)
            check = target.execute("PRAGMA integrity_check").fetchone()
            if not check or check[0] != "ok":
                raise ContainerError("Schema migration backup failed SQLite integrity_check")
        finally:
            target.close()
        Path(temporary).replace(backup)
    finally:
        source.close()
        Path(temporary).unlink(missing_ok=True)
    return backup


def ensure_history_schema(destination: Path) -> list[str]:
    """Open the application DB, migrate it once, and commit atomically.

    This is intentionally separate from the save reader: only the local
    history DB is opened writable.  A pre-migration DB receives a verified
    backup before v001/v002/v003 are applied; a repeated call is a no-op.
    """

    destination = destination.expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    pending = False
    if destination.is_file():
        probe = sqlite3.connect(readonly_uri(destination), uri=True)
        try:
            tables = {row[0] for row in probe.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )}
            if "schema_migrations" not in tables:
                pending = True
            else:
                applied = {row[0] for row in probe.execute("SELECT version FROM schema_migrations")}
                pending = not {"v001", "v002", "v003"}.issubset(applied)
        finally:
            probe.close()
    backup = _backup_before_schema_migration(destination) if pending else None
    connection = sqlite3.connect(destination)
    try:
        _init_schema(connection)
        migrations = [row[0] for row in connection.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        )]
        connection.commit()
        return migrations
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


@contextmanager
def _history_write_transaction(destination: Path):
    """Yield one writable connection with one atomic payload transaction."""

    connection = sqlite3.connect(destination)
    try:
        # Schema initialization is a startup concern and may use its own
        # savepoints. The canonical snapshot payload begins only after it has
        # completed successfully.
        _init_schema(connection)
        if connection.in_transaction:
            raise ContainerError("History schema initialization left a transaction open")
        # One snapshot touches index pages all over a multi-GB file. SQLite's 2 MB default page
        # cache keeps rewriting them; this only uses memory (up to 256 MB) until the connection closes.
        connection.execute("PRAGMA cache_size = -262144")
        connection.execute("BEGIN IMMEDIATE")
        try:
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
    finally:
        connection.close()


def _snapshot_rows(
    connection: sqlite3.Connection,
    snapshot_id: int,
    *,
    compact_evidence: bool = False,
) -> dict[str, dict[str, Any]]:
    # The server opens history read-only, so it cannot run migrations just to
    # read an older database.  Treat the optional field-status column as an
    # empty status map until the next writable import upgrades the schema.
    version_columns = {row[1] for row in connection.execute("PRAGMA table_info(player_versions)")}
    status_expression = "pv.field_status_json" if "field_status_json" in version_columns else "'{}'"
    identity_expression = "pv.identity_json" if "identity_json" in version_columns else "NULL"
    evidence_expression = "pv.field_evidence_json" if "field_evidence_json" in version_columns else "NULL"
    shared_texts.load(connection)
    rows = connection.execute(
        f"""
        SELECT sp.occurrence_key, sp.player_id, sp.content_hash,
               pv.display_name, pv.name_status, pv.fields_json, pv.links_json,
               {status_expression} AS field_status_json,
               {identity_expression} AS identity_json,
               {evidence_expression} AS field_evidence_json
        FROM snapshot_players AS sp
        JOIN player_versions AS pv
          ON pv.player_id IS sp.player_id AND pv.content_hash = sp.content_hash
        WHERE sp.snapshot_id = ?
        """,
        (snapshot_id,),
    ).fetchall()
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        fields = json.loads(row[5])
        field_status = shared_texts.read_status(row[7])
        field_evidence = _decode_field_evidence(
            row[9], fields, field_status, compact_evidence=compact_evidence,
        )

        item = {
            "occurrence_key": row[0],
            "player_id": row[1],
            "content_hash": row[2],
            "display_name": row[3],
            "name_status": row[4],
            "fields": fields,
            "links": json.loads(row[6]),
            "field_status": field_status,
            "field_evidence": field_evidence,
            "field_evidence_compact": compact_evidence,
        }
        identity = json.loads(row[8]) if row[8] else {}
        item.update({key: identity.get(key) for key in IDENTITY_FIELDS})
        # Old snapshots retain their prior display/status until their immutable
        # source is explicitly re-enriched with a matching game-data bundle.
        item["display_name"] = identity.get("display_name") or row[3]
        item["name_status"] = identity.get("name_resolution_status") or row[4]
        result[row[0]] = item
    return result


def _player_label(row: dict[str, Any]) -> str | None:
    return row.get("display_name") or (
        str(row["player_id"]) if row.get("player_id") is not None else None
    )


def _enrichment_score(player: dict[str, Any]) -> int:
    """Count independently resolved identity labels without scoring core fields."""

    score = 1 if player.get("name_status") == "VERIFIED" else 0
    score += sum(1 for link in player.get("links", []) if link.get("team_name"))
    return score


DIFF_LOGIC_VERSION = 2


def is_international_link(link: Any) -> bool:
    return isinstance(link, dict) and str(link.get("league_name") or "").startswith("International")


def team_membership(links: Any) -> frozenset:
    """Club membership as a set of team ids, for detecting real team changes.

    National-team call-ups and per-link details (jersey, squad position) are
    not club changes.  Measured on two real FC27 saves: 2,081 "team changes"
    were 1,466 national-team links appearing or disappearing, 611 links with
    unchanged team ids, and only 4 real club changes.  A player whose only
    links are international keeps them so a change there is still seen.
    """

    club: set = set()
    every: set = set()
    for link in links or []:
        if not isinstance(link, dict) or link.get("team_id") is None:
            continue
        every.add(link["team_id"])
        if not is_international_link(link):
            club.add(link["team_id"])
    return frozenset(club or every)


def _diff(previous: dict[str, dict[str, Any]], current: dict[str, dict[str, Any]]) -> dict[str, Any]:
    previous_keys = set(previous)
    current_keys = set(current)
    new_keys = sorted(current_keys - previous_keys)
    missing_keys = sorted(previous_keys - current_keys)
    changed_keys = sorted(
        key for key in previous_keys & current_keys
        if previous[key]["content_hash"] != current[key]["content_hash"]
    )
    changes: list[dict[str, Any]] = []
    ovr_changes = potential_changes = team_changes = 0
    for key in changed_keys:
        before = previous[key]
        after = current[key]
        field_changes: dict[str, dict[str, Any]] = {}
        for field_name in sorted(set(before["fields"]) | set(after["fields"])):
            old = before["fields"].get(field_name)
            new = after["fields"].get(field_name)
            if old != new:
                field_changes[field_name] = {"before": old, "after": new}
                if field_name == "overall_rating":
                    ovr_changes += 1
                if field_name == "potential":
                    potential_changes += 1
        team_changed = team_membership(before["links"]) != team_membership(after["links"])
        if team_changed:
            team_changes += 1
        changes.append({
            "occurrence_key": key,
            "player_id": after.get("player_id"),
            "name": _player_label(after) or _player_label(before),
            "fields_before": before["fields"],
            "fields_after": after["fields"],
            "field_changes": field_changes,
            "links_before": before["links"],
            "links_after": after["links"],
            "team_changed": team_changed,
            "status": "VERIFIED" if field_changes or team_changed else "UNKNOWN",
        })
    new_players = [
        {"occurrence_key": key, "player_id": current[key].get("player_id"), "name": _player_label(current[key]),
         "fields": current[key]["fields"], "links": current[key]["links"]}
        for key in new_keys
    ]
    disappeared = [
        {"occurrence_key": key, "player_id": previous[key].get("player_id"), "name": _player_label(previous[key]),
         "fields": previous[key]["fields"], "links": previous[key]["links"]}
        for key in missing_keys
    ]
    return {
        "status": "diff_supported",
        "diff_logic_version": DIFF_LOGIC_VERSION,
        "previous_snapshot_available": bool(previous),
        "summary": {
            "new_players": len(new_players),
            "disappeared_players": len(disappeared),
            "changed_players": len(changes),
            "overall_rating_changes": ovr_changes,
            "potential_changes": potential_changes,
            "team_link_changes": team_changes,
        },
        "new_players": new_players,
        "disappeared_players": disappeared,
        "changed_players": changes,
        "retirement_status": "UNKNOWN: disappearance is not independently verified as retirement",
    }


def write_history_snapshot(
    report: dict[str, Any],
    destination: Path,
    *,
    career_date: str | None = None,
    career_date_source: str | None = None,
    career_date_status: str | None = None,
    career_date_original: str | None = None,
    career_date_correction_reason: str | None = None,
    career_id: int | None = None,
    branch_id: int | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Insert a semantic report and return an idempotent previous/current diff."""

    if report.get("status") != "semantic_supported":
        raise ContainerError("Only a semantic-supported report can be stored in history")
    if (career_id is None) != (branch_id is None):
        raise ContainerError(
            "career_id and branch_id must be provided together or both omitted"
        )
    source_hash = str(report["source_sha256"])
    destination = destination.expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    _backup_before_identity_migration(destination)

    source_already_stored = False
    if career_id is not None and destination.is_file():
        probe = sqlite3.connect(
            readonly_uri(destination), uri=True
        )
        try:
            snapshots_table = probe.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'snapshots'"
            ).fetchone()
            if snapshots_table:
                source_already_stored = probe.execute(
                    "SELECT 1 FROM snapshots WHERE source_sha256 = ?",
                    (source_hash,),
                ).fetchone() is not None
        finally:
            probe.close()

    # An empty prepared proof is also deliberate: if a concurrently removed
    # duplicate disappears between the read-only probe and BEGIN IMMEDIATE,
    # roster sync fails closed instead of parsing a save while holding the lock.
    managed_club_proof = {} if career_id is not None else None
    if career_id is not None and not source_already_stored:
        # Resolve and hash-check the immutable import before BEGIN IMMEDIATE;
        # roster DML receives only the prepared proof and never parses a save
        # while holding the database write transaction.
        from .managed_club import resolve_managed_club_source
        managed_club_proof = resolve_managed_club_source(
            report["snapshot_path"], source_hash
        )
    _fresh_rows.clear()
    with _history_write_transaction(destination) as connection:

        if career_id is not None and branch_id is not None:
            valid = connection.execute(
                "SELECT 1 FROM branches WHERE branch_id = ? AND career_id = ?",
                (branch_id, career_id),
            ).fetchone()
            if not valid:
                raise ContainerError(
                    f"Branch {branch_id} does not belong to career {career_id}"
                )

        existing = connection.execute(
            "SELECT snapshot_id, career_id, branch_id, career_date, career_date_status "
            "FROM snapshots WHERE source_sha256 = ?",
            (source_hash,),
        ).fetchone()
        if existing:
            snapshot_id = int(existing[0])
            current_career = existing[1]
            current_branch = existing[2]
            current_career_date = existing[3]
            current_career_date_status = existing[4]
            career_date_updated = False

            # A re-import of the identical immutable save may supply a date
            # that was intentionally omitted earlier.  Preserve any existing
            # confirmed date; only promote NULL metadata to explicit input.
            # This UPDATE shares the surrounding SQLite transaction with the
            # existing enrichment work and final commit below.
            if career_date is not None and current_career_date is None:
                cursor = connection.execute(
                    """
                    UPDATE snapshots
                    SET career_date = ?, career_date_source = COALESCE(?, career_date_source),
                        career_date_status = COALESCE(?, career_date_status)
                    WHERE snapshot_id = ? AND career_date IS NULL
                    """,
                    (career_date, career_date_source, career_date_status, snapshot_id),
                )
                career_date_updated = cursor.rowcount == 1

            if career_date_source is not None or career_date_status is not None:
                connection.execute(
                    """
                    UPDATE snapshots
                    SET career_date_source = COALESCE(career_date_source, ?),
                        career_date_status = CASE
                            WHEN career_date_status = 'CORRECTED' THEN career_date_status
                            ELSE COALESCE(?, career_date_status)
                        END
                    WHERE snapshot_id = ?
                    """,
                    (career_date_source, career_date_status or current_career_date_status, snapshot_id),
                )

            # Career/branch assignment for previously unassigned snapshot
            if career_id is not None and current_career is None and current_branch is None:
                connection.execute(
                    "UPDATE snapshots SET career_id = ?, branch_id = ? WHERE snapshot_id = ?",
                    (career_id, branch_id, snapshot_id),
                )
            elif career_id is not None and current_career is not None:
                # Already assigned — never silently change or report success for
                # a different requested destination.
                if current_career != career_id:
                    raise ContainerError(
                        f"Snapshot is already assigned to Career {current_career} / Branch {current_branch}"
                    )
                elif current_branch != branch_id:
                    raise ContainerError(
                        f"Snapshot is already assigned to Career {current_career} / Branch {current_branch}"
                    )

            before_rows = _snapshot_rows(connection, snapshot_id)
            game_data = report.get("game_data", {})
            source_data = game_data.get("source", {})
            names_count = game_data.get("names", {}).get("decoded_count")
            teams_count = game_data.get("teams", {}).get("decoded_count")
            if names_count is not None or teams_count is not None or source_data.get("db_sha256"):
                connection.execute(
                    """
                    UPDATE snapshots
                    SET game_data_sha256 = COALESCE(?, game_data_sha256),
                        game_data_name_count = COALESCE(?, game_data_name_count),
                        game_data_team_count = COALESCE(?, game_data_team_count),
                        schema_version = COALESCE(schema_version, ?)
                    WHERE snapshot_id = ?
                    """,
                    (source_data.get("db_sha256"), names_count, teams_count,
                     str(report.get("schema_id", "UNKNOWN")), snapshot_id),
                )
            enriched_players = 0
            for occurrence_key, player_id, occurrence, player in _occurrences(report.get("players", [])):
                previous_player = before_rows.get(occurrence_key)
                # A later import may run while the installed game-data pool is
                # unavailable. Never replace an already enriched version with
                # a less-informed UNKNOWN version for the same immutable save.
                if previous_player and _enrichment_score(previous_player) > _enrichment_score(player):
                    continue
                content_hash, fields_json, links_json, field_status_json, field_evidence_json, identity_json = _content_hash(player)
                shared_texts.save(connection, [(field_status_json, field_evidence_json)])
                connection.execute(
                    """
                    INSERT OR IGNORE INTO player_versions(
                        player_id, content_hash, display_name, name_status,
                        fields_json, links_json, field_status_json, field_evidence_json, identity_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        player_id, content_hash, player.get("display_name"),
                        player.get("name_status", "UNKNOWN"), fields_json,
                        links_json, field_status_json, field_evidence_json, identity_json,
                    ),
                )
                cursor = connection.execute(
                    """
                    UPDATE snapshot_players
                    SET content_hash = ?
                    WHERE snapshot_id = ? AND occurrence_key = ? AND content_hash <> ?
                    """,
                    (content_hash, snapshot_id, occurrence_key, content_hash),
                )
                enriched_players += cursor.rowcount
            after_rows = _snapshot_rows(connection, snapshot_id)
            diff = _diff(before_rows, after_rows)
            diff.update({
                "snapshot_id": snapshot_id,
                "status": "snapshot_enriched" if enriched_players else "unchanged_snapshot",
                "enriched_players": enriched_players,
                "career_date_updated": career_date_updated,
            })
            return destination, diff

        # Backward career_date check — before INSERT, uses only existing snapshots
        backward = False
        if branch_id is not None and career_date is not None:
            last_in_branch = connection.execute(
                "SELECT career_date FROM snapshots "
                "WHERE branch_id = ? ORDER BY snapshot_id DESC LIMIT 1",
                (branch_id,),
            ).fetchone()
            if last_in_branch and last_in_branch[0] and career_date < last_in_branch[0]:
                backward = True

        game_data = report.get("game_data", {}).get("source", {})
        cursor = connection.execute(
            """
            INSERT INTO snapshots(
                source_sha256, source_path, snapshot_path, imported_at,
                career_date, schema_version, game_data_sha256,
                career_date_source, career_date_status, career_date_original,
                career_date_correction_reason, career_date_corrected_at,
                player_count, game_data_name_count, game_data_team_count,
                career_id, branch_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                source_hash, str(report["source_path"]), str(report["snapshot_path"]),
                datetime.now(timezone.utc).isoformat(), career_date,
                str(report.get("schema_id", "UNKNOWN")), game_data.get("db_sha256"),
                career_date_source, career_date_status or ("VERIFIED" if career_date else "UNKNOWN"),
                career_date_original, career_date_correction_reason,
                datetime.now(timezone.utc).isoformat() if career_date_status == "CORRECTED" else None,
                int(report.get("player_count", 0)),
                report.get("game_data", {}).get("names", {}).get("decoded_count"),
                report.get("game_data", {}).get("teams", {}).get("decoded_count"),
                career_id, branch_id,
            ),
        )
        snapshot_id = int(cursor.lastrowid)
        pv_records = []
        sp_records = []
        for occurrence_key, player_id, occurrence, player in _occurrences(report.get("players", [])):
            content_hash, fields_json, links_json, field_status_json, field_evidence_json, identity_json = _content_hash(player)
            pv_records.append((
                player_id, content_hash, player.get("display_name"),
                player.get("name_status", "UNKNOWN"), fields_json, links_json,
                field_status_json, field_evidence_json, identity_json,
            ))
            sp_records.append((snapshot_id, occurrence_key, player_id, occurrence, content_hash))

        if pv_records:
            shared_texts.save(connection, ((record[6], record[7]) for record in pv_records))
            chunk_size = 2000
            for idx in range(0, len(pv_records), chunk_size):
                connection.executemany(
                    """
                    INSERT OR IGNORE INTO player_versions(
                        player_id, content_hash, display_name, name_status, fields_json,
                        links_json, field_status_json, field_evidence_json, identity_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    pv_records[idx : idx + chunk_size],
                )
                connection.executemany(
                    """
                    INSERT INTO snapshot_players(
                        snapshot_id, occurrence_key, player_id, occurrence, content_hash
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    sp_records[idx : idx + chunk_size],
                )
        # Previous snapshot for diff — branch-isolated, UNASSIGNED produces no diff
        if branch_id is not None and not backward:
            previous = connection.execute(
                "SELECT snapshot_id FROM snapshots "
                "WHERE branch_id = ? AND snapshot_id < ? "
                "ORDER BY snapshot_id DESC LIMIT 1",
                (branch_id, snapshot_id),
            ).fetchone()
        else:
            previous = None
        # The roster sync and the diff read only loan, parent-club and wage evidence.
        previous_rows = _snapshot_rows(connection, int(previous[0]), compact_evidence=True) if previous else {}
        current_rows = _snapshot_rows(connection, snapshot_id, compact_evidence=True)
        _sync_roster_and_transfers(
            connection, career_id, branch_id, snapshot_id, career_date,
            previous_rows, current_rows, managed_club_proof=managed_club_proof,
        )

        # Persist the composite fingerprint in the same snapshot transaction.
        mgr = report.get("manager_profile") or {}
        mgr_id = mgr.get("manager_id")
        if career_id is not None and mgr_id is not None:
            head_id = mgr.get("manager_head_id")
            epoch = mgr.get("career_epoch")
            name = mgr.get("manager_name")
            fp_json = json.dumps(mgr, ensure_ascii=False, sort_keys=True)
            connection.execute(
                """
                UPDATE careers
                SET manager_id = COALESCE(manager_id, ?),
                    manager_head_id = COALESCE(manager_head_id, ?),
                    career_epoch = COALESCE(career_epoch, ?),
                    manager_name = COALESCE(manager_name, ?),
                    fingerprint_json = COALESCE(fingerprint_json, ?)
                WHERE career_id = ?
                """,
                (mgr_id, head_id, epoch, name, fp_json, career_id),
            )
            if branch_id is not None:
                connection.execute(
                    """
                    UPDATE branches
                    SET manager_id = COALESCE(manager_id, ?),
                        manager_head_id = COALESCE(manager_head_id, ?),
                        career_epoch = COALESCE(career_epoch, ?),
                        manager_name = COALESCE(manager_name, ?),
                        fingerprint_json = COALESCE(fingerprint_json, ?)
                    WHERE branch_id = ?
                    """,
                    (mgr_id, head_id, epoch, name, fp_json, branch_id),
                )
        diff = _diff(previous_rows, current_rows)
        diff["snapshot_id"] = snapshot_id
        if backward:
            diff["status"] = "backward_career_date"
            diff["backward_detail"] = (
                "Career date goes backward relative to the latest snapshot "
                "in this branch. Consider creating a new branch for this save."
            )
        else:
            diff["status"] = "snapshot_created"
        _offer_rows(connection, {snapshot_id: current_rows, **({int(previous[0]): previous_rows} if previous else {})})
        return destination, diff


def _sync_roster_and_transfers(
    connection: sqlite3.Connection,
    career_id: int | None,
    branch_id: int | None,
    snapshot_id: int,
    career_date: str | None,
    previous_rows: dict[str, dict[str, Any]],
    current_rows: dict[str, dict[str, Any]],
    *,
    managed_club_proof: Mapping[str, Any] | None = None,
) -> None:
    if career_id is None:
        return

    tenure_row = connection.execute(
        "SELECT tenure_id, club_id, club_name FROM career_club_tenures "
        "WHERE career_id = ? AND (branch_id = ? OR (branch_id IS NULL AND ? IS NULL)) AND is_active = 1",
        (career_id, branch_id, branch_id),
    ).fetchone()

    if managed_club_proof is None:
        from .managed_club import resolve_managed_club_source
        source = connection.execute(
            'SELECT snapshot_path,source_sha256 FROM snapshots WHERE snapshot_id=? AND career_id=? AND branch_id IS ?',
            (snapshot_id, career_id, branch_id)).fetchone()
        proof = resolve_managed_club_source(source[0], source[1]) if source else {}
    else:
        proof = dict(managed_club_proof)
    if proof.get('status') != 'VERIFIED_CANDIDATE':
        return  # Leave earlier history intact; no tenure fallback or guess.
    user_club_id = proof['club_id']
    members = set(proof['current_senior_player_ids']) | set(proof['current_youth_player_ids'])
    user_club_name = next((link.get('team_name') for p in current_rows.values()
                           for link in p.get('links', [])
                           if link.get('team_id') == user_club_id and link.get('team_name')), f'Club {user_club_id}')
    if not tenure_row or tenure_row[1] != user_club_id:
        # A normal new import may advance the tenure cache, but never rewrites
        # the previous club's historical roster or immutable snapshot.
        latest = connection.execute('SELECT MAX(snapshot_id) FROM snapshots WHERE career_id=? AND branch_id IS ?',
                                    (career_id, branch_id)).fetchone()[0]
        if latest != snapshot_id:
            return
        if tenure_row:
            previous_id = connection.execute(
                'SELECT MAX(snapshot_id) FROM snapshots WHERE career_id=? AND branch_id IS ? AND snapshot_id<?',
                (career_id, branch_id, snapshot_id)).fetchone()[0]
            connection.execute('UPDATE career_club_tenures SET is_active=0,end_snapshot_id=?,end_career_date=? WHERE tenure_id=?',
                               (previous_id, career_date, tenure_row[0]))
        cursor = connection.execute(
            'INSERT INTO career_club_tenures(career_id,branch_id,club_id,club_name,start_snapshot_id,start_career_date,is_active) '
            'VALUES(?,?,?,?,?,?,1)', (career_id, branch_id, user_club_id, user_club_name, snapshot_id, career_date))
        tenure_id = int(cursor.lastrowid)
    else:
        tenure_id = int(tenure_row[0])

    # First snapshot of a LATER club tenure (a job change): the squad was already there before this manager arrived,
    # so nothing in this snapshot is an arrival, and "previous club = this club" players left before his time.
    job_change_start = bool(connection.execute(
        'SELECT 1 FROM career_club_tenures t WHERE t.tenure_id=? AND t.start_snapshot_id=? AND EXISTS ('
        'SELECT 1 FROM career_club_tenures o WHERE o.career_id=t.career_id AND o.branch_id IS t.branch_id '
        'AND o.tenure_id<>t.tenure_id AND o.start_snapshot_id<t.start_snapshot_id)',
        (tenure_id, snapshot_id)).fetchone())

    existing_roster = connection.execute(
        "SELECT player_id, status FROM career_roster_history "
        "WHERE career_id = ? AND (branch_id = ? OR (branch_id IS NULL AND ? IS NULL)) AND tenure_id = ?",
        (career_id, branch_id, branch_id, tenure_id),
    ).fetchall()
    roster_pids = {r[0]: r[1] for r in existing_roster}

    from collections import Counter
    current_counts = Counter(p.get('player_id') for p in current_rows.values())
    previous_counts = Counter(p.get('player_id') for p in previous_rows.values())
    current_by_pid = {p.get("player_id"): p for p in current_rows.values()
                      if p.get("player_id") and current_counts[p['player_id']] == 1}
    previous_by_pid = {p.get("player_id"): p for p in previous_rows.values()
                       if p.get("player_id") and previous_counts[p['player_id']] == 1}
    historical_returns = historical_returned_parents(
        connection,
        career_id,
        branch_id,
        snapshot_id,
        set(roster_pids) | {int(pid) for pid, p in current_by_pid.items()
                           if isinstance(pid, int) and any(link.get("team_id") == user_club_id for link in p.get("links", []))},
        user_club_id,
    ) if user_club_id else {}

    def previous_roster_context(pid: int) -> tuple[str | None, int | None]:
        previous = previous_by_pid.get(pid)
        if not previous:
            return None, None
        previous_link = (previous.get("links") or [{}])[0]
        previous_evidence = previous.get("field_evidence", {})
        previous_loan = previous_evidence.get("loan_status", {})
        previous_parent = previous_evidence.get("parent_club_id", {})
        previous_is_on_loan = (
            previous_loan.get("value") == "ON_LOAN"
            if previous_loan.get("status") == "VERIFIED" else None
        )
        previous_status = classify_managed_roster_status(
            previous_link.get("team_id"),
            user_club_id,
            previous_is_on_loan,
            previous_loan.get("status"),
            previous_parent.get("value"),
            previous_parent.get("status"),
        )
        previous_parent_id = (
            previous_parent.get("value")
            if previous_parent.get("status") == "VERIFIED"
            and isinstance(previous_parent.get("value"), int)
            else None
        )
        return previous_status, previous_parent_id

    for pid, p in current_by_pid.items():
        ev = p.get("field_evidence", {})
        links = p.get("links", [])
        fields = p.get("fields", {})

        primary_link = next((link for link in links if link.get('team_id') == user_club_id), links[0] if links else {})
        current_team_name = primary_link.get("team_name") or "Bilinmiyor"
        current_team_id = primary_link.get("team_id")
        if current_team_id == 112263 and pid not in members:
            current_team_id = None
        loan_item = ev.get("loan_status", {}) if isinstance(ev.get("loan_status"), dict) else {}
        parent_item = ev.get("parent_club_id", {}) if isinstance(ev.get("parent_club_id"), dict) else {}
        parent_club = parent_item.get("value")
        parent_verified = parent_item.get("status") == "VERIFIED" and isinstance(parent_club, int)
        loan_end_date_val = ev.get("loan_end_date", {}).get("value") if isinstance(ev.get("loan_end_date"), dict) else p.get("loan_end_date")
        is_on_loan = loan_item.get("value") == "ON_LOAN" if loan_item.get("status") == "VERIFIED" else None
        previous_status, previous_parent_id = previous_roster_context(pid)
        historical_parent_id = historical_returns.get(pid)
        status = (
            "RETURNED_TO_PARENT"
            if historical_parent_id is not None
            and current_team_id != user_club_id
            and current_team_id == historical_parent_id
            else classify_managed_roster_status(
                current_team_id,
                user_club_id,
                is_on_loan,
                loan_item.get("status"),
                parent_club,
                parent_item.get("status"),
                previous_status,
                previous_parent_id,
                loan_end_date=loan_end_date_val,
                scouted=bool((p.get("fields") or {}).get("youth_scouted")),
                career_date=career_date,
            )
        )
        has_managed_current_team = pid in members or (current_team_id == user_club_id and current_team_id != 112263)
        has_managed_parent = parent_verified and parent_club == user_club_id
        is_club_member = (
            has_managed_current_team
            or has_managed_parent
            or (status in {"ACTIVE", "LOANED_OUT", "LOANED_IN"})
            or (status in {"YOUTH_SQUAD", "SCOUTED"} and pid in members)
        )

        if is_club_member:
            if status == "LOANED_OUT":
                loan_dest = current_team_name
            else:
                loan_dest = None


            dname = p.get("display_name")
            nat_name = fields.get("nationality") or fields.get("nationality_name")
            nat_iso = fields.get("nationality_iso")
            pos = primary_link.get("position") or fields.get("preferred_position_1_label") or "—"
            jersey = primary_link.get("jersey_number")
            ovr = fields.get("overall_rating")
            pot = fields.get("potential")
            bdate = fields.get("birthdate")
            cyear = fields.get("contract_year")
            wage = ev.get("weekly_wage", {}).get("value")

            if pid not in roster_pids:
                connection.execute(
                    """
                    INSERT INTO career_roster_history(
                        career_id, branch_id, tenure_id, player_id, status,
                        current_team_id, current_team_name, loan_destination_team_name,
                        first_seen_snapshot_id, first_seen_career_date,
                        last_seen_in_club_snapshot_id, last_seen_in_club_career_date,
                        last_known_overall, last_known_potential, last_known_position,
                        last_known_jersey_number, display_name, nationality_iso, nationality_name,
                        birthdate, contract_year, current_contract_wage
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        career_id, branch_id, tenure_id, pid, status,
                        current_team_id, current_team_name, loan_dest,
                        snapshot_id, career_date, snapshot_id, career_date,
                        ovr, pot, pos, jersey, dname, nat_iso, nat_name, bdate, cyear, wage,
                    ),
                )
                roster_pids[pid] = status


                prev_p = previous_by_pid.get(pid)
                prev_link = prev_p.get("links", [{}])[0] if prev_p else {}
                prev_team_id = prev_link.get("team_id")
                prev_team_name = prev_link.get("team_name")
                prev_from_risb = False
                if prev_team_id is None and fields.get("previous_club_id") not in (None, user_club_id):
                    prev_team_id = fields.get("previous_club_id")
                    prev_team_name = fields.get("previous_club_name") or ("Youth Academy" if prev_team_id == 112263 else None)
                    prev_from_risb = True

                if prev_team_id == 112263:
                    ev_type = "YOUTH_PROMOTION"
                    src_club = "Youth Academy"
                    src_prov = "VERIFIED"
                elif prev_team_name and prev_team_name not in ("UNKNOWN", "NO_LINK"):
                    ev_type = "TRANSFER_IN"
                    src_club = prev_team_name
                    src_prov = "COMPUTED"
                else:
                    ev_type = "FREE_SIGNING"
                    src_club = None
                    src_prov = "UNKNOWN"

                # youth-pool members arrive by intake/scouting and loaned-out players never left: not transfers
                # First snapshot of a branch: the original squad was already at the club when tracking began,
                # so "no earlier club known" is not evidence of a free signing. Skip that event only.
                first_snapshot_unknown_arrival = (ev_type == "FREE_SIGNING" and not previous_by_pid)
                # Already at the managed club in the previous snapshot (tenure began later): not an arrival.
                already_at_club = prev_team_id is not None and prev_team_id == user_club_id
                if current_team_id != 112263 and status != "LOANED_OUT" and not first_snapshot_unknown_arrival and not already_at_club and not job_change_start:
                    connection.execute(
                        """
                        INSERT OR IGNORE INTO transfer_events(
                            career_id, branch_id, snapshot_id, player_id, event_type,
                            source_club_id, source_club_name, target_club_id, target_club_name,
                            transfer_fee, fee_provenance, source_provenance, current_contract_wage, career_date
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 'UNKNOWN', ?, ?, ?)
                        """,
                        (
                            career_id, branch_id, snapshot_id, pid, ev_type,
                            prev_team_id, src_club, user_club_id, user_club_name,
                            ("HEURISTIC" if prev_from_risb else src_prov), wage, career_date,
                        ),
                    )
            else:
                if roster_pids.get(pid) in ("YOUTH_SQUAD", "SCOUTED") and status == "ACTIVE":
                    connection.execute(
                        """
                        INSERT OR IGNORE INTO transfer_events(
                            career_id, branch_id, snapshot_id, player_id, event_type,
                            source_club_id, source_club_name, target_club_id, target_club_name,
                            transfer_fee, fee_provenance, source_provenance, current_contract_wage, career_date
                        ) VALUES (?, ?, ?, ?, 'YOUTH_PROMOTION', 112263, 'Youth Academy', ?, ?, NULL, 'UNKNOWN', 'COMPUTED', ?, ?)
                        """,
                        (career_id, branch_id, snapshot_id, pid, user_club_id, user_club_name, wage, career_date),
                    )
                connection.execute(
                    """
                    UPDATE career_roster_history
                    SET status = ?, current_team_id = ?, current_team_name = ?, loan_destination_team_name = ?,
                        last_seen_in_club_snapshot_id = ?, last_seen_in_club_career_date = ?,
                        last_known_overall = ?, last_known_potential = ?, last_known_position = ?,
                        last_known_jersey_number = ?, display_name = ?, nationality_name = ?,
                        birthdate = ?, contract_year = ?, current_contract_wage = ?, departure_type = NULL
                    WHERE career_id = ? AND (branch_id = ? OR (branch_id IS NULL AND ? IS NULL)) AND tenure_id = ? AND player_id = ?
                    """,
                    (
                        status, current_team_id, current_team_name, loan_dest,
                        snapshot_id, career_date, ovr, pot, pos, jersey,
                        dname, nat_name, bdate, cyear, wage,
                        career_id, branch_id, branch_id, tenure_id, pid,
                    ),
                )

    # FC27: rIsB previous club seeds DEPARTURES from the managed club (HEURISTIC).  A player whose
    # previous club is the managed club and who now sits elsewhere was transferred away from it.
    for pid, p in ([] if job_change_start else current_by_pid.items()):
        if pid in roster_pids or pid in members:
            continue
        fields = p.get("fields", {})
        if fields.get("previous_club_id") != user_club_id:
            continue
        links = p.get("links", [])
        primary_link = links[0] if links else {}
        cur_id = primary_link.get("team_id")
        if cur_id in (user_club_id, 112263):
            continue
        cur_name = primary_link.get("team_name") or "Unknown"
        wage = (p.get("field_evidence", {}).get("weekly_wage") or {}).get("value")
        connection.execute(
            """
            INSERT INTO career_roster_history(
                career_id, branch_id, tenure_id, player_id, status,
                current_team_id, current_team_name, loan_destination_team_name,
                first_seen_snapshot_id, first_seen_career_date,
                last_seen_in_club_snapshot_id, last_seen_in_club_career_date,
                last_known_overall, last_known_potential, last_known_position,
                last_known_jersey_number, display_name, nationality_iso, nationality_name,
                birthdate, contract_year, current_contract_wage
            ) VALUES (?, ?, ?, ?, 'TRANSFERRED', ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                career_id, branch_id, tenure_id, pid, cur_id, cur_name,
                snapshot_id, career_date, snapshot_id, career_date,
                fields.get("overall_rating"), fields.get("potential"),
                primary_link.get("position") or fields.get("preferred_position_1_label"),
                primary_link.get("jersey_number"), p.get("display_name"),
                fields.get("nationality_iso"), fields.get("nationality") or fields.get("nationality_name"),
                fields.get("birthdate"), fields.get("contract_year"), wage,
            ),
        )
        connection.execute(
            """
            INSERT OR IGNORE INTO transfer_events(
                career_id, branch_id, snapshot_id, player_id, event_type,
                source_club_id, source_club_name, target_club_id, target_club_name,
                transfer_fee, fee_provenance, source_provenance, current_contract_wage, career_date
            ) VALUES (?, ?, ?, ?, 'TRANSFER_OUT', ?, ?, ?, ?, NULL, 'UNKNOWN', 'HEURISTIC', ?, ?)
            """,
            (career_id, branch_id, snapshot_id, pid, user_club_id, user_club_name, cur_id, cur_name, wage, career_date),
        )
        roster_pids[pid] = "TRANSFERRED"

    for pid in roster_pids:
        if pid not in current_by_pid:
            connection.execute(
                """
                UPDATE career_roster_history
                SET status = 'NOT_VISIBLE', departure_type = 'NOT_VISIBLE'
                WHERE career_id = ? AND (branch_id = ? OR (branch_id IS NULL AND ? IS NULL)) AND tenure_id = ? AND player_id = ? AND status NOT IN ('FORMER', 'NOT_VISIBLE')
                """,
                (career_id, branch_id, branch_id, tenure_id, pid),
            )
        else:
            p = current_by_pid[pid]
            ev = p.get("field_evidence", {})
            links = p.get("links", [])
            primary_link = links[0] if links else {}
            cur_team_id = primary_link.get("team_id")
            if cur_team_id == 112263 and pid not in members:
                cur_team_id = None
            cur_team_name = primary_link.get("team_name") or "Bilinmiyor"
            loan_item = ev.get("loan_status", {}) if isinstance(ev.get("loan_status"), dict) else {}
            parent_item = ev.get("parent_club_id", {}) if isinstance(ev.get("parent_club_id"), dict) else {}
            parent_club = parent_item.get("value")
            is_on_loan = loan_item.get("value") == "ON_LOAN" if loan_item.get("status") == "VERIFIED" else None
            loan_end_date_val = ev.get("loan_end_date", {}).get("value") if isinstance(ev.get("loan_end_date"), dict) else p.get("loan_end_date")
            previous_status, previous_parent_id = previous_roster_context(pid)
            historical_parent_id = historical_returns.get(pid)
            status = (
                "RETURNED_TO_PARENT"
                if historical_parent_id is not None
                and cur_team_id != user_club_id
                and cur_team_id == historical_parent_id
                else classify_managed_roster_status(
                    cur_team_id,
                    user_club_id,
                    is_on_loan,
                    loan_item.get("status"),
                    parent_club,
                    parent_item.get("status"),
                    previous_status,
                    previous_parent_id,
                    loan_end_date=loan_end_date_val,
                    scouted=bool((p.get("fields") or {}).get("youth_scouted")),
                    career_date=career_date,
                )
            )

            if status == "CONFLICTING_EVIDENCE":
                dep_type = "CONFLICTING_EVIDENCE"
                connection.execute(
                    """
                    UPDATE career_roster_history
                    SET status = 'CONFLICTING_EVIDENCE', departure_type = ?,
                        current_team_id = ?, current_team_name = ?, loan_destination_team_name = NULL
                    WHERE career_id = ? AND (branch_id = ? OR (branch_id IS NULL AND ? IS NULL))
                      AND tenure_id = ? AND player_id = ?
                    """,
                    (dep_type, cur_team_id, cur_team_name, career_id, branch_id, branch_id, tenure_id, pid),
                )
            elif status in {"CURRENT_SQUAD", "OTHER_CLUB", "ACTIVE", "LOANED_IN", "LOANED_OUT", "RETURNED_TO_PARENT", "YOUTH_SQUAD", "SCOUTED"}:
                loan_destination = cur_team_name if status == "LOANED_OUT" else None
                connection.execute(
                    """
                    UPDATE career_roster_history
                    SET status = ?, departure_type = NULL, current_team_id = ?, current_team_name = ?,
                        loan_destination_team_name = ?
                    WHERE career_id = ? AND (branch_id = ? OR (branch_id IS NULL AND ? IS NULL))
                      AND tenure_id = ? AND player_id = ?
                    """,
                    (status, cur_team_id, cur_team_name, loan_destination, career_id, branch_id, branch_id, tenure_id, pid),
                )
            elif status == "TRANSFERRED":
                dep_type = "FREE_AGENT" if (cur_team_id is None or cur_team_name == "NO_LINK") else "TRANSFERRED"
                departure_status = "TRANSFERRED" if dep_type == "TRANSFERRED" else "NOT_VISIBLE"
                connection.execute(

                    """
                    UPDATE career_roster_history
                    SET status = ?, departure_type = ?, current_team_id = ?, current_team_name = ?,
                        loan_destination_team_name = NULL
                    WHERE career_id = ? AND (branch_id = ? OR (branch_id IS NULL AND ? IS NULL)) AND tenure_id = ? AND player_id = ? AND status <> 'NOT_VISIBLE'
                    """,
                    (departure_status, dep_type, cur_team_id, cur_team_name, career_id, branch_id, branch_id, tenure_id, pid),
                )
            else:
                connection.execute(
                    """
                    UPDATE career_roster_history
                    SET status = 'UNKNOWN', departure_type = 'UNKNOWN_EVIDENCE',
                        current_team_id = ?, current_team_name = ?, loan_destination_team_name = NULL
                    WHERE career_id = ? AND (branch_id = ? OR (branch_id IS NULL AND ? IS NULL))
                      AND tenure_id = ? AND player_id = ?
                    """,
                    (cur_team_id, cur_team_name, career_id, branch_id, branch_id, tenure_id, pid),
                )


def backfill_roster_history(
    connection: sqlite3.Connection,
    career_id: int,
    branch_id: int,
    snapshot_id: int,
) -> int:
    """Backfill one already-assigned snapshot without inventing ownership.

    The snapshot and an active club tenure must already agree on career and
    branch.  Existing rows are updated through the same union path used by
    imports; no roster row is deleted and no missing player is labelled
    ``RETIRED``.  The return value is the number of rows present after the
    idempotent backfill.
    """

    snapshot = connection.execute(
        "SELECT career_id, branch_id, career_date FROM snapshots WHERE snapshot_id = ?",
        (snapshot_id,),
    ).fetchone()
    if not snapshot or snapshot[0] != career_id or snapshot[1] != branch_id:
        raise ContainerError(
            "Roster backfill refused: snapshot career/branch does not match the requested assignment"
        )
    tenure = connection.execute(
        """
        SELECT tenure_id FROM career_club_tenures
        WHERE career_id = ? AND branch_id = ? AND is_active = 1
        ORDER BY tenure_id DESC LIMIT 1
        """,
        (career_id, branch_id),
    ).fetchone()
    if not tenure:
        raise ContainerError(
            "Roster backfill refused: no verified active club tenure exists for this career/branch"
        )
    previous = connection.execute(
        """
        SELECT snapshot_id FROM snapshots
        WHERE career_id = ? AND branch_id = ? AND snapshot_id < ?
        ORDER BY snapshot_id DESC LIMIT 1
        """,
        (career_id, branch_id, snapshot_id),
    ).fetchone()
    previous_rows = _snapshot_rows(connection, int(previous[0])) if previous else {}
    current_rows = _snapshot_rows(connection, snapshot_id)
    _sync_roster_and_transfers(
        connection, career_id, branch_id, snapshot_id, snapshot[2], previous_rows, current_rows
    )
    return int(connection.execute(
        """
        SELECT COUNT(*) FROM career_roster_history
        WHERE career_id = ? AND branch_id = ? AND tenure_id = ?
        """,
        (career_id, branch_id, int(tenure[0])),
    ).fetchone()[0])


def prune_orphan_versions(
    connection: sqlite3.Connection,
    *,
    dry_run: bool = True,
    backup_path: Path | None = None,
) -> dict[str, Any]:
    """Identify and safely prune unreferenced player_versions rows.

    An orphan is strictly defined as a player_versions row that is NOT
    referenced by ANY snapshot in snapshot_players across past, present,
    and all careers/branches.

    Parameters
    ----------
    connection : sqlite3.Connection
        Active SQLite connection to the history database.
    dry_run : bool, default True
        If True, only scans and returns a detailed impact report without deleting.
    backup_path : Path | None, optional
        Destination for verified SQLite backup prior to deletion when dry_run=False.

    Returns
    -------
    dict[str, Any]
        Structured JSON-compatible report detailing orphan counts, savings,
        and parity check results.
    """

    total_versions = connection.execute("SELECT count(*) FROM player_versions").fetchone()[0]

    orphan_rows = connection.execute("""
        SELECT pv.rowid, pv.player_id, pv.content_hash,
               length(coalesce(pv.fields_json, '')) +
               length(coalesce(pv.links_json, '')) +
               length(coalesce(pv.field_status_json, '')) +
               length(coalesce(pv.field_evidence_json, '')) +
               length(coalesce(pv.identity_json, '')) AS row_bytes
        FROM player_versions pv
        WHERE NOT EXISTS (
            SELECT 1 FROM snapshot_players sp
            WHERE sp.player_id IS pv.player_id AND sp.content_hash = pv.content_hash
        )
    """).fetchall()

    orphan_count = len(orphan_rows)
    estimated_bytes_saved = sum(r[3] for r in orphan_rows)
    active_versions = total_versions - orphan_count
    orphan_ratio = (orphan_count / total_versions) if total_versions > 0 else 0.0

    snapshots = connection.execute("SELECT snapshot_id, career_id, branch_id FROM snapshots ORDER BY snapshot_id").fetchall()
    careers = {s[1] for s in snapshots if s[1] is not None}
    branches = {s[2] for s in snapshots if s[2] is not None}
    sample_orphan_ids = [r[1] for r in orphan_rows[:20] if r[1] is not None]

    report: dict[str, Any] = {
        "status": "dry_run" if dry_run else "pruned",
        "dry_run": dry_run,
        "total_player_versions": total_versions,
        "active_player_versions": active_versions,
        "orphan_versions_count": orphan_count,
        "orphan_ratio": round(orphan_ratio, 4),
        "estimated_bytes_saved": estimated_bytes_saved,
        "estimated_mb_saved": round(estimated_bytes_saved / (1024 * 1024), 2),
        "active_snapshots_count": len(snapshots),
        "careers_count": len(careers),
        "branches_count": len(branches),
        "sample_orphan_player_ids": sample_orphan_ids,
        "backup_created": False,
        "backup_path": None,
        "backup_integrity": None,
        "parity_verified": False,
    }

    if dry_run or orphan_count == 0:
        return report

    # 1. Create verified SQLite backup
    if backup_path is not None:
        target_backup = Path(backup_path)
    else:
        now_str = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        target_backup = Path(f".scoutlas/backups/history_pre_prune_{now_str}.sqlite")

    target_backup.parent.mkdir(parents=True, exist_ok=True)
    db_path_row = connection.execute("PRAGMA database_list").fetchone()
    if db_path_row is None or not db_path_row[2]:
        raise ContainerError("Cannot determine database file path from connection for backup")
    source_db_path = Path(db_path_row[2])
    _sqlite_backup(source_db_path, target_backup)

    # 2. Check backup integrity
    backup_conn = sqlite3.connect(readonly_uri(target_backup.resolve()), uri=True)
    integrity = backup_conn.execute("PRAGMA integrity_check").fetchone()[0]
    backup_conn.close()
    if integrity != "ok":
        target_backup.unlink(missing_ok=True)
        raise ContainerError(f"Backup integrity check failed with status: {integrity}")

    report["backup_created"] = True
    report["backup_path"] = str(target_backup)
    report["backup_integrity"] = integrity

    # 3. Capture baseline metrics from all snapshots for parity verification
    baseline_metrics: dict[int, dict[str, Any]] = {}
    for s in snapshots:
        sid = s[0]
        sp_rows = connection.execute(
            "SELECT occurrence_key, player_id, content_hash FROM snapshot_players WHERE snapshot_id = ? ORDER BY occurrence_key",
            (sid,),
        ).fetchall()
        baseline_metrics[sid] = {
            "count": len(sp_rows),
            "keys": [r[0] for r in sp_rows],
            "hashes": [r[2] for r in sp_rows],
        }

    # 4. Perform DELETE inside transaction / SAVEPOINT
    cursor = connection.cursor()
    cursor.execute("SAVEPOINT scoutlas_prune_orphans")
    try:
        cursor.execute("""
            DELETE FROM player_versions
            WHERE rowid IN (
                SELECT pv.rowid FROM player_versions pv
                WHERE NOT EXISTS (
                    SELECT 1 FROM snapshot_players sp
                    WHERE sp.player_id IS pv.player_id AND sp.content_hash = pv.content_hash
                )
            )
        """)
        deleted_rows = cursor.rowcount

        # 5. Parity check: Verify every snapshot still resolves 100% of its player versions
        for s in snapshots:
            sid = s[0]
            current_sp = connection.execute(
                """
                SELECT sp.occurrence_key, sp.player_id, sp.content_hash, pv.fields_json
                FROM snapshot_players sp
                JOIN player_versions pv
                  ON pv.player_id IS sp.player_id AND pv.content_hash = sp.content_hash
                WHERE sp.snapshot_id = ?
                ORDER BY sp.occurrence_key
                """,
                (sid,),
            ).fetchall()
            base = baseline_metrics[sid]
            if len(current_sp) != base["count"]:
                raise ContainerError(f"Parity mismatch on snapshot {sid}: expected {base['count']} rows, found {len(current_sp)}")
            if [r[0] for r in current_sp] != base["keys"] or [r[2] for r in current_sp] != base["hashes"]:
                raise ContainerError(f"Parity mismatch on snapshot {sid}: keys/hashes changed")

        cursor.execute("RELEASE SAVEPOINT scoutlas_prune_orphans")
        report["status"] = "pruned"
        report["deleted_rows"] = deleted_rows
        report["parity_verified"] = True
        return report
    except Exception as error:
        cursor.execute("ROLLBACK TO SAVEPOINT scoutlas_prune_orphans")
        report["status"] = "failed"
        report["error"] = str(error)
        report["parity_verified"] = False
        raise ContainerError(f"Orphan pruning rolled back: {error}") from error
