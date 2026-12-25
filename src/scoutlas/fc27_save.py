from __future__ import annotations

"""FC27 career-save reader (read-only).

Career saves wrap the EA DB in one Zstandard frame.  After decompression the
DB is the same fixed-stride table format used by the game reference, so the
player/link/team/league decoders are shared with ``game_data``.  Everything
here is derived from the save itself (table headers carry stride, counts and
field offsets); nothing is keyed to a particular save.

Verified 2026-09-29 against CMTracker ground truth (73 players): overall,
birthdate, nationality, names, positions 73/73; club/jersey 71/73 with the two
differences explained by transfers after CMTracker's snapshot.
"""

import os
import re
import zstandard as zstd
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from .container import ContainerError, DB_SIGNATURE, _parse_database
from .fc27_db import parse_dbs, find_table
from .game_data import (
    GameDataBundle, GameDataSource, enrich_semantic,
    _decode_game_data_players, _decode_leagues, _decode_teams, _tables,
)
from . import game_names
from .fc27_container import decode_zstd_frame
from .storage import read_shared

FC27_SAVE_SCHEMA_ID = "fc27-cmmgr-structural-v1"
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
YOUTH_POOL_NAME_PREFIX = "Youth Squad"
# History/UI code keeps FC26's youth-pool team id; FC27 saves are relabelled to it so
# the existing YOUTH_SQUAD logic works unchanged.
LEGACY_YOUTH_POOL_TEAM_ID = 112263
# Free-agent pools are recognised by team name (ids differ between FC26 and FC27) and relabelled to the
# ids that game_data.VERIFIED_TEAM_OVERRIDES already classifies as FREE_AGENT / MEN / WOMEN.
LEGACY_FREE_AGENT_TEAM_IDS = {"NG - FA": 111591, "NG - FA Women": 131367}


def load_payload_bytes(raw: bytes) -> bytes | None:
    """Return the decompressed DB payload of an FC27 career save, or None.

    Decoding is size-bounded (fc27_container.decode_zstd_frame): a small hostile file cannot expand into gigabytes.
    """
    pos = raw.find(ZSTD_MAGIC)
    while pos >= 0:
        out = decode_zstd_frame(raw, pos)
        if out is not None and len(out) > 1_000_000:
            return out
        pos = raw.find(ZSTD_MAGIC, pos + 4)
    return None


def _valid_ymd(value: int) -> str | None:
    year, month, day = value // 10000, value // 100 % 100, value % 100
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def read_career_calendar(payload: bytes) -> dict[str, Any]:
    """Current in-game date: unique ``mfrt`` marker, YYYYMMDD u32 at +46 (same shape as FC26).

    Corroborated when the previous/current day pair appears as a chain elsewhere in the
    save.  Verified on 7 saves: create-club start dates, day advance after a match, and a
    mid-career backup.
    """
    marker = b"mfrt"
    first = payload.find(marker)
    if first < 0 or payload.find(marker, first + 4) >= 0:
        return {"status": "UNKNOWN", "date": None, "raw": None, "message": "FC27 career-date marker missing or not unique."}
    if payload[first:first + 8] != b"mfrt\x01\x01\x00\x01" or first + 50 > len(payload):
        return {"status": "UNKNOWN", "date": None, "raw": None, "message": "FC27 career-date marker shape not recognized."}
    raw = int.from_bytes(payload[first + 46:first + 50], "little")
    iso = _valid_ymd(raw)
    if iso is None:
        return {"status": "UNKNOWN", "date": None, "raw": raw, "message": "FC27 career-date value is not a valid calendar date."}
    current = date.fromisoformat(iso)
    previous = current - timedelta(days=1)
    prev_raw = previous.year * 10000 + previous.month * 100 + previous.day
    cur_b, prev_b = raw.to_bytes(4, "little"), prev_raw.to_bytes(4, "little")
    confirmed = False
    cursor = 0
    while True:
        cursor = payload.find(cur_b, cursor)
        if cursor < 0:
            break
        if cursor >= 11 and payload[cursor - 11:cursor - 7] == prev_b and payload[cursor - 7:cursor] == b"\x01\x00\x00\x00\x00\x01\x01":
            confirmed = True
            break
        cursor += 1
    return {
        "status": "VERIFIED", "date": iso, "raw": raw, "source": "FC27_BNRY:mfrt+46",
        "message": "Read from the uniquely shaped career-date field" + (" and corroborated by the calendar chain." if confirmed else "."),
    }


LOAN_RECORD_PATTERN = re.compile(rb"\x01\x00\x00\x00\x00\x00\xff\x01", re.S)   # words 1..2 of a loan record


def read_loan_parents(payload: bytes, player_ids: set[int], team_raw_ids: set[int]) -> dict[int, int]:
    """player_id -> parent club (raw ``mCXg``) from the BNRY loan records.

    Record layout (20 bytes, little-endian u32): [flags, 1, 33488896, player_id, parent_team_real_id].
    Evidence: in the career saves checked the parent never equals the player's current club, and the pairs are
    known real loans.
    """
    loans: dict[int, int] = {}
    for match in LOAN_RECORD_PATTERN.finditer(payload):
        start = match.start() - 4
        if start < 0 or start + 20 > len(payload):
            continue
        player_id = int.from_bytes(payload[start + 12:start + 16], "little")
        parent_raw = int.from_bytes(payload[start + 16:start + 20], "little") + 1     # real id + 1 = raw mCXg
        if player_id in player_ids and parent_raw in team_raw_ids:
            loans[player_id] = parent_raw
    return loans


def managed_club_raw_id(dbs) -> int | None:
    """Raw ``mCXg`` of the managed club: first row of the career table ``emmj``."""
    table = find_table(dbs, "emmj")
    if table is None or table.count < 1 or "mCXg" not in table.fields:
        return None
    value = table.get(table.row(0), "mCXg")
    return value if value > 0 else None


def managed_club_info(payload: bytes) -> tuple[int | None, str | None]:
    """(raw club id, club name) of the managed club, from emmj[0] and the team table lyxL."""
    dbs = parse_dbs(payload)
    club = managed_club_raw_id(dbs)
    teams = find_table(dbs, "lyxL")
    if club is None or teams is None:
        return club, None
    for _, row in teams.active():
        if teams.get(row, "mCXg") == club:
            return club, row[25:85].split(b"\0")[0].decode("utf-8", "replace") or None
    return club, None


# CZUM role1..role9 fields (fifa_ng_db-meta.xml: integer 0..199; 1..49 = Role+, 101..149 = Role++).
FC27_ROLE_FIELDS = ("FYhg", "ERce", "HSMQ", "hGZL", "yNVZ", "zUsn", "MPct", "YsBk", "rnxu")
FC27_ROLE_TABLE: dict[int, tuple[str, str]] = {
    1: ("GK", "Goalkeeper"),
    2: ("GK", "Sweeper Keeper"),
    3: ("RB", "Fullback"),
    4: ("RB", "Falseback"),
    5: ("RB", "Wingback"),
    6: ("RB", "Attacking Wingback"),
    7: ("LB", "Fullback"),
    8: ("LB", "Falseback"),
    9: ("LB", "Wingback"),
    10: ("LB", "Attacking Wingback"),
    11: ("CB", "Defender"),
    12: ("CB", "Stopper"),
    13: ("CB", "Ball-Playing Defender"),
    14: ("CDM", "Holding"),
    15: ("CDM", "Centre-Half"),
    16: ("CDM", "Deep-Lying Playmaker"),
    17: ("CDM", "Wide Half"),
    18: ("CM", "Box-to-Box"),
    19: ("CM", "Holding"),
    20: ("CM", "Deep-Lying Playmaker"),
    21: ("CM", "Playmaker"),
    22: ("CM", "Half-Winger"),
    23: ("RM", "Winger"),
    24: ("RM", "Wide Midfielder"),
    25: ("RM", "Wide Playmaker"),
    26: ("RM", "Inside Forward"),
    27: ("LM", "Winger"),
    28: ("LM", "Wide Midfielder"),
    29: ("LM", "Wide Playmaker"),
    30: ("LM", "Inside Forward"),
    31: ("CAM", "Playmaker"),
    32: ("CAM", "Shadow Striker"),
    33: ("CAM", "Half-Winger"),
    34: ("CAM", "Classic 10"),
    35: ("RW", "Winger"),
    36: ("RW", "Inside Forward"),
    37: ("RW", "Wide Playmaker"),
    38: ("LW", "Winger"),
    39: ("LW", "Inside Forward"),
    40: ("LW", "Wide Playmaker"),
    41: ("ST", "Advanced Forward"),
    42: ("ST", "Poacher"),
    43: ("ST", "False 9"),
    44: ("ST", "Target Forward"),
    45: ("GK", "Ball-Playing Keeper"),
    46: ("RB", "Inverted Wingback"),
    47: ("LB", "Inverted Wingback"),
    48: ("CB", "Wide Back"),
    49: ("CM", "Box Crasher"),
}

_SQUADS_DC_CACHE: tuple[tuple[str, int, int] | None, dict[int, str]] = (None, {})


def _squads_dc_names() -> tuple[dict[int, str], str | None]:
    """Read-only lookup of local EA FC27 Squads* bneD (dcplayernames, nameid = FuiB + 46000).

    Used strictly as an optional supplement for live-update player name IDs >= 46000
    that are absent from the base CAS08 reference pool. Never modifies any EA file and
    never overwrites a verified BGwe name.
    """
    global _SQUADS_DC_CACHE
    local_app = os.environ.get("LOCALAPPDATA")
    if not local_app:
        return {}, None
    settings_dir = Path(local_app) / "EA SPORTS FC 27" / "settings"
    if not settings_dir.is_dir():
        return {}, None
    candidates = sorted(
        (p for p in settings_dir.glob("Squads*") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        return {}, None
    newest = candidates[0]
    try:
        st = newest.stat()
        sig = (str(newest), int(st.st_mtime_ns), int(st.st_size))
        if _SQUADS_DC_CACHE[0] == sig:
            return _SQUADS_DC_CACHE[1], newest.name
        raw = read_shared(newest)
        pl = load_payload_bytes(raw) or raw
        dbs = parse_dbs(pl)
        bned = find_table(dbs, "bneD")
        if bned is None or "FuiB" not in bned.fields or "vIys" not in bned.fields:
            return {}, None
        o_str, w_str = bned.fields["vIys"]
        b_start, b_len = o_str // 8, w_str // 8
        out: dict[int, str] = {}
        for _, row in bned.active():
            nid = bned.get(row, "FuiB") + 46000
            text = row[b_start:b_start + b_len].split(b"\x00", 1)[0].decode("utf-8", "replace").strip()
            if text:
                out[nid] = text
        _SQUADS_DC_CACHE = (sig, out)
        return out, newest.name
    except Exception:
        return {}, None


def read_match_usage_rows(payload: bytes) -> list[tuple[int, str | None, int, int, int]] | None:
    """Extract raw (player_id, iso_date, mins, rating, pos) rows from db0.TtHG.

    Returns None if db0.TtHG is unavailable in this payload.
    Official fifa_ng_db-meta.xml ranges (cross-verified across 4 saves):
    - ykFq (playerid): rangelow=0 -> direct player_id
    - HBfc (date): rangelow=20080101 -> YYYYMMDD = raw + 20080101
    - Amxm (minsplayed): rangelow=-1 -> minutes = raw - 1
    - Xxmh (rating): rangelow=-1 -> match rating (1-10) = raw - 1
    - vjla (position): 0..31 (28=SUB, 29=RES)
    """
    dbs = parse_dbs(payload)
    tthg = dbs[0].get("TtHG") if dbs else None
    if tthg is None or not {"ykFq", "HBfc", "Amxm", "Xxmh", "vjla"}.issubset(tthg.fields):
        return None
    rows: list[tuple[int, str | None, int, int, int]] = []
    for _, row in tthg.active():
        pid = int(tthg.get(row, "ykFq"))
        iso_date = _valid_ymd(int(tthg.get(row, "HBfc")) + 20080101)
        mins = int(tthg.get(row, "Amxm")) - 1
        rating = int(tthg.get(row, "Xxmh")) - 1
        pos = int(tthg.get(row, "vjla"))
        if pid <= 0 or mins < 0:
            continue
        rows.append((pid, iso_date, mins, rating, pos))
    return rows


def aggregate_match_usage(
    rows: list[tuple[int, str | None, int, int, int]],
    *,
    season_start: str | None = None,
    source_count: int = 1,
) -> dict[str, Any]:
    """Aggregate deduplicated db0.TtHG rows across one or more saves in a season.

    EA caps db0.TtHG at 15 rolling rows per player in any single save file.
    Merging rows across chronologically ordered saves/mini-updates and deduplicating
    by (player_id, iso_date) reconstructs the full verified season match log.
    """
    deduped: dict[tuple[int, str], tuple[int, int, int]] = {}
    undated: list[tuple[int, int, int, int]] = []
    for pid, iso_date, mins, rating, pos in rows:
        if season_start and iso_date and iso_date < season_start:
            continue
        if iso_date:
            deduped[(pid, iso_date)] = (mins, rating, pos)
        else:
            undated.append((pid, mins, rating, pos))

    match_dates: set[str] = set()
    by_player: dict[int, dict[str, Any]] = {}

    def _add(pid: int, iso_date: str | None, mins: int, rating: int, pos: int) -> None:
        if iso_date:
            match_dates.add(iso_date)
        rec = by_player.setdefault(pid, {
            "player_id": pid,
            "appearances": 0,
            "starts": 0,
            "sub_appearances": 0,
            "minutes": 0,
            "rating_sum": 0,
            "rating_count": 0,
            "min_rating": None,
            "max_rating": None,
            "last_match_date": None,
            "positions": [],
        })
        rec["appearances"] += 1
        # EA occasionally writes vjla=29 (RES) on simmed full-90 matches; only count
        # as a substitute appearance when played minutes are under 85.
        if pos in (28, 29) and mins < 85:
            rec["sub_appearances"] += 1
        else:
            rec["starts"] += 1
            if pos not in (28, 29) and pos not in rec["positions"]:
                rec["positions"].append(pos)
        rec["minutes"] += mins
        if 1 <= rating <= 10:
            rec["rating_sum"] += rating
            rec["rating_count"] += 1
            rec["min_rating"] = rating if rec["min_rating"] is None else min(rec["min_rating"], rating)
            rec["max_rating"] = rating if rec["max_rating"] is None else max(rec["max_rating"], rating)
        if iso_date and (rec["last_match_date"] is None or iso_date > rec["last_match_date"]):
            rec["last_match_date"] = iso_date

    for (pid, iso_date), (mins, rating, pos) in deduped.items():
        _add(pid, iso_date, mins, rating, pos)
    for pid, mins, rating, pos in undated:
        _add(pid, None, mins, rating, pos)

    max_apps = 0
    for rec in by_player.values():
        cnt = rec.pop("rating_count")
        rsum = rec.pop("rating_sum")
        rec["avg_rating"] = round(rsum / cnt, 2) if cnt > 0 else None
        if rec["appearances"] > max_apps:
            max_apps = rec["appearances"]

    sorted_dates = sorted(match_dates)
    capped_window = bool(source_count <= 1 and len(sorted_dates) > 15 and max_apps == 15)
    return {
        "status": "VERIFIED" if sorted_dates else "UNKNOWN",
        "source": "db0.TtHG (career_playermatchratinghistory)",
        "match_count": len(sorted_dates),
        "source_count": source_count,
        "capped_window": capped_window,
        "season_start": season_start,
        "date_from": sorted_dates[0] if sorted_dates else None,
        "date_to": sorted_dates[-1] if sorted_dates else None,
        "players": by_player,
    }


def read_match_usage(payload: bytes) -> dict[str, Any]:
    """Decode db0.TtHG (career_playermatchratinghistory) from a single FC27 save payload."""
    rows = read_match_usage_rows(payload)
    if rows is None:
        return {"status": "UNKNOWN", "match_count": 0, "players": {}, "message": "TtHG match history table unavailable."}
    return aggregate_match_usage(rows, source_count=1)


@dataclass(frozen=True)
class NamePool:
    """Names and nations for one save. Empty when no game database agrees with it: names are then UNKNOWN."""
    names: dict[int, str]
    nations: dict[int, dict[str, str]]
    db_sha256: str | None
    source: str


def _name_pool(czum: Any) -> NamePool:
    base = game_names.for_save(game_names.table_ids(czum))
    if base is None:
        return NamePool({}, {}, None, "no installed game database agrees with this save")
    dc_names, dc_source = _squads_dc_names()
    source = "installed game BGwe" + (f" + local {dc_source} bneD" if dc_names else "")
    return NamePool({**dc_names, **base.names}, base.nations, base.db_sha256, source)


def _player_db(payload: bytes):
    """Slice the DB block that holds CZUM and parse it with the shared decoder."""
    position = 0
    while True:
        position = payload.find(DB_SIGNATURE, position)
        if position < 0:
            raise ContainerError("FC27 save has no player database.")
        size = int.from_bytes(payload[position + 8:position + 12], "little")
        block = payload[position:position + size]
        database = _parse_database(block, 0, 0)
        if "CZUM" in _tables(database):
            return block, database
        position += max(size, 1)


def decode_fc27_save(raw: bytes) -> dict[str, Any]:
    payload = load_payload_bytes(raw)
    if payload is None:
        raise ContainerError("FC27 save: no Zstandard payload found.")
    dbs = parse_dbs(payload)
    czum = find_table(dbs, "CZUM")
    if czum is None:
        raise ContainerError("FC27 save: player table CZUM not found.")
    block, database = _player_db(payload)
    tables = _tables(database)
    pool = _name_pool(czum)
    names, nations = pool.names, pool.nations
    teams, _ = _decode_teams(block, database)
    leagues, _ = _decode_leagues(block, database)
    decoded = _decode_game_data_players(block, tables, names, teams, leagues, nations, schema_id=FC27_SAVE_SCHEMA_ID)
    if len(decoded) != czum.count:
        raise ContainerError(f"FC27 save: decoded {len(decoded)} rows but table has {czum.count}.")
    youth_raw = next((tid for tid, name in teams.items() if isinstance(name, str) and name.startswith(YOUTH_POOL_NAME_PREFIX)), None)
    previous_club_raw: dict[int, int] = {}
    risb = find_table(dbs, "rIsB")
    if risb is not None and "wDHM" in risb.fields and "ykFq" in risb.fields:
        for _, risb_row in risb.active():
            previous_club_raw[risb.get(risb_row, "ykFq") - 1] = risb.get(risb_row, "wDHM")
    loan_parents = read_loan_parents(
        payload,
        {p["fields"]["player_id"] - 1 for p in decoded if isinstance(p["fields"].get("player_id"), int)},
        set(teams),
    )
    fa_relabel = {tid: LEGACY_FREE_AGENT_TEAM_IDS[name] for tid, name in teams.items()
                  if isinstance(name, str) and name in LEGACY_FREE_AGENT_TEAM_IDS}
    available_role_fields = tuple(rf for rf in FC27_ROLE_FIELDS if rf in czum.fields)
    players: list[dict[str, Any]] = []
    for index, player in enumerate(decoded):
        raw_row = czum.row(index)
        if czum.is_deleted(raw_row):
            continue
        raw_id = player["fields"].get("player_id")
        if not isinstance(raw_id, int) or raw_id <= 0:
            continue
        pid = raw_id - 1                                   # ykFq = player_id + 1 (matches CMTracker ids)
        player["player_id"] = pid
        player["fields"]["player_id"] = pid
        evidence = player["field_evidence"].get("player_id")
        if isinstance(evidence, dict):
            evidence.update(value=pid, source="CZUM.ykFq - 1", raw_ykFq=raw_id)
        player["field_status"]["player_id"] = "VERIFIED"
        for evidence in player["field_evidence"].values():
            if isinstance(evidence, dict):
                evidence["provenance"] = "SAVE_DERIVED"
        wage = player["fields"].get("weekly_wage")
        if isinstance(wage, int) and wage > 0:
            player["field_status"]["weekly_wage"] = "VERIFIED"
            player["field_evidence"]["weekly_wage"] = {
                "value": wage, "status": "VERIFIED", "provenance": "SAVE_DERIVED",
                "source": "CZUM.cmGX (weekly wage, EUR — direct save table; verified 1:1 on managed/scouted players)."}
        fields_p = player["fields"]
        clause = fields_p.get("release_clause")
        if isinstance(clause, int):
            fields_p["release_clause"] = clause if clause > 0 else None
            player["field_status"]["release_clause"] = "VERIFIED"
            player["field_evidence"]["release_clause"] = {
                "value": fields_p["release_clause"], "status": "VERIFIED", "provenance": "SAVE_DERIVED",
                "source": "CZUM.pSzm (release clause, EUR; 0 = none). Matches CMTracker on Vinicius 1B, Mbappe 1B, "
                          "Courtois 700M, and 'none' on van Dijk and De Bruyne; same raw values in 2 saves."}
        rep_raw = fields_p.get("international_reputation_raw")
        if isinstance(rep_raw, int) and 0 <= rep_raw <= 4:
            fields_p["international_reputation"] = rep_raw + 1
            player["field_status"]["international_reputation"] = "VERIFIED"
            player["field_evidence"]["international_reputation"] = {
                "value": rep_raw + 1, "status": "VERIFIED", "provenance": "SAVE_DERIVED",
                "source": "CZUM.WVsa + 1 (international reputation, 1-5 stars). 6/6 CMTracker matches, 2 saves."}
        trait_mask = fields_p.get("gk_trait_mask")
        if isinstance(trait_mask, int):
            for trait_key, bit, trait_label in (("is_one_club_player", 8, "Career One Club Player"),
                                                ("is_injury_prone", 9, "Career Injury Prone")):
                fields_p[trait_key] = bool((trait_mask >> bit) & 1)
                player["field_status"][trait_key] = "VERIFIED"
                player["field_evidence"][trait_key] = {
                    "value": fields_p[trait_key], "status": "VERIFIED", "provenance": "SAVE_DERIVED",
                    "source": f"CZUM.inAr bit {bit} = hidden trait '{trait_label}' (CMTracker match, 2 saves)."}
        if available_role_fields:
            role_list: list[dict[str, Any]] = []
            seen_codes: set[int] = set()
            for rf in available_role_fields:
                code = czum.get(raw_row, rf)
                if not code or code in seen_codes:
                    continue
                seen_codes.add(code)
                is_pp = code >= 101
                base_id = code - 100 if is_pp else code
                pos_code, role_name = FC27_ROLE_TABLE.get(base_id, ("?", f"Role #{base_id}"))
                role_list.append({
                    "code": code,
                    "base_id": base_id,
                    "position": pos_code,
                    "name": role_name,
                    "tier": "++" if is_pp else "+",
                })
            role_list.sort(key=lambda r: (0 if r["tier"] == "++" else 1, r["base_id"]))
            fields_p["player_roles"] = role_list
            fields_p["has_role_plus_plus"] = any(r["tier"] == "++" for r in role_list)
            player["field_status"]["player_roles"] = "COMPUTED"
            player["field_status"]["has_role_plus_plus"] = "VERIFIED"
            player["field_evidence"]["player_roles"] = {
                "value": role_list,
                "status": "COMPUTED",
                "provenance": "SAVE_DERIVED",
                "source": "CZUM.role1..role9 (FYhg..rnxu, official fifa_ng_db-meta.xml 0..199: 1..49 = Role+, 101..149 = Role++; "
                          "display labels cross-verified across all 49 roles).",
            }
            player["field_evidence"]["has_role_plus_plus"] = {
                "value": fields_p["has_role_plus_plus"],
                "status": "VERIFIED",
                "provenance": "SAVE_DERIVED",
                "source": "CZUM.role1..role9 value >= 101.",
            }
        contract_year = player["fields"].get("contract_year")
        if isinstance(contract_year, int) and 0 < contract_year < 100:
            player["fields"]["contract_end_year"] = 2000 + contract_year
        parent_raw = loan_parents.get(pid)
        if parent_raw is not None:
            loan_source = "BNRY loan record [w0, 1, 33488896, player_id, parent_team]"
            player["fields"]["parent_club_id"] = parent_raw
            player["fields"]["parent_club_name"] = teams.get(parent_raw)
            player["field_evidence"]["parent_club_id"] = {
                "value": parent_raw, "status": "VERIFIED", "provenance": "SAVE_DERIVED", "source": loan_source}
            player["field_evidence"]["loan_status"] = {
                "value": "ON_LOAN", "status": "VERIFIED", "provenance": "SAVE_DERIVED", "source": loan_source,
                "independent_status": True}
            player["field_status"]["parent_club_id"] = "VERIFIED"
            player["field_status"]["loan_status"] = "VERIFIED"
        previous_raw = previous_club_raw.get(pid)
        if previous_raw:
            previous_id = LEGACY_YOUTH_POOL_TEAM_ID if (youth_raw is not None and previous_raw == youth_raw) else previous_raw
            player["fields"]["previous_club_id"] = previous_id
            player["fields"]["previous_club_name"] = "Youth Academy" if previous_id == LEGACY_YOUTH_POOL_TEAM_ID else teams.get(previous_raw)
            player["field_evidence"]["previous_club_id"] = {
                "value": previous_id, "status": "HEURISTIC", "provenance": "SAVE_DERIVED",
                "source": "rIsB.wDHM (previous club of the player's last move; meaning inferred, "
                          "reproduced on 4 careers, never equals the current club)",
            }
            player["field_status"]["previous_club_id"] = "HEURISTIC"
        links = []
        for link in player.get("links", []):
            link = dict(link)
            link["league_provenance"] = "SAVE_DERIVED"
            if youth_raw is not None and link.get("team_id") == youth_raw:
                link["team_id"] = LEGACY_YOUTH_POOL_TEAM_ID
            elif link.get("team_id") in fa_relabel:
                link["team_id"] = fa_relabel[link["team_id"]]
            links.append(link)
        player["links"] = links
        players.append(player)
    club_raw = managed_club_raw_id(dbs)
    return {
        "payload": payload, "dbs": dbs, "players": players, "teams": teams, "leagues": leagues,
        "managed_club_raw_id": club_raw, "youth_pool_raw_id": youth_raw, "fa_relabel": fa_relabel,
        "calendar": read_career_calendar(payload),
        "deleted_rows": czum.count - len(players),
        "name_pool": pool,
    }


def fc27_managed_club_proof(raw: bytes, decoded: dict[str, Any] | None = None) -> dict[str, Any]:
    """Managed club proof in the shape ``history`` expects, from the save's own career table."""
    try:
        decoded = decoded or decode_fc27_save(raw)
    except (ContainerError, KeyError, ValueError) as error:
        return {"status": "UNKNOWN", "club_id": None, "reason": f"FC27_UNREADABLE:{error}"}
    club = decoded["managed_club_raw_id"]
    if club is None:
        return {"status": "UNKNOWN", "club_id": None, "reason": "FC27_MANAGED_CLUB_ABSENT"}
    senior, youth = [], []
    for player in decoded["players"]:
        team_ids = {link.get("team_id") for link in player["links"]}
        if club in team_ids:
            senior.append(player["player_id"])
        elif LEGACY_YOUTH_POOL_TEAM_ID in team_ids:
            youth.append(player["player_id"])
    return {
        "status": "VERIFIED_CANDIDATE", "confidence": "COMPUTED", "club_id": club, "reason": None,
        "rule_version": "fc27-emmj-v1", "provenance": "SAVE|emmj[0].mCXg + RrqT",
        "current_senior_player_ids": sorted(senior), "current_youth_player_ids": sorted(youth),
    }


def _bundle(decoded: dict[str, Any]) -> GameDataBundle:
    pool: NamePool = decoded["name_pool"]
    teams, leagues = dict(decoded["teams"]), dict(decoded["leagues"])
    youth = decoded["youth_pool_raw_id"]
    if youth is not None:                                   # same relabel as the player links
        if youth in teams:
            club_name = teams.get(decoded["managed_club_raw_id"])
            teams[LEGACY_YOUTH_POOL_TEAM_ID] = f"{club_name} Youth" if club_name else "Youth Squad"
        if youth in leagues:
            leagues[LEGACY_YOUTH_POOL_TEAM_ID] = leagues[youth]
    for raw_tid, legacy_tid in (decoded.get("fa_relabel") or {}).items():
        if raw_tid in teams:
            teams[legacy_tid] = teams[raw_tid]
        if raw_tid in leagues:
            leagues[legacy_tid] = leagues[raw_tid]
    source = GameDataSource(
        game_dir="", cas_path="", cas_sha256="", db_path="installed game database (names/nations)",
        db_sha256=pool.db_sha256, db_size=0, table_count=0, oodle_path="", oodle_sha256="",
    )
    status = "VERIFIED" if pool.names else "UNKNOWN"
    return GameDataBundle(
        source=source, names=pool.names, teams=teams,
        name_validation={"status": status, "source": pool.source},
        team_validation={"status": "VERIFIED", "source": "save lyxL"},
        leagues=leagues, league_validation={"status": "VERIFIED", "source": "save qdZF/onMQ"},
        nations=pool.nations, nation_validation={"status": status, "source": "installed game Crbb"},
    )


def _inherit_youth_gender(report: dict[str, Any], club_raw: int | None) -> str | None:
    """The youth pool has no gender of its own; it belongs to the managed club, so use that club's gender."""
    players = report.get("players", [])
    gender = None
    for player in players:
        for link in player.get("links", []):
            if link.get("team_id") == club_raw and link.get("gender_status") == "COMPUTED":
                gender = link.get("gender")
                break
        if gender:
            break
    if gender not in ("MEN", "WOMEN"):
        return None
    source = "youth pool of the managed club -> gender of the managed club's league"
    for player in players:
        links = player.get("links", [])
        if not any(link.get("team_id") == LEGACY_YOUTH_POOL_TEAM_ID for link in links):
            continue            # also players whose first link is another team (scout prospects keep a second link)
        for link in links:
            if link.get("team_id") == LEGACY_YOUTH_POOL_TEAM_ID:
                link.update(gender=gender, gender_scope=gender, gender_status="COMPUTED",
                            gender_source=source, gender_provenance="SAVE_DERIVED")
        player["gender_scope"] = gender
        player.setdefault("field_status", {})["gender"] = "COMPUTED"
        player.setdefault("field_evidence", {})["gender"] = {
            "value": gender, "status": "COMPUTED", "source": source, "provenance": "SAVE_DERIVED"}
    return gender


def _flag_scouted_prospects(report: dict[str, Any]) -> None:
    """Youth-pool members whose contract_year (CZUM.qvmK) is 0 have no youth contract yet: they are
    prospects found by a youth scout, not academy players.  HEURISTIC: 4/4 against the in-game scout list
    on one career; the other careers hold no contractless pool member."""
    for player in report.get("players", []):
        links = player.get("links", [])
        if not any(link.get("team_id") == LEGACY_YOUTH_POOL_TEAM_ID for link in links):
            continue
        if player.get("fields", {}).get("contract_year") != 0:
            continue
        player["fields"]["youth_scouted"] = True
        player.setdefault("field_status", {})["youth_scouted"] = "HEURISTIC"
        player.setdefault("field_evidence", {})["youth_scouted"] = {
            "value": True, "status": "HEURISTIC", "provenance": "SAVE_DERIVED",
            "source": "youth-pool member with CZUM.qvmK (contract_year) = 0: no youth contract, scouted prospect"}


def build_fc27_save_report(snapshot: Any, *, career_date: str | None = None,
                           manager_profile: dict[str, Any] | None = None) -> dict[str, Any]:
    raw = Path(snapshot.snapshot_path).read_bytes()
    decoded = decode_fc27_save(raw)
    players = decoded["players"]
    calendar = decoded["calendar"]
    report = {
        "status": "semantic_supported",
        "schema_id": FC27_SAVE_SCHEMA_ID,
        "source_sha256": snapshot.snapshot_sha256,
        "source_path": snapshot.source_path,
        "snapshot_path": snapshot.snapshot_path,
        "player_count": len(players),
        "linked_player_count": sum(bool(p["links"]) for p in players),
        "duplicate_player_id_count": len(players) - len({p["player_id"] for p in players}),
        "deleted_row_count": decoded["deleted_rows"],
        "name_resolution": "fc27_reference_name_pool",
        "team_resolution": "save_rrqt_links",
        "market_value": "not_stored_in_save",
        "manager_profile": manager_profile or {},
        "career_date_provenance": calendar.get("source") if calendar["status"] == "VERIFIED" else "UNKNOWN",
        "career_date": calendar.get("date"),
        "managed_club_id": decoded["managed_club_raw_id"],
        "players": players,
    }
    result = enrich_semantic(report, _bundle(decoded))
    managed_gender = _inherit_youth_gender(result, decoded["managed_club_raw_id"])
    result["names_available"] = bool(decoded["name_pool"].names)
    # Career scope: the managed club's own gender (team_id override / league), never a name guess.
    result["derived_gender_scope"] = managed_gender
    _flag_scouted_prospects(result)
    return result
