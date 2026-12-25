from __future__ import annotations

"""Small read-only HTTP bridge from the Scoutlas SQLite history to the UI."""

import argparse
import copy
import functools
import gc
import gzip
import hashlib
import heapq
import hmac
import json
import logging
import mimetypes
import os
import secrets
import sqlite3
import sys
import tempfile
import threading
from time import perf_counter
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from collections.abc import Iterable, Mapping  # not typing.*: isinstance on typing aliases is ~5x slower
from typing import Any, Callable
from uuid import uuid4

from .history import (
    _diff,
    DIFF_LOGIC_VERSION,
    is_international_link,
    team_membership,
    _init_schema,
    _snapshot_rows,
    take_snapshot_rows,
    _decode_field_evidence,
    classify_managed_roster_status,
    ensure_history_schema,
    historical_returned_parents,
    recover_roster_history,
    club_scope,
    snapshot_in_scope,
)
from .container import analyze_snapshot, detect_save_version, snapshot_file
from .errors import ContainerError
from . import shared_texts, storage
from .fc27_adapter import _reference_display_league_name
from .migration import ensure_migrations
from .game_data import enrich_semantic, load_game_data, resolve_team_scope, VERIFIED_TEAM_OVERRIDES
from .identity import IDENTITY_FIELDS, apply_identity, resolve_player_identity
from .semantic import _load_manifest, extract_semantic, field_evidence_for_fields
from .search import search_players
from .verification import build_verification_report, write_verification_report
from .history import write_history_snapshot
from .workspace import RESTORE_CONFIRMATION, WorkspaceRegistry, default_workspace
from .mini_projection import (
    FieldState,
    canonical_patch_fingerprint,
    decode_projection_masks,
    plan_patch,
)
from .mini_scope import check_source_scope
from . import mini_ratings
from .fc27_container import MAX_SAVE_FILE_BYTES


# --- local API hardening -------------------------------------------------------------------------------------------
# The UI is served from the same loopback port as the API. Without these checks any web page the user visits could
# post to http://127.0.0.1:<port>/api/... (a "simple" cross-site request needs no preflight) or, through DNS
# rebinding, read the answers.
SESSION_TOKEN_HEADER = "X-Scoutlas-Token"
SECURITY_HEADERS = (
    ("Content-Security-Policy",
     "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
     "font-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; "
     "frame-ancestors 'none'"),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    ("Cross-Origin-Resource-Policy", "same-origin"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
)
_ALLOWED_FETCH_SITES = {"", "same-origin", "none"}
_api_log = logging.getLogger("scoutlas.desktop.server")


def _reject_remote_path(value: Any) -> None:
    """Saves live on local disks: refuse UNC (\\\\host\\share) and device (\\\\?\\, \\\\.\\) paths.

    Opening a UNC path makes Windows authenticate to that host (NTLM hash leak), so it is never needed or safe.
    """
    text = str(value if value is not None else "").strip()
    if "\x00" in text:
        raise ValueError("Invalid path.")
    if text.replace("/", "\\").startswith("\\\\"):
        raise ValueError("Network (UNC) and device paths are not accepted. Choose a save on a local drive.")


def _reject_oversized_save(value: Any) -> None:
    """Career saves are ~16 MB; refuse anything absurd before it is read into memory."""
    if not value:
        return
    try:
        size = Path(str(value)).expanduser().stat().st_size
    except (OSError, ValueError):
        return                      # missing/invalid paths are reported by the normal handlers
    if size > MAX_SAVE_FILE_BYTES:
        raise ValueError("That file is too large to be a career save.")


def _reject_fc26_save(value: Any) -> None:
    """FC 26 saves parse, but without player and team names, so only FC 27 is supported."""
    if not value:
        return
    try:
        data = storage.read_shared(Path(str(value)).expanduser())
    except (OSError, ValueError):
        return                      # missing/invalid paths are reported by the normal handlers
    if detect_save_version(data) == "fc26":
        raise ValueError("This is an EA SPORTS FC 26 save. Scoutlas supports only EA SPORTS FC 27 career saves.")


NON_CAREER_LEAGUE_KEYS = {2241, 2256, 2261, 2262}
LEADING_EVENT_LIMIT = 120  # rows shown per figure on the Snapshots page


def _is_club_move(event: Mapping[str, Any]) -> bool:
    """Joining or leaving an extra squad such as an all-star team is a link change, not a move between clubs."""
    return event.get("kind") == "TEAM_CHANGE" and "None" not in (event.get("before"), event.get("after"))


SCOPE_NORMALIZATION = {
    "MEN": "MEN",

    "WOMEN": "WOMEN",
    "ALL_GENDERS": "ALL_GENDERS",
    "ALL GENDERS": "ALL_GENDERS",
    "ALL": "ALL_GENDERS",
    "UNKNOWN": "UNKNOWN",
}
SCOPE_VALUES = {"MEN", "WOMEN", "ALL_GENDERS", "UNKNOWN"}
USER_SCOPE_VALUES = {"MEN", "WOMEN", "ALL_GENDERS"}


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    """Durably stage one derived artefact before replacing its target."""

    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".partial", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    _atomic_write_bytes(
        path,
        (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
    )


def _normalise_scope(value: Any) -> str:
    candidate = str(value or "UNKNOWN").upper().strip()
    return SCOPE_NORMALIZATION.get(candidate, "UNKNOWN")


def _scope_metadata(row: sqlite3.Row | None, *, career_id: int | None = None,
                    branch_id: int | None = None) -> dict[str, Any]:
    if row is None:
        return {
            "career_id": career_id,
            "branch_id": branch_id,
            "gender_scope": "UNKNOWN",
            "competition_scope": "UNKNOWN",
            "scope_source": "UNKNOWN",
            "scope_status": "UNKNOWN",
            "youth_scope_status": "NOT_IMPLEMENTED",
        }
    return {
        "career_id": row["career_id"] if "career_id" in row.keys() else career_id,
        "branch_id": row["branch_id"] if "branch_id" in row.keys() else branch_id,
        "gender_scope": _normalise_scope(row["gender_scope"] if "gender_scope" in row.keys() else "UNKNOWN"),
        "competition_scope": _normalise_scope(row["competition_scope"] if "competition_scope" in row.keys() else "UNKNOWN"),
        "scope_source": row["scope_source"] if "scope_source" in row.keys() else "UNKNOWN",
        "scope_status": row["scope_status"] if "scope_status" in row.keys() else "UNKNOWN",
        "youth_scope_status": "NOT_IMPLEMENTED",
    }


def _missing_managed_count(connection, snapshot_id, career_id, branch_id):
    """Own-club Mini Update rows absent from the full snapshot (added to the catalog); 0 when unavailable."""
    try:
        from .mini_managed import missing_managed_count
        return missing_managed_count(connection, int(snapshot_id), career_id, branch_id)
    except (sqlite3.Error, TypeError, ValueError):
        return 0


def _youth_pool_gender(rows):
    """The gender the reader inherited for the youth pool (majority of its computed pool links), else None."""
    counts = {}
    for row in rows.values():
        for link in row.get("links", ()):
            if (link.get("team_id") == 112263 and link.get("gender") in ("MEN", "WOMEN")
                    and link.get("gender_status") == "COMPUTED" and link.get("gender_provenance") == "SAVE_DERIVED"):
                counts[link["gender"]] = counts.get(link["gender"], 0) + 1
    return max(counts, key=counts.get) if counts else None


def _scope_keeping_youth_gender(team_id, source_info, link, fallback_gender=None):
    """resolve_team_scope, except the youth pool keeps the gender the FC27 reader inherited from the managed club.

    The pool has no gender of its own (VERIFIED_TEAM_OVERRIDES says UNKNOWN), so the override used to erase the
    inherited MEN/WOMEN value and the whole youth squad fell out of the gender-scoped catalog.
    """
    scope = resolve_team_scope(team_id, source_info)
    if (team_id == 112263 and link.get("gender") in ("MEN", "WOMEN")
            and link.get("gender_status") == "COMPUTED" and link.get("gender_provenance") == "SAVE_DERIVED"):
        scope = {**scope, **{key: link[key] for key in (
            "gender", "gender_scope", "gender_status", "gender_source", "gender_provenance") if key in link}}
    elif team_id == 112263 and fallback_gender in ("MEN", "WOMEN"):
        # Rows stored before the reader learned this (pool member that also has a second team link).
        scope = {**scope, "gender": fallback_gender, "gender_scope": fallback_gender, "gender_status": "COMPUTED",
                 "gender_source": "youth pool of the managed club -> gender of the other pool members (read time)",
                 "gender_provenance": "SAVE_DERIVED"}
    return scope


def _scope_matches(player: Mapping[str, Any], scope: str) -> bool:
    selected = _normalise_scope(scope)
    player_scope = _normalise_scope(player.get("gender_scope"))
    if selected == "ALL_GENDERS":
        return player_scope in {"MEN", "WOMEN", "UNKNOWN"}
    if selected == "MEN":
        return player_scope == "MEN"
    if selected == "WOMEN":
        return player_scope == "WOMEN"
    if selected == "UNKNOWN":
        return player_scope == "UNKNOWN"
    return False



def _age(birthdate: str | None, career_date: str | None) -> int | None:
    if not birthdate or not career_date:
        return None
    try:
        born = date.fromisoformat(birthdate)
        current = date.fromisoformat(career_date)
    except ValueError:
        return None
    years = current.year - born.year - ((current.month, current.day) < (born.month, born.day))
    return years if years >= 0 else None


PLAYSTYLE_CONTRACT_VERSION = "2026-09-29.1"
# Read-path evidence semantics changed: invalidate serialized bootstrap/catalog
# payloads generated before the canonical ZrAO fail-closed decoder.
BOOTSTRAP_CONTRACT_VERSION = 9
PLAYER_CATALOG_VERSION = 3
CATALOG_STATUS_ENCODING = {
    "V": "VERIFIED",
    "C": "COMPUTED",
    "H": "HEURISTIC",
    "U": "UNKNOWN",
}
CATALOG_PLAYSTYLE_FIELDS = ("slot", "name", "category", "label_tr", "status")
CATALOG_STATUS_CODES = {value: key for key, value in CATALOG_STATUS_ENCODING.items()}

# The catalog is deliberately positional. Repeated JSON keys cost several MiB
# at 20k+ rows; a fixed schema keeps the full client-side catalog fast without
# weakening any value's confidence contract.
CATALOG_FIELDS = (
    "gender_scope", "gender", "league", "league_id", "free_agent",
    "roster_type", "roster_status", "player_id", "occurrence_key", "first_name",
    "last_name", "common_name", "display_name", "search_aliases",
    "name_resolution_status", "name_resolution_kind",
    "name_resolution_completeness", "nationality", "nationality_iso",
    "nationality_id", "birthdate", "age", "overall", "potential", "position", "positions",
    "acceleration", "sprint_speed", "aggression", "agility",
    "attacking_position", "balance", "composure", "defensive_awareness",
    "jumping", "reactions", "strength", "stamina", "height_cm", "weight_kg", "skill_moves",
    "weak_foot", "preferred_foot", "crossing", "finishing", "shot_power",
    "long_shots", "volleys", "short_passing", "long_passing", "vision",
    "curve", "free_kick_accuracy", "penalties", "ball_control", "dribbling", "heading_accuracy",
    "interceptions", "standing_tackle", "sliding_tackle", "contract_year",
    "gk_diving", "gk_handling", "gk_kicking", "gk_positioning", "gk_reflexes",
    "contract_years_remaining", "contract_years_remaining_status",
    "join_date_lilian_day", "join_date", "weekly_wage", "is_on_loan",
    "parent_club_id_from_loan", "team", "team_id", "league_logo_asset_id",
    "reference_profile", "reference_team", "reference_team_id",
    "reference_league", "reference_league_id", "reference_league_key",
    "ovr_delta", "pot_delta", "is_new",
    "gained_playstyle_plus", "team_changed", "playstyles", "playstyles_plus",
    "playstyle_count", "has_playstyle_plus", "preferred_position_1_label",
    "preferred_position_2_label", "preferred_position_3_label",
    "preferred_position_4_label", "is_retiring",
    "release_clause", "international_reputation", "is_one_club_player", "is_injury_prone",
    "player_roles", "has_role_plus_plus",
)
CATALOG_STATUS_FIELDS = (
    "display_name", "gender", "league", "free_agent", "nationality",
    "nationality_name", "nationality_iso", "birthdate", "age",
    "overall_rating", "potential", "preferred_position_1_label",
    "sprint_speed", "acceleration", "aggression", "agility",
    "attacking_position", "balance", "composure", "defensive_awareness",
    "jumping", "reactions", "strength", "stamina", "height_cm", "weight_kg", "skill_moves",
    "weak_foot", "preferred_foot", "crossing", "finishing", "shot_power",
    "long_shots", "volleys", "short_passing", "long_passing", "vision",
    "curve", "free_kick_accuracy", "penalties", "ball_control", "dribbling", "heading_accuracy",
    "interceptions", "standing_tackle", "sliding_tackle", "contract_year",
    "gk_diving", "gk_handling", "gk_kicking", "gk_positioning", "gk_reflexes",
    "contract_years_remaining", "join_date", "weekly_wage", "is_on_loan",
    "parent_club_id_from_loan", "team", "reference_team", "reference_league",
    "playstyles", "playstyles_plus",
    "playstyle_count", "has_playstyle_plus", "is_retiring",
    "release_clause", "international_reputation", "is_one_club_player", "is_injury_prone",
    "player_roles", "has_role_plus_plus",
)
PLAYER_CATALOG_FINGERPRINT = hashlib.sha256(json.dumps({
    "name": "scoutlas.player-catalog",
    "version": PLAYER_CATALOG_VERSION,
    "fields": CATALOG_FIELDS + ("status_codes",),
    "status_fields": CATALOG_STATUS_FIELDS,
    "status_encoding": CATALOG_STATUS_ENCODING,
    "playstyle_fields": CATALOG_PLAYSTYLE_FIELDS,
}, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")).hexdigest()
PLAYSTYLE_NAMES = [
    spec["name"]
    for _, spec in sorted(
        _load_manifest("fc27-cmmgr-structural-v1").get("playstyle_map", {}).items(),
        key=lambda item: int(item[0]),
    )
] + [
    spec["name"]
    for _, spec in sorted(
        _load_manifest("fc27-cmmgr-structural-v1").get("gk_playstyle_map", {}).items(),
        key=lambda item: int(item[0]),
    )
]


def _season_new_player_ids(
    connection: sqlite3.Connection,
    current_snapshot_id: int,
    branch_id: int | None,
    career_date: str | None,
) -> tuple[list[int], str | None]:
    if not branch_id or not career_date:
        return [], None
    try:
        year = int(career_date[:4])
        month = int(career_date[5:7])
        if month >= 7:
            start_yr, end_yr = year, year + 1
        else:
            start_yr, end_yr = year - 1, year
        season_label = f"{str(start_yr)[-2:]}/{str(end_yr)[-2:]}"
        season_start_date = f"{start_yr:04d}-07-01"
    except Exception:
        return [], None

    # Check if there are snapshots in this branch before this season start date
    prev_season_snap = connection.execute(
        """
        SELECT snapshot_id FROM snapshots
        WHERE branch_id = ? AND snapshot_id < ? AND career_date < ?
        ORDER BY snapshot_id DESC LIMIT 1
        """,
        (branch_id, current_snapshot_id, season_start_date),
    ).fetchone()

    if prev_season_snap:
        rows = connection.execute(
            """
            SELECT DISTINCT sp.player_id
            FROM snapshot_players sp
            WHERE sp.snapshot_id = ?
              AND sp.player_id IS NOT NULL
              AND sp.player_id NOT IN (
                  SELECT DISTINCT sp_prev.player_id
                  FROM snapshot_players sp_prev
                  JOIN snapshots s_prev ON s_prev.snapshot_id = sp_prev.snapshot_id
                  WHERE s_prev.branch_id = ?
                    AND s_prev.snapshot_id < ?
                    AND s_prev.career_date < ?
                    AND sp_prev.player_id IS NOT NULL
              )
            ORDER BY sp.player_id
            """,
            (current_snapshot_id, branch_id, current_snapshot_id, season_start_date),
        ).fetchall()
        return [r[0] for r in rows], season_label

    first_snap = connection.execute(
        "SELECT snapshot_id FROM snapshots WHERE branch_id = ? ORDER BY snapshot_id ASC LIMIT 1",
        (branch_id,),
    ).fetchone()

    if first_snap and first_snap[0] != current_snapshot_id:
        rows = connection.execute(
            """
            SELECT DISTINCT sp.player_id
            FROM snapshot_players sp
            WHERE sp.snapshot_id = ?
              AND sp.player_id IS NOT NULL
              AND sp.player_id NOT IN (
                  SELECT DISTINCT sp_init.player_id
                  FROM snapshot_players sp_init
                  WHERE sp_init.snapshot_id = ?
                    AND sp_init.player_id IS NOT NULL
              )
            ORDER BY sp.player_id
            """,
            (current_snapshot_id, first_snap[0]),
        ).fetchall()
        return [r[0] for r in rows], season_label

    # Single-snapshot career (e.g. first import in Season 2+): no prior snapshot exists
    # to diff against, so identify career-generated players directly by EA's generated
    # player_id band (460000..699999: regens, pre-gens & youth academy).
    gen_rows = connection.execute(
        """
        SELECT DISTINCT sp.player_id
        FROM snapshot_players sp
        WHERE sp.snapshot_id = ?
          AND sp.player_id >= 460000
          AND sp.player_id < 700000
        ORDER BY sp.player_id
        """,
        (current_snapshot_id,),
    ).fetchall()
    return [r[0] for r in gen_rows], season_label


def _field_metadata(name: str, values: list[Any]) -> dict[str, Any]:
    """Describe how a semantic field may be filtered without guessing from UI names."""

    internal = (
        name == "player_id" or name.endswith("_id") or name.endswith("_lilian_day")
        or name.startswith("preferred_position_") and not name.endswith("_label")
        or name == "has_playstyle_plus"
    )
    boolean_field = False
    date_field = name in {"birthdate", "join_date"}
    multiselect_field = name in {"playstyles", "playstyles_plus"}
    enum_field = name in {"position", "preferred_foot", "preferred_position_1_label", "preferred_position_2_label", "preferred_position_3_label", "preferred_position_4_label", "team", "league", "nationality"}
    numeric_values = [value for value in values if isinstance(value, (int, float)) and not isinstance(value, bool)]
    known_numeric = {"overall", "overall_rating", "potential", "age", "pace", "sprint_speed", "playstyle_count", "contract_year", "skill_moves", "weak_foot", "height_cm", "weight_kg", "acceleration", "agility", "balance", "jumping", "stamina", "strength", "ball_control", "crossing", "curve", "dribbling", "finishing", "long_passing", "long_shots", "short_passing", "shot_power", "volleys", "vision", "composure", "reactions", "interceptions", "defensive_awareness", "standing_tackle", "sliding_tackle", "heading_accuracy", "free_kick_accuracy", "penalties"}
    if multiselect_field:
        filter_type, value_kind = "multiselect", "array"
        minimum = maximum = None
        options = PLAYSTYLE_NAMES
        internal = False
    elif boolean_field:
        filter_type, value_kind = "enum", "boolean"
        minimum = maximum = None
        options = [True, False]
    elif date_field:
        filter_type, value_kind = "date_range", "date"
        minimum = maximum = None
        options = []
    elif enum_field:
        filter_type, value_kind = ("search" if name in {"team", "league", "nationality"} else "enum"), "string"
        minimum = maximum = None
        options = []
    elif numeric_values or name in known_numeric:
        filter_type, value_kind = ("decimal_range", "decimal") if any(isinstance(value, float) and not float(value).is_integer() for value in numeric_values) else ("integer_range", "integer")
        minimum = 0
        maximum = 99
        options = []
        if name == "playstyle_count": maximum = 7
        elif name == "weight_kg": maximum = 250
        elif name == "height_cm": maximum = 250
        elif name == "contract_year": minimum, maximum = 1900, 2200
        elif name in {"skill_moves", "weak_foot"}: minimum, maximum = 1, 5
    else:
        filter_type, value_kind, minimum, maximum = "internal", "raw", None, None
        options = []
        internal = True
    return {"filter_type": filter_type, "value_kind": value_kind, "min": minimum, "max": maximum, "options": options, "internal": internal}


def _season_end_year(day: str) -> int:
    """Year in which the season that contains `day` ends (seasons roll over on 1 July).

    Save evidence (session 10, Oct 2027 career): no club-league player carries a
    contract_year below 28, only the Free Agents pool holds 26/27, even in
    calendar-year leagues (MLS, Argentina). So contract_year behaves as the END
    year of the season, and a contract_year equal to the current season's end year
    means "ends this season"."""
    parsed = date.fromisoformat(day)
    return parsed.year + (1 if parsed.month >= 7 else 0)


def _field_availability(rows: dict[str, dict[str, Any]], career_date: str | None) -> dict[str, dict[str, Any]]:
    """Describe universal field support without promoting UNKNOWN data to facts."""

    @functools.cache
    def coverage(field: str) -> int:
        return sum(row.get("fields", {}).get(field) is not None for row in rows.values())

    player_count = len(rows)
    for row in rows.values():
        if not row.get("field_evidence"):
            row["field_evidence"] = field_evidence_for_fields(row.get("fields", {}), row.get("field_status", {}))
    team_count = sum(
        bool(row.get("links")) and all(link.get("team_name_status") == "VERIFIED" for link in row["links"])
        for row in rows.values()
    )
    league_count = sum(
        bool(row.get("links")) and all(link.get("league_status") == "VERIFIED" for link in row["links"])
        for row in rows.values()
    )
    wage_count = sum(
        row.get("field_evidence", {}).get("weekly_wage", {}).get("value") is not None
        and row.get("field_evidence", {}).get("weekly_wage", {}).get("status") in ("VERIFIED", "COMPUTED")
        for row in rows.values()
    )
    wage_verified_count = sum(
        row.get("field_evidence", {}).get("weekly_wage", {}).get("value") is not None
        and row.get("field_evidence", {}).get("weekly_wage", {}).get("status") == "VERIFIED"
        for row in rows.values()
    )
    clause_known_count = sum(
        row.get("field_status", {}).get("release_clause") == "VERIFIED"
        and "release_clause" in row.get("fields", {})
        for row in rows.values()
    )
    nat_count = sum(
        row.get("field_evidence", {}).get("nationality", {}).get("value") is not None
        and row.get("field_evidence", {}).get("nationality", {}).get("status") == "VERIFIED"
        for row in rows.values()
    )
    reference_league_count = sum(
        isinstance(row.get("field_evidence", {}).get("reference_league"), Mapping)
        and row.get("field_evidence", {}).get("reference_league", {}).get("value") is not None
        for row in rows.values()
    )
    reference_league_raw_count = sum(
        (
            isinstance(row.get("field_evidence", {}).get("reference_league_raw"), Mapping)
            and row.get("field_evidence", {}).get("reference_league_raw", {}).get("value") is not None
        ) or (
            isinstance(row.get("field_evidence", {}).get("reference_club"), Mapping)
            and isinstance(row.get("field_evidence", {}).get("reference_club", {}).get("value"), Mapping)
            and row.get("field_evidence", {}).get("reference_club", {}).get("value", {}).get("league_name") is not None
        )
        for row in rows.values()
    )
    loan_verified_count = sum(
        row.get("field_evidence", {}).get("loan_status", {}).get("status") == "VERIFIED"
        and row.get("field_evidence", {}).get("loan_status", {}).get("value") in {"ON_LOAN", "NOT_ON_LOAN"}
        for row in rows.values()
    )
    has_career_date = career_date is not None
    birthdate_coverage = coverage("birthdate")
    birthdate_verified = sum(
        row.get("fields", {}).get("birthdate") is not None
        and row.get("field_evidence", {}).get("birthdate", {}).get("status") in {"VERIFIED", "COMPUTED"}
        for row in rows.values()
    )
    gender_values = [row.get("field_evidence", {}).get("gender") for row in rows.values()]
    men_count = sum(item is not None and item.get("value") == "MEN" and item.get("status") == "COMPUTED" for item in gender_values)
    women_count = sum(item is not None and item.get("value") == "WOMEN" and item.get("status") == "COMPUTED" for item in gender_values)
    unknown_gender_count = player_count - men_count - women_count
    age_filterable = has_career_date and birthdate_coverage > 0 and birthdate_verified == birthdate_coverage
    result = {
        "overall": {"available": True, "unknown": False, "not_implemented": False,
                    "source": "CZUM.UERs + 1", "status": "VERIFIED", "filterable": True,
                    "available_count": coverage("overall_rating"), "player_count": player_count},
        "potential": {"available": True, "unknown": False, "not_implemented": False,
                      "source": "CZUM.mpuH + 1", "status": "VERIFIED", "filterable": True,
                      "available_count": coverage("potential"), "player_count": player_count},
        "age": {"available": has_career_date, "unknown": not has_career_date, "not_implemented": False,
                "source": "birthdate + verified career_date" if has_career_date else "verified career_date is unavailable",
                "status": "COMPUTED" if has_career_date else "UNKNOWN", "filterable": age_filterable,
                "available_count": birthdate_coverage if has_career_date else 0, "player_count": player_count},
        "pace": {"available": True, "unknown": False, "not_implemented": False,
                 "source": "CZUM.NrcP + 1", "status": "VERIFIED", "filterable": True,
                 "available_count": coverage("sprint_speed"), "player_count": player_count},
        "physical_attributes": {"available": True, "unknown": False, "not_implemented": False,
                                "source": "CZUM.nmgT/XjDq/URGo and other verified attribute fields",
                                "status": "VERIFIED", "filterable": False,
                                "available_count": min(coverage("strength"), coverage("stamina"), coverage("jumping")),
                                "player_count": player_count},
        "team": {"available": team_count > 0, "unknown": team_count != player_count, "not_implemented": False,
                 "source": "RrqT.mCXg + installed FC26 lyxL team pool", "status": "VERIFIED" if team_count else "UNKNOWN",
                 "filterable": team_count > 0, "available_count": team_count, "player_count": player_count},
        "league": {"available": league_count > 0, "unknown": league_count != player_count, "not_implemented": False,
                   "source": "RrqT.mCXg -> qdZF.aQrQ -> onMQ.HEQX", "status": "VERIFIED" if league_count > 0 else "UNKNOWN",
                   "filterable": league_count > 0, "available_count": league_count,
                   "verified_count": league_count, "derived_count": 0,
                   "unknown_count": player_count - league_count, "player_count": player_count},
        "reference_league": {"available": reference_league_count > 0, "unknown": reference_league_count != player_count, "not_implemented": False,
                              "source": "reference onMQ.HEQX raw -> terminal (n) suffix normalization; league_key remains identity",
                              "status": "COMPUTED" if reference_league_count > 0 else "UNKNOWN",
                              "provenance": "GAME_REFERENCE_DERIVED", "filterable": False,
                              "available_count": reference_league_count, "verified_count": 0,
                              "computed_count": reference_league_count, "derived_count": reference_league_count,
                              "unknown_count": player_count - reference_league_count,
                              "raw_available_count": reference_league_raw_count, "player_count": player_count},
        "nationality": {
            "available": nat_count > 0,
            "unknown": nat_count != player_count,
            "not_implemented": False,
            "source": "CZUM.enmm -> Crbb.LEtt -> Crbb.zMVU",
            "status": "VERIFIED" if nat_count > 0 else "UNKNOWN",
            "provenance": "GAME_REFERENCE",
            "filterable": nat_count > 0,
            "available_count": nat_count,
            "verified_count": nat_count,
            "derived_count": 0,
            "unknown_count": player_count - nat_count,
            "player_count": player_count,
            "filter_type": "search",
            "value_kind": "string",
            "options": [],
            "internal": False,
        },
        "gender": {"available": (men_count + women_count) > 0, "unknown": unknown_gender_count > 0, "not_implemented": False,
                   "source": "Reference league gender classification; current save team remains UNKNOWN",
                   "provenance": "GAME_REFERENCE_DERIVED",
                   "status": "COMPUTED" if (men_count + women_count) > 0 else "UNKNOWN",
                   "filterable": (men_count + women_count) > 0, "available_count": men_count + women_count,
                   "verified_count": 0, "computed_count": men_count + women_count,
                   "derived_count": men_count + women_count,
                   "unknown_count": unknown_gender_count, "player_count": player_count,
                   "filter_type": "enum", "value_kind": "string",
                   "options": ["MEN", "WOMEN", "ALL GENDERS", "UNKNOWN"]},
        "free_agent": {"available": False, "unknown": True, "not_implemented": False,
                       "source": "No independently verified free agent field or status code in save; lack of team link is not free agent evidence",
                       "status": "UNKNOWN", "filterable": False, "available_count": 0,
                       "verified_count": 0, "derived_count": 0,
                       "unknown_count": player_count, "player_count": player_count,
                       "filter_type": "enum", "value_kind": "boolean",
                       "options": [True, False]},
        "contract_year": {"available": coverage("contract_year") > 0, "unknown": coverage("contract_year") != player_count,
                          "not_implemented": False, "source": "CZUM.qvmK", "status": "VERIFIED",
                          "filterable": coverage("contract_year") > 0, "available_count": coverage("contract_year"),
                          "player_count": player_count},
        "market_value": {"available": False, "unknown": True, "not_implemented": True,
                         "source": "No independently verified save field or formula", "status": "UNKNOWN", "filterable": False,
                         "available_count": 0, "player_count": player_count},
        "wage": {"available": wage_count > 0, "unknown": wage_count != player_count, "not_implemented": False,
                 "source": "CZUM.cmGX weekly wage (EUR). Matches the in-game wage on the players checked; the game hides it for unscouted players, so it is COMPUTED, not VERIFIED",
                 "status": ("VERIFIED" if wage_verified_count == wage_count else "COMPUTED") if wage_count > 0 else "UNKNOWN",
                 "filterable": wage_count > 0,
                 "available_count": wage_count, "verified_count": wage_verified_count,
                 "computed_count": wage_count - wage_verified_count, "player_count": player_count},
        "release_clause": {"available": clause_known_count > 0, "unknown": clause_known_count != player_count, "not_implemented": False,
                           "source": "CZUM.pSzm (release clause, EUR; 0 = no clause, which is a known value)", "status": "VERIFIED",
                           "filterable": coverage("release_clause") > 0,
                           "available_count": clause_known_count, "verified_count": clause_known_count,
                           "computed_count": 0, "unknown_count": player_count - clause_known_count,
                           "with_clause_count": coverage("release_clause"), "player_count": player_count},
        "playstyle_count": {
            "available": coverage("playstyle_count") > 0,
            "unknown": coverage("playstyle_count") == 0,
            "not_implemented": False,
            "source": "CZUM.juxV popcount",
            "status": "VERIFIED",
            "filterable": coverage("playstyle_count") > 0,
            "available_count": coverage("playstyle_count"),
            "verified_count": coverage("playstyle_count"),
            "unknown_count": player_count - coverage("playstyle_count"),
            "player_count": player_count,
            "filter_type": "integer_range",
            "value_kind": "integer",
            "min": 0,
            "max": 7,
            "options": [],
            "internal": False,
        },
        "has_playstyle_plus": {
            "available": False,
            "unknown": True,
            "not_implemented": False,
            "source": "CZUM.OjQY mask != 0",
            "status": "VERIFIED",
            "filterable": False,
            "available_count": 0,
            "verified_count": 0,
            "unknown_count": player_count,
            "player_count": player_count,
            "filter_type": "enum",
            "value_kind": "boolean",
            "internal": True,
        },
        "playstyles": {
            "available": coverage("playstyle_count") > 0,
            "unknown": coverage("playstyle_count") == 0,
            "not_implemented": False,
            "source": "CZUM.juxV bit slots",
            "status": "VERIFIED",
            "filterable": coverage("playstyle_count") > 0,
            "available_count": coverage("playstyle_count"),
            "verified_count": coverage("playstyle_count"),
            "unknown_count": player_count - coverage("playstyle_count"),
            "player_count": player_count,
            "filter_type": "multiselect",
            "value_kind": "array",
            "options": PLAYSTYLE_NAMES,
            "internal": False,
        },
        "playstyles_plus": {
            "available": coverage("has_playstyle_plus") > 0,
            "unknown": coverage("has_playstyle_plus") == 0,
            "not_implemented": False,
            "source": "CZUM.OjQY bit slots",
            "status": "VERIFIED",
            "filterable": coverage("has_playstyle_plus") > 0,
            "available_count": coverage("has_playstyle_plus"),
            "verified_count": coverage("has_playstyle_plus"),
            "unknown_count": player_count - coverage("has_playstyle_plus"),
            "player_count": player_count,
            "filter_type": "multiselect",
            "value_kind": "array",
            "options": PLAYSTYLE_NAMES,
            "internal": False,
        },
        "is_on_loan": {
            "available": loan_verified_count > 0,
            "unknown": loan_verified_count != player_count,
            "not_implemented": False,
            "source": (
                "ZrAO membership plus independently verified active/cleared status"
                if loan_verified_count
                else "ZrAO presence alone does not independently prove active loan; no verified loan status available"
            ),
            "status": "VERIFIED" if loan_verified_count == player_count and player_count else "UNKNOWN",
            "filterable": loan_verified_count > 0,
            "available_count": loan_verified_count,
            "verified_count": loan_verified_count,
            "unknown_count": player_count - loan_verified_count,
            "player_count": player_count,
            "filter_type": "enum",
            "value_kind": "boolean",
            "options": [True, False],
            "internal": False,
        },
    }
    # Expose every already-mapped semantic attribute without treating a raw,
    # unmapped CZUM slot as a known field.
    mapped_names = sorted({
        name
        for row in rows.values()
        for name in row.get("field_evidence", {})
        if name not in result
    })
    for name in mapped_names:
        values = [
            row.get("field_evidence", {}).get(name)
            for row in rows.values()
        ]
        verified_count = sum(item is not None and item.get("value") is not None and item.get("status") in {"VERIFIED", "COMPUTED"} for item in values)
        first = next((item for item in values if item), None) or {}
        verified_numeric_count = sum(
            item is not None and item.get("value") is not None
            and item.get("status") == "VERIFIED"
            and isinstance(item.get("value"), (int, float))
            and not isinstance(item.get("value"), bool)
            for item in values
        )
        computed_count = sum(item is not None and item.get("value") is not None and item.get("status") == "COMPUTED" for item in values)
        computed_date_count = sum(
            item is not None and item.get("value") is not None
            and item.get("status") == "COMPUTED"
            and isinstance(item.get("value"), str)
            and len(item.get("value")) == 10
            and item.get("value")[4] == "-" and item.get("value")[7] == "-"
            for item in values
        )
        metadata = _field_metadata(name, [item.get("value") for item in values if item and item.get("value") is not None])
        verified_enum_count = sum(item is not None and item.get("value") is not None and item.get("status") == "VERIFIED" for item in values) if metadata["value_kind"] == "string" else 0
        result[name] = {
            "available": verified_count > 0,
            "unknown": verified_count != player_count,
            "not_implemented": False,
            "source": first.get("source", "semantic field manifest"),
            "status": first.get("status", "UNKNOWN"),
            "filterable": not metadata["internal"] and (
                (verified_numeric_count > 0 and verified_numeric_count == verified_count and computed_count == 0)
                or (metadata["filter_type"] == "date_range" and (
                    (verified_count > 0 and computed_count == 0) or
                    (name == "join_date" and computed_date_count == computed_count and computed_date_count > 0)
                ))
                or (metadata["value_kind"] == "string" and verified_enum_count > 0 and computed_count == 0)
                or (metadata["filter_type"] == "multiselect" and verified_count > 0)
            ),
            "available_count": verified_count,
            "verified_count": sum(item is not None and item.get("value") is not None and item.get("status") == "VERIFIED" for item in values),
            "computed_count": sum(item is not None and item.get("value") is not None and item.get("status") == "COMPUTED" for item in values),
            "unknown_count": player_count - verified_count,
            "player_count": player_count,
            **metadata,
        }
    # Save-backed fields whose status is kept in row["field_status"] (not in
    # row["field_evidence"]) used to be absent here, so Data Health showed 0/0/0
    # for values the catalog visibly carries. Count them from the real data.
    per_field: dict[str, dict[str, Any]] = {}
    for row in rows.values():
        row_fields = row.get("fields", {})
        row_status = row.get("field_status", {})
        for name, value in row_fields.items():
            if value is None or name in result:
                continue
            slot = per_field.setdefault(name, {"VERIFIED": 0, "COMPUTED": 0, "sample": []})
            status = row_status.get(name)
            if status in ("VERIFIED", "COMPUTED"):
                slot[status] += 1
            if len(slot["sample"]) < 200:
                slot["sample"].append(value)
    aliases = {"join_date": "join_date_lilian_day"}
    for public_name, source_name in aliases.items():
        if public_name not in result and source_name in per_field:
            per_field[public_name] = {**per_field[source_name], "alias_of": source_name}
    for name, slot in per_field.items():
        if name in result:
            continue
        available = slot["VERIFIED"] + slot["COMPUTED"]
        if available == 0:
            continue
        metadata = _field_metadata(name, slot["sample"])
        alias = slot.get("alias_of")
        # A calendar date derived from a Lilian day is computed, not a raw save value.
        verified = 0 if alias else slot["VERIFIED"]
        computed = slot["COMPUTED"] + (slot["VERIFIED"] if alias else 0)
        result[name] = {
            "available": True,
            "unknown": available != player_count,
            "not_implemented": False,
            "source": (f"{alias} (Lilian day) converted to a calendar date" if alias else "Verified save field (semantic field manifest)"),
            "status": "COMPUTED" if (alias or computed and not verified) else "VERIFIED",
            "filterable": (not metadata["internal"]) and computed == 0 and verified == available,
            "available_count": available,
            "verified_count": verified,
            "computed_count": computed,
            "unknown_count": player_count - available,
            "player_count": player_count,
            **metadata,
        }
        # Coverage reporting only: never let these entries create new filter criteria.
        result[name]["filterable"] = False
        result[name]["coverage_only"] = True
    for item in result.values():
        item.setdefault("verified_count", item.get("available_count", 0) if item.get("status") == "VERIFIED" else 0)
        item.setdefault("computed_count", item.get("available_count", 0) if item.get("status") == "COMPUTED" else 0)
        item.setdefault("unknown_count", max(player_count - item.get("available_count", 0), 0))
    for name, item in result.items():
        if "filter_type" not in item:
            item.update(_field_metadata(name, []))
        if item.get("internal"):
            item["filterable"] = False
    for name in ("playstyle_count", "has_playstyle_plus", "playstyles", "playstyles_plus"):
        values = [row.get("field_evidence", {}).get(name) for row in rows.values()]
        verified_count = sum(
            (item is not None and item.get("status") == "VERIFIED")
            or (name in {"playstyles", "playstyles_plus"} and row.get("fields", {}).get("playstyle_count") is not None)
            or (name in {"playstyle_count", "has_playstyle_plus"}
                and row.get("fields", {}).get(name) is not None
                and row.get("field_status", {}).get(name) == "VERIFIED")
            for row, item in zip(rows.values(), values)
        )
        if name in result:
            result[name]["available"] = verified_count > 0
            result[name]["unknown"] = verified_count != player_count
            result[name]["available_count"] = verified_count
            result[name]["verified_count"] = verified_count
            result[name]["unknown_count"] = player_count - verified_count
            if name != "has_playstyle_plus":
                result[name]["filterable"] = verified_count > 0
                result[name]["status"] = "VERIFIED"
                result[name]["internal"] = False
    gender_values = [row.get("field_evidence", {}).get("gender") for row in rows.values()]
    men_count = sum(item is not None and item.get("value") == "MEN" for item in gender_values)
    women_count = sum(item is not None and item.get("value") == "WOMEN" for item in gender_values)
    unknown_gender_count = player_count - (men_count + women_count)
    result["gender"] = {
        "available": (men_count + women_count) > 0,
        "unknown": unknown_gender_count > 0,
        "not_implemented": False,
        "source": "RrqT.mCXg -> qdZF.aQrQ -> onMQ.aQrQ -> onMQ.HEQX/SDHe (league-key derived classification) + verified team_id override",
        "status": "COMPUTED",
        "provenance": "GAME_REFERENCE_DERIVED",
        "filterable": True,
        "available_count": men_count + women_count,
        "verified_count": 0,
        "derived_count": men_count + women_count,
        "computed_count": men_count + women_count,
        "unknown_count": unknown_gender_count,
        "men_count": men_count,
        "women_count": women_count,
        "player_count": player_count,
        "filter_type": "enum",
        "value_kind": "string",
        "options": ["MEN", "WOMEN", "ALL GENDERS", "UNKNOWN"],
    }
    fa_count = sum(1 for row in rows.values() if row.get("roster_type") == "FREE_AGENT" or any(link.get("roster_type") == "FREE_AGENT" for link in row.get("links", [])))
    result["free_agent"] = {
        "available": fa_count > 0,
        "unknown": (player_count - fa_count) > 0,
        "not_implemented": False,
        "source": "verified team_id override (NG - FA / NG - FA Women)",
        "status": "COMPUTED" if fa_count > 0 else "UNKNOWN",
        "provenance": "GAME_REFERENCE_DERIVED" if fa_count > 0 else "SAVE",
        "filterable": fa_count > 0,
        "available_count": fa_count,
        "verified_count": 0,
        "derived_count": fa_count,
        "computed_count": fa_count,
        "unknown_count": player_count - fa_count,
        "player_count": player_count,
        "filter_type": "enum",
        "value_kind": "boolean",
        "options": [True, False],
    }
    return result


def _delta(change: tuple[Any, Any] | None) -> int | None:
    if not change or not isinstance(change[0], (int, float)) or not isinstance(change[1], (int, float)):
        return None
    return int(change[1] - change[0])


class _GcPaused:
    """Re-entrant, thread-safe pause of the cyclic GC around big acyclic decodes.

    Preview/apply build millions of small dicts; full GC passes over that live heap cost ~1 s each.
    A counter keeps GC off until the last overlapping request finishes, then restores the old state.
    """
    _lock = threading.Lock()
    _depth = 0
    _was_enabled = True

    def __enter__(self):
        with _GcPaused._lock:
            if _GcPaused._depth == 0:
                _GcPaused._was_enabled = gc.isenabled()
                gc.disable()
            _GcPaused._depth += 1
        return self

    def __exit__(self, *exc):
        with _GcPaused._lock:
            _GcPaused._depth -= 1
            if _GcPaused._depth == 0 and _GcPaused._was_enabled:
                gc.enable()
        return False


def _gc_paused(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _GcPaused():
            return fn(*args, **kwargs)
    return wrapper


def _one_writer(method):
    @functools.wraps(method)
    def locked(self, *args, **kwargs):
        with self._history_writer:
            return method(self, *args, **kwargs)

    return locked


class Store:
    def __init__(
        self,
        history_db: Path,
        workspace: Path,
        static_dir: Path | None = None,
        legacy_databases: Iterable[Path] = (),
        *,
        read_only: bool = False,
        profile: str | None = None,
    ) -> None:
        self.history_db = history_db.expanduser().resolve()
        self.workspace = workspace.expanduser().resolve()
        self.static_dir = static_dir.expanduser().resolve() if static_dir else None
        self.read_only = read_only
        self.profile = profile or "NORMAL"
        from . import game_names
        from .managed_club import configure_persistent_cache
        if read_only:
            configure_persistent_cache(None)
            game_names.configure(self.workspace)
        else:
            storage.assert_workspace_outside_saves(self.workspace)
            game_names.configure(self.workspace, self._names_became_available)
            configure_persistent_cache(self.workspace / "save-facts", legacy=self.workspace / "cache")
            storage.remove_leftovers(self.workspace)
        self._roster_preview = None
        self.workspace_registry = WorkspaceRegistry(
            self.workspace, self.history_db, legacy_databases
        )
        # Migrate only the application-owned history DB at startup.  Save files
        # remain outside this path and are never opened writable.
        self._history_initialization_blocked = (
            self.workspace_registry.has_restore_candidate_before_initialization()
        )
        if not self._history_initialization_blocked and not read_only:
            ensure_history_schema(self.history_db)
            if self.profile == "FC27_REFERENCE":
                from .fc27_adapter import ensure_fc27_reference_seed

                ensure_fc27_reference_seed(self.history_db, self.workspace)
        self._cached_game_data = None
        self._search_catalog: tuple[int, list[dict[str, Any]]] | None = None
        self._bootstrap_cache: tuple[tuple[Any, ...], dict[str, Any]] | None = None
        self._catalog_cache: tuple[tuple[Any, ...], dict[str, Any]] | None = None
        self._serialized_cache: dict[str, tuple[tuple[Any, ...], bytes, bytes]] = {}
        self._tenure_cache: dict[tuple[Any, ...], dict[str, Any] | None] = {}
        self._snapshot_version_cache: tuple[tuple[int, str], str] | None = None
        # A committed import becomes the active runtime scope immediately.
        # Settings persistence is best-effort after commit and must not leave
        # this process serving an older snapshot when that derived write fails.
        self._committed_import_scope: tuple[int, int] | None = None
        # Import orchestration state is deliberately process-local.  It reports
        # progress for the UI without changing the existing snapshot/write
        # transaction or persisting a second job database.
        self._import_jobs: dict[str, dict[str, Any]] = {}
        self._import_jobs_lock = threading.Lock()
        self._mini_overlay_cache: tuple[tuple[Any, ...], tuple[Any, ...]] | None = None
        self._backup_lock = threading.Lock()
        self._history_writer = threading.RLock()    # an import and a clean-up never run at the same time
        self._names_thread: threading.Thread | None = None
        self._snapshot_team_cache: dict[int, tuple[dict[int, str], dict[int, dict[str, Any]]]] = {}

    def connect(self) -> sqlite3.Connection:
        if getattr(self, 'read_only', False):
            return self._readonly_history()
        if self._history_initialization_blocked:
            raise ContainerError(
                "A previous Scoutlas database was found. Restore it or explicitly create a new career before initializing a blank canonical database."
            )
        self.history_db.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.history_db)
        connection.row_factory = sqlite3.Row
        ensure_migrations(connection)
        return connection

    def _names_became_available(self) -> None:
        """Prepared views of saves imported without names must be built again."""
        from .fc27_mini import forget_parsed

        forget_parsed()
        self._reset_runtime_caches()
        storage.prune_view_caches(self.workspace / "cache", keep=0)

    def _read_names_for_newest_snapshot(self) -> None:
        """Read (or refresh after a game update) the player names, using a stored save to pick the right data."""
        from . import game_names
        from .fc27_db import find_table, parse_dbs
        from .fc27_save import load_payload_bytes

        with closing(self._readonly_history()) as connection:
            rows = connection.execute(
                "SELECT snapshot_path FROM snapshots WHERE schema_version LIKE '%fc27%' ORDER BY snapshot_id DESC LIMIT 5").fetchall()
        for (path,) in rows:
            try:
                payload = load_payload_bytes(Path(path).read_bytes())
            except OSError:
                continue
            if payload is not None:
                game_names.for_save(game_names.table_ids(find_table(parse_dbs(payload), "CZUM")))
                return

    def warm_names(self) -> None:
        """Prepare the names in the background; a failure only means they are read later, during an import."""
        def run() -> None:
            try:
                self._read_names_for_newest_snapshot()
            except (OSError, ValueError, KeyError, IndexError, sqlite3.Error, ContainerError):
                pass

        if self.profile == "NORMAL" and not self.read_only and not self._history_initialization_blocked and self.history_db.is_file():
            self._names_thread = threading.Thread(target=run, name="scoutlas-names", daemon=True)
            self._names_thread.start()

    def name_source(self) -> dict[str, Any]:
        from . import game_names

        return game_names.info()

    def regen_baseline(self) -> dict[str, Any]:
        """Real high-potential players of the user's own game, used to suggest who a regen replaced."""
        from . import game_names

        if self._names_thread is not None:
            self._names_thread.join(30)             # the names are being read right after the start
        current = game_names.cached()
        return {"status": "ready" if current else "unavailable", "players": current.stars if current else []}

    def set_game_folder(self, path: str) -> dict[str, Any]:
        from . import game_names

        game_names.choose_folder(Path(path))
        self._read_names_for_newest_snapshot()
        return self.name_source()

    def _reset_runtime_caches(self) -> None:
        self._search_catalog = None
        self._bootstrap_cache = None
        self._catalog_cache = None
        self._serialized_cache.clear()
        self._tenure_cache.clear()
        self._mini_overlay_cache = None
        self._snapshot_version_cache = None

    def _snapshot_game_version(self, snapshot_row: sqlite3.Row) -> str:
        """Resolve the active save version once per immutable snapshot identity."""

        snapshot_id = int(snapshot_row["snapshot_id"])
        source_sha256 = str(snapshot_row["source_sha256"] or "")
        cache_key = (snapshot_id, source_sha256)
        cached = getattr(self, "_snapshot_version_cache", None)
        if cached is not None and cached[0] == cache_key:
            return cached[1]

        schema_version = str(snapshot_row["schema_version"] or "").lower()
        if "fc27" in schema_version:
            version = "fc27"
        else:
            snapshot_path = Path(snapshot_row["snapshot_path"])
            try:
                version = detect_save_version(snapshot_path.read_bytes())
            except OSError:
                version = "unknown"
        self._snapshot_version_cache = (cache_key, version)
        return version

    def _set_import_job(self, job_id: str, **updates: Any) -> None:
        with self._import_jobs_lock:
            job = self._import_jobs.get(job_id)
            if job is not None:
                job.update(updates)

    def start_import_job(
        self,
        source: Path,
        *,
        career_date: str | None,
        resolve_game_data: bool,
        career_id: int,
        branch_id: int,
        without_names: bool = False,
    ) -> dict[str, Any]:
        """Run the existing import pipeline off the request thread.

        The worker only changes orchestration: ``import_save`` remains the
        source of truth for parsing, writes, deduplication and diff creation.
        """
        if self.profile == "FC27_REFERENCE":
            return {
                "status": "REFERENCE_PROFILE_READ_ONLY",
                "message": "FC27 Reference is read-only until the FC27 save parser is verified; no snapshot was created.",
            }
        with self._import_jobs_lock:
            active = next(
                (item for item in self._import_jobs.values()
                 if item.get("status") in {"QUEUED", "RUNNING", "DB_COMMITTED"}),
                None,
            )
            if active:
                return {"status": "EXISTING_JOB", "job_id": active["job_id"]}
            job_id = uuid4().hex
            self._import_jobs[job_id] = {
                "job_id": job_id,
                "status": "QUEUED",
                "message": "Verifying the save and preparing the snapshot…",
                "assignment": {"career_id": career_id, "branch_id": branch_id},
                "snapshot_id": None,
                "result": None,
                "error": None,
            }

        def run() -> None:
            self._set_import_job(job_id, status="RUNNING", message="Reading the save and processing players…")

            def progress(snapshot_id: int | None, action: str | None) -> None:
                unchanged = action == "unchanged_snapshot"
                self._set_import_job(
                    job_id,
                    status="DB_COMMITTED",
                    snapshot_id=snapshot_id,
                    action=action,
                    message=(
                        "This save has not changed; keeping the existing snapshot."
                        if unchanged else
                        "Snapshot saved; preparing the player catalog…"
                    ),
                )

            try:
                result = self.import_save(
                    source,
                    career_date=career_date,
                    resolve_game_data=resolve_game_data,
                    career_id=career_id,
                    branch_id=branch_id,
                    progress_callback=progress,
                    without_names=without_names,
                )
                if result.get("status") == "IMPORT_FAILED_BEFORE_COMMIT":
                    self._set_import_job(
                        job_id,
                        status="FAILED",
                        message=result.get("message") or "Import failed before the database commit.",
                        result=result,
                        error=result.get("message"),
                    )
                    return
                has_warnings = result.get("status") == "SNAPSHOT_CREATED_WITH_WARNINGS"
                self._set_import_job(
                    job_id,
                    status="READY",
                    message=(
                        "Snapshot saved; some extra reports could not be prepared."
                        if has_warnings else
                        "Snapshot and player catalog are ready."
                    ),
                    snapshot_id=(result.get("assignment") or {}).get("snapshot_id"),
                    result=result,
                )
            except Exception as error:  # surfaced through the status endpoint
                message = storage.error_text(error)
                self._set_import_job(job_id, status="FAILED", message=message, error=message)

        threading.Thread(target=run, name=f"scoutlas-import-{job_id[:8]}", daemon=True).start()
        return {"status": "ACCEPTED", "job_id": job_id, "assignment": {"career_id": career_id, "branch_id": branch_id}}

    def import_job_status(self, job_id: str) -> dict[str, Any]:
        with self._import_jobs_lock:
            job = self._import_jobs.get(job_id)
            if job is None:
                raise ContainerError("Import job not found or expired.")
            job = dict(job)
        from . import game_names

        if job["status"] == "RUNNING" and game_names.searching():
            job["message"] = "Looking for player names in your game files. This happens once and can take a few minutes."
        return job

    def _initialize_history_explicitly(self) -> None:
        """Initialize a clean DB only after a user action such as New career."""

        ensure_history_schema(self.history_db)
        self._history_initialization_blocked = False

    def workspace_info(self) -> dict[str, Any]:
        payload = self.workspace_registry.info()
        payload["profile"] = self.profile
        payload["reference_scope"] = self.profile == "FC27_REFERENCE"
        return payload

    def restore_workspace(self, database_id: str, confirmation: str) -> dict[str, Any]:
        result = self.workspace_registry.restore(database_id, confirmation)
        self._history_initialization_blocked = False
        ensure_history_schema(self.history_db)
        self._reset_runtime_caches()
        return result

    @staticmethod
    def _diff_summary(diff: Mapping[str, Any], *, snapshot_id: int | None = None) -> dict[str, Any]:
        summary = dict(diff.get("summary") or {})
        if snapshot_id is not None:
            summary["snapshot_id"] = snapshot_id
        return {
            "snapshot_id": summary.get("snapshot_id"),
            "new_count": int(summary.get("new_players", 0) or 0),
            "disappeared_count": int(summary.get("disappeared_players", 0) or 0),
            "changed_count": int(summary.get("changed_players", 0) or 0),
            "overall_rating_changes": int(summary.get("overall_rating_changes", 0) or 0),
            "potential_changes": int(summary.get("potential_changes", 0) or 0),
            "team_link_changes": int(summary.get("team_link_changes", 0) or 0),
        }

    def _committed_roster_summary(self, career_id: int, branch_id: int) -> dict[str, int]:
        summary: dict[str, int] = {}
        with closing(self.connect()) as connection:
            for status, count in connection.execute(
                """
                SELECT status, COUNT(*) FROM career_roster_history
                WHERE career_id = ? AND branch_id = ? GROUP BY status
                """,
                (career_id, branch_id),
            ).fetchall():
                summary[str(status)] = int(count)
        return summary

    def _prepare_committed_bootstrap(
        self, snapshot_id: int, career_id: int, branch_id: int
    ) -> None:
        self._reset_runtime_caches()
        prepared = self.bootstrap(
            prepare=False, career_id=career_id, branch_id=branch_id
        )
        prepared_snapshot_id = (prepared.get("meta") or {}).get("active_snapshot_id")
        if prepared.get("status") != "ready" or prepared_snapshot_id != snapshot_id:
            raise ContainerError(
                f"Committed snapshot {snapshot_id} was not selected by bootstrap"
            )

    def _diff_artifact_path(self, snapshot_id: int) -> Path:
        return self.workspace / "reports" / f"snapshot_{snapshot_id}_diff.json.gz"

    def _read_diff_artifact(self, snapshot_id: int) -> dict[str, Any] | None:
        """Read persisted diff artifact supporting both .json.gz and legacy .json."""

        gz_path = self.workspace / "reports" / f"snapshot_{snapshot_id}_diff.json.gz"
        if gz_path.is_file():
            try:
                with gzip.open(gz_path, "rt", encoding="utf-8") as gz_in:
                    return json.load(gz_in)
            except (gzip.BadGzipFile, EOFError, OSError, json.JSONDecodeError):
                pass
        legacy_path = self.workspace / "reports" / f"snapshot_{snapshot_id}_diff.json"
        if legacy_path.is_file():
            try:
                return json.loads(legacy_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                pass
        return None

    def _write_diff_artifact(self, snapshot_id: int, diff: Mapping[str, Any]) -> Path:
        """Persist the complete diff outside the HTTP response atomically as gzip."""

        path = self._diff_artifact_path(snapshot_id)
        raw_bytes = json.dumps(diff, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        _atomic_write_bytes(path, gzip.compress(raw_bytes, compresslevel=1))
        legacy_raw = path.with_suffix("").with_suffix(".json")
        if legacy_raw.is_file():
            try:
                legacy_raw.unlink()
            except OSError:
                pass
        return path

    def snapshot_diff_page(
        self,
        snapshot_id: int,
        *,
        baseline_snapshot_id: int | None = None,
        player_id: int | None = None,
        offset: int = 0,
        limit: int = 200,
        kind: str | None = None,
    ) -> dict[str, Any]:
        """Read a bounded event slice from a persisted snapshot diff artifact."""

        if offset < 0 or limit < 1:
            raise ValueError("offset must be >= 0 and limit must be >= 1")
        limit = min(limit, 500)
        normalized_kind = str(kind or "ALL").upper()
        allowed_kinds = {"ALL", "NEW", "DISAPPEARED", "RATING", "TEAM_CHANGE", "PLAYSTYLE_PLUS_GAINED"}
        if normalized_kind not in allowed_kinds:
            raise ValueError("kind is not a supported diff event filter")
        diff_source = "computed_read_only"
        cached_payload: dict[str, Any] | None = None
        with closing(self.connect()) as connection:
            target = connection.execute(
                "SELECT snapshot_id, career_id, branch_id, career_date FROM snapshots WHERE snapshot_id = ?",
                (snapshot_id,),
            ).fetchone()
            if target is None:
                raise FileNotFoundError(f"Snapshot {snapshot_id} does not exist")
            previous = connection.execute(
                "SELECT snapshot_id FROM snapshots "
                "WHERE career_id = ? AND branch_id = ? AND snapshot_id < ? "
                "ORDER BY snapshot_id DESC LIMIT 1",
                (target["career_id"], target["branch_id"], snapshot_id),
            ).fetchone()
            previous_snapshot_id = int(previous["snapshot_id"]) if previous else None
            if baseline_snapshot_id is None:
                baseline_snapshot_id = previous_snapshot_id
            baseline = connection.execute(
                "SELECT snapshot_id, career_id, branch_id, career_date FROM snapshots WHERE snapshot_id = ?",
                (baseline_snapshot_id,),
            ).fetchone() if baseline_snapshot_id is not None else None
            if baseline is None:
                raise FileNotFoundError("The baseline snapshot for this diff is unavailable")
            if (baseline["career_id"], baseline["branch_id"]) != (target["career_id"], target["branch_id"]):
                raise ContainerError("Snapshots from different careers or branches cannot be compared.")
            if int(baseline["snapshot_id"]) >= snapshot_id:
                raise ContainerError("Target snapshot must be newer than the baseline within the same branch.")
            cached_payload = self._cached_bootstrap_diff(baseline_snapshot_id, snapshot_id)
            if cached_payload is None:
                persisted = self._read_diff_artifact(snapshot_id)
                if (
                    persisted is not None
                    and persisted.get("diff_logic_version") == DIFF_LOGIC_VERSION
                    and (persisted.get("summary") or {}).get("previous_label") == f"Snapshot {baseline_snapshot_id:02d}"
                ):
                    cached_payload = persisted
            if cached_payload is None:
                baseline_rows = _snapshot_rows(connection, baseline_snapshot_id)
                target_rows = _snapshot_rows(connection, snapshot_id)
                self._resolve_snapshot_identities(connection, baseline_snapshot_id, baseline_rows)
                self._resolve_snapshot_identities(connection, snapshot_id, target_rows)
                artifact = _diff(baseline_rows, target_rows)
                artifact["snapshot_id"] = snapshot_id
        if cached_payload is not None:
            source_events = iter(cached_payload.get("diff_events") or [])
            page_summary = self._interactive_summary(cached_payload.get("summary") or {})
            diff_source = "bootstrap_cache"
        else:
            source_events = self._iter_diff_events(
                artifact,
                baseline_snapshot_id,
                snapshot_id,
                catalog_by_id=self._diff_catalog_by_id(snapshot_id),
            )
            page_summary = self._detailed_diff_summary(artifact)
        events: list[dict[str, Any]] = []
        total = 0
        for event in source_events:
            if player_id is not None and event.get("player_id") != player_id:
                continue
            event_kind = event.get("kind")
            if normalized_kind == "RATING" and event_kind != "FIELD_CHANGE":
                continue
            if normalized_kind not in {"ALL", "RATING"} and event_kind != normalized_kind:
                continue
            if total >= offset and len(events) < limit:
                events.append(event)
            total += 1
        return {
            "status": "diff_supported",
            "snapshot_id": snapshot_id,
            "baseline_snapshot_id": baseline_snapshot_id,
            "summary": page_summary,
            "total": total,
            "offset": offset,
            "limit": limit,
            "kind": normalized_kind,
            "events": events,
            "diff_source": diff_source,
        }

    @staticmethod
    def _leading_events(
        events: Iterable[Mapping[str, Any]],
        ratings: Mapping[int, Mapping[str, Any]],
        limit: int = LEADING_EVENT_LIMIT,
    ) -> dict[str, list[dict[str, Any]]]:
        """The most notable events of each kind: the largest rating moves, and the best players for the rest."""

        groups: dict[str, list[tuple[tuple[int, int], Mapping[str, Any]]]] = {
            key: [] for key in ("overall_up", "overall_down", "potential", "club", "playstyle_plus")
        }
        for event in events:
            kind = event.get("kind")
            if kind == "FIELD_CHANGE":
                delta = event.get("delta")
                if not delta:
                    continue
                key = "potential" if event.get("field") == "POT" else "overall_up" if delta > 0 else "overall_down"
                groups[key].append(((abs(delta), event.get("after") or 0), event))
            elif kind == "PLAYSTYLE_PLUS_GAINED" or (kind == "TEAM_CHANGE" and _is_club_move(event)):
                overall = (ratings.get(event.get("player_id")) or {}).get("overall") or 0
                groups["club" if kind == "TEAM_CHANGE" else "playstyle_plus"].append(((overall, 0), event))
        return {
            key: [
                {name: event.get(name) for name in ("player_id", "name", "before", "after", "delta")}
                for _, event in heapq.nlargest(limit, items, key=lambda item: item[0])
            ]
            for key, items in groups.items()
        }

    def _row_scopes(self, rows: Mapping[str, Mapping[str, Any]], career_gender: str | None = None) -> dict[str, str]:
        """Men or women for every row, decided like the player list decides it.

        ``career_gender`` stands in for the gender of the youth pool when ``rows`` is only a part of a snapshot.
        """

        game_data = self._game_data_or_none()
        youth_gender = _youth_pool_gender(rows) or career_gender
        scopes: dict[str, str] = {}
        for key, row in rows.items():
            _, link = self._career_club_link(row.get("links") or [], game_data)
            scope = _scope_keeping_youth_gender(link.get("team_id"), link, link, youth_gender)
            scopes[key] = _normalise_scope(scope.get("gender_scope"))
        return scopes

    def _diff_catalog_by_id(self, snapshot_id: int) -> dict[int, dict[str, Any]]:
        if not self._search_catalog or self._search_catalog[0] != snapshot_id:
            return {}
        return {
            player["player_id"]: player
            for player in self._search_catalog[1]
            if isinstance(player.get("player_id"), int)
        }

    def _cached_bootstrap_diff(self, baseline_snapshot_id: int, target_snapshot_id: int) -> dict[str, Any] | None:
        if not self._bootstrap_cache:
            return None
        payload = self._bootstrap_cache[1]
        meta = payload.get("meta") or {}
        summary = payload.get("summary") or {}
        if meta.get("active_snapshot_id") != target_snapshot_id:
            return None
        if summary.get("previous_label") != f"Snapshot {baseline_snapshot_id:02d}":
            return None
        return payload

    @staticmethod
    def _interactive_summary(summary: Mapping[str, Any]) -> dict[str, Any]:
        keys = (
            "new_players", "disappeared_players", "changed_players",
            "overall_rating_changes", "potential_changes", "team_link_changes",
            "overall_rating_up", "overall_rating_down", "playstyle_plus_gained",
        )
        return {key: int(summary.get(key, 0) or 0) for key in keys}

    @staticmethod
    def _diff_event_summary(events: Iterable[Mapping[str, Any]], new_players: int, disappeared_players: int) -> dict[str, int]:
        """The figures of the Snapshots page, counted from the events they stand for."""

        summary = dict.fromkeys((
            "overall_rating_changes", "overall_rating_up", "overall_rating_down", "potential_changes",
            "team_link_changes", "club_moves", "playstyle_plus_gained",
        ), 0)
        changed: set[Any] = set()
        for event in events:
            kind = event.get("kind")
            if kind in {"NEW", "DISAPPEARED"}:
                continue
            changed.add(event.get("occurrence_key"))
            if kind == "TEAM_CHANGE":
                summary["team_link_changes"] += 1
                summary["club_moves"] += _is_club_move(event)
            elif kind == "PLAYSTYLE_PLUS_GAINED":
                summary["playstyle_plus_gained"] += 1
            elif event.get("field") == "POT":
                summary["potential_changes"] += 1
            elif event.get("field") == "OVR":
                summary["overall_rating_changes"] += 1
                summary["overall_rating_up" if (event.get("delta") or 0) > 0 else "overall_rating_down"] += 1
        return {**summary, "changed_players": len(changed), "new_players": new_players, "disappeared_players": disappeared_players}

    @staticmethod
    def _detailed_diff_summary(diff: Mapping[str, Any]) -> dict[str, Any]:
        summary = dict(diff.get("summary") or {})
        overall_up = overall_down = playstyle_plus_gained = 0
        for row in diff.get("changed_players", []):
            change = (row.get("field_changes") or {}).get("overall_rating")
            if change and isinstance(change.get("before"), (int, float)) and isinstance(change.get("after"), (int, float)):
                if change["after"] > change["before"]:
                    overall_up += 1
                elif change["after"] < change["before"]:
                    overall_down += 1
            fields_before = row.get("fields_before") or {}
            fields_after = row.get("fields_after") or {}
            before_plus = fields_before.get("playstyles_plus") or []
            after_plus = fields_after.get("playstyles_plus") or []
            had_plus = bool(fields_before.get("has_playstyle_plus") is True or before_plus)
            has_plus = bool(fields_after.get("has_playstyle_plus") is True or after_plus)
            if not had_plus and has_plus:
                playstyle_plus_gained += 1
        summary["overall_rating_up"] = overall_up
        summary["overall_rating_down"] = overall_down
        summary["playstyle_plus_gained"] = playstyle_plus_gained
        return summary

    @staticmethod
    def _compact_diff_record(
        row: Mapping[str, Any],
        snapshot_id: int,
        catalog_player: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        fields = row.get("fields") or {}
        links = row.get("links") or []
        primary_link = links[0] if links else {}
        catalog_player = catalog_player or {}
        positions = [fields.get(f"preferred_position_{index}_label") for index in range(1, 5)]
        positions = [value for value in positions if value not in (None, "", "UNKNOWN")]
        player_id = row.get("player_id")
        display_name = catalog_player.get("display_name") or row.get("display_name") or row.get("name") or "UNKNOWN"
        return {
            "snapshot_id": snapshot_id,
            "occurrence_key": row.get("occurrence_key"),
            "player_id": player_id,
            "display_name": display_name,
            "name": display_name,
            "gender_scope": catalog_player.get("gender_scope") or primary_link.get("gender_scope") or "UNKNOWN",
            "nationality_id": catalog_player.get("nationality_id") or fields.get("nationality_id"),
            "nationality": catalog_player.get("nationality") or fields.get("nationality") or fields.get("nationality_name"),
            "nationality_iso": catalog_player.get("nationality_iso") or fields.get("nationality_iso"),
            "birthdate": catalog_player.get("birthdate") or fields.get("birthdate"),
            "preferred_positions": catalog_player.get("positions") or positions,
            "positions": catalog_player.get("positions") or positions,
            "position": catalog_player.get("position") or (positions[0] if positions else "UNKNOWN"),
            "overall": catalog_player.get("overall") if catalog_player.get("overall") is not None else fields.get("overall_rating"),
            "potential": catalog_player.get("potential") if catalog_player.get("potential") is not None else fields.get("potential"),
            "team": catalog_player.get("team") or primary_link.get("team_name"),
            "team_id": catalog_player.get("team_id") or primary_link.get("team_id"),
            "league": catalog_player.get("league") or primary_link.get("league_name"),
            "league_id": catalog_player.get("league_id") or primary_link.get("league_id"),
            "portrait_url": f"/api/assets/players/{player_id}.png" if isinstance(player_id, int) and player_id < 280000 else None,
            "team_logo_url": f"/api/assets/clubs/{(catalog_player.get('team_id') or primary_link.get('team_id')) - 1}.png" if (isinstance(catalog_player.get('team_id') or primary_link.get('team_id'), int) and (catalog_player.get('team_id') or primary_link.get('team_id')) >= 1) else None,
            "league_logo_url": f"/api/assets/leagues/{(catalog_player.get('league_key') or primary_link.get('league_key') or catalog_player.get('competition_key') or primary_link.get('competition_key')) - 1}.png" if (isinstance(catalog_player.get('league_key') or primary_link.get('league_key') or catalog_player.get('competition_key') or primary_link.get('competition_key'), int) and (catalog_player.get('league_key') or primary_link.get('league_key') or catalog_player.get('competition_key') or primary_link.get('competition_key')) >= 1) else None,
            "player_id_category": "GENERATED" if isinstance(player_id, int) and player_id > 280000 else ("BASE" if isinstance(player_id, int) else "UNKNOWN"),
        }

    def _compact_delta_records(
        self,
        connection: sqlite3.Connection,
        source_snapshot_id: int,
        other_snapshot_id: int,
        catalog_by_id: Mapping[int, Mapping[str, Any]] | None = None,
        career_gender: str | None = None,
    ) -> list[dict[str, Any]]:
        """Load only rows present in source and absent from the other snapshot."""

        catalog_by_id = catalog_by_id or {}
        rows = connection.execute(
            """
            SELECT source.occurrence_key, source.player_id,
                   version.display_name, version.fields_json,
                   version.links_json, version.identity_json
            FROM snapshot_players AS source
            JOIN player_versions AS version
              ON version.player_id IS source.player_id
             AND version.content_hash = source.content_hash
            LEFT JOIN snapshot_players AS other
              ON other.snapshot_id = ?
             AND other.occurrence_key = source.occurrence_key
            WHERE source.snapshot_id = ?
              AND other.occurrence_key IS NULL
            ORDER BY source.occurrence_key
            """,
            (other_snapshot_id, source_snapshot_id),
        ).fetchall()
        raw_rows: dict[str, dict[str, Any]] = {}
        for row in rows:
            identity = json.loads(row[5]) if row[5] else {}
            raw_rows[row[0]] = {
                "occurrence_key": row[0],
                "player_id": row[1],
                "display_name": identity.get("display_name") or row[2],
                "fields": json.loads(row[3]),
                "links": json.loads(row[4]),
            }
        scopes = self._row_scopes(raw_rows, career_gender)
        return [
            {**self._compact_diff_record(raw, source_snapshot_id, catalog_by_id.get(raw["player_id"])), "gender_scope": scopes[key]}
            for key, raw in raw_rows.items()
        ]

    def _bootstrap_cache_path(self, cache_key: tuple[Any, ...]) -> Path:
        digest = hashlib.sha256(json.dumps(cache_key, ensure_ascii=True, default=str).encode("utf-8")).hexdigest()
        return self.workspace / "cache" / f"bootstrap-{digest}.json.gz"

    def _player_catalog_cache_path(self, cache_key: tuple[Any, ...]) -> Path:
        digest = hashlib.sha256(json.dumps(cache_key, ensure_ascii=True, default=str).encode("utf-8")).hexdigest()
        return self.workspace / "cache" / f"player-catalog-{digest}.json.gz"

    def _remember_serialized(
        self,
        kind: str,
        cache_key: tuple[Any, ...],
        raw: bytes,
        compressed: bytes,
    ) -> None:
        if not hasattr(self, "_serialized_cache"):
            self._serialized_cache = {}
        self._serialized_cache[kind] = (cache_key, raw, compressed)

    def _read_serialized_cache(
        self,
        kind: str,
        cache_key: tuple[Any, ...],
        path: Path,
    ) -> tuple[dict[str, Any], bytes, bytes] | None:
        raw_path = path.with_suffix("")
        raw: bytes | None = None
        compressed: bytes | None = None
        try:
            raw = raw_path.read_bytes()
            payload = json.loads(raw)
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            try:
                compressed = path.read_bytes()
                raw = gzip.decompress(compressed)
                payload = json.loads(raw)
            except (OSError, EOFError, gzip.BadGzipFile, json.JSONDecodeError, UnicodeDecodeError):
                return None
        if compressed is None:
            try:
                candidate = path.read_bytes()
                if gzip.decompress(candidate) != raw:
                    return None
                compressed = candidate
            except (OSError, EOFError, gzip.BadGzipFile):
                return None
        self._remember_serialized(kind, cache_key, raw, compressed)
        return payload, raw, compressed

    def _write_serialized_cache(
        self,
        kind: str,
        cache_key: tuple[Any, ...],
        path: Path,
        payload: Mapping[str, Any],
    ) -> None:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        compressed = gzip.compress(raw, compresslevel=1)
        self._remember_serialized(kind, cache_key, raw, compressed)
        if getattr(self, 'read_only', False):
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            storage.ensure_free_space(path.parent, len(raw) + len(compressed))
            raw_path = path.with_suffix("")
            raw_temporary = raw_path.with_suffix(".json.tmp")
            gzip_temporary = path.with_suffix(".gz.tmp")
            raw_temporary.write_bytes(raw)
            gzip_temporary.write_bytes(compressed)
            raw_temporary.replace(raw_path)
            gzip_temporary.replace(path)
            storage.prune_view_caches(path.parent)
        except (OSError, ContainerError):
            return

    def serialized_response(self, kind: str, payload: Mapping[str, Any], accept_gzip: bool) -> tuple[bytes, str | None]:
        cache = self._bootstrap_cache if kind == "bootstrap" else self._catalog_cache
        cache_key = cache[0] if cache else (kind, (payload.get("meta") or {}).get("active_snapshot_id"), payload.get("snapshot_id"))
        remembered = getattr(self, "_serialized_cache", {}).get(kind)
        if remembered is None or remembered[0] != cache_key:
            raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            compressed = gzip.compress(raw, compresslevel=1)
            self._remember_serialized(kind, cache_key, raw, compressed)
            remembered = (cache_key, raw, compressed)
        return (remembered[2], "gzip") if accept_gzip else (remembered[1], None)

    def _read_bootstrap_cache(self, cache_key: tuple[Any, ...]) -> dict[str, Any] | None:
        path = self._bootstrap_cache_path(cache_key)
        cached = self._read_serialized_cache("bootstrap", cache_key, path)
        if cached is None:
            return None
        payload = cached[0]
        meta = payload.get("meta", {})
        if (
            payload.get("status") != "ready"
            or meta.get("active_snapshot_id") != cache_key[0]
            or meta.get("save_hash") != cache_key[1]
            or meta.get("game_data_hash") != cache_key[2]
            or meta.get("playstyle_contract_version") != cache_key[7]
            or meta.get("bootstrap_contract_version") != cache_key[8]
            or meta.get("preparation_status") != "READY"
        ):
            getattr(self, "_serialized_cache", {}).pop("bootstrap", None)
            return None
        return payload

    def _write_bootstrap_cache(self, cache_key: tuple[Any, ...], payload: dict[str, Any]) -> None:
        self._write_serialized_cache("bootstrap", cache_key, self._bootstrap_cache_path(cache_key), payload)

    def _read_player_catalog_cache(self, cache_key: tuple[Any, ...]) -> dict[str, Any] | None:
        cached = self._read_serialized_cache("catalog", cache_key, self._player_catalog_cache_path(cache_key))
        if cached is None:
            return None
        payload = cached[0]
        schema = payload.get("schema") or {}
        if (
            payload.get("status") != "ready"
            or payload.get("snapshot_id") != cache_key[0]
            or schema.get("fingerprint") != PLAYER_CATALOG_FINGERPRINT
        ):
            getattr(self, "_serialized_cache", {}).pop("catalog", None)
            return None
        return payload

    def _write_player_catalog_cache(self, cache_key: tuple[Any, ...], payload: dict[str, Any]) -> None:
        self._write_serialized_cache("catalog", cache_key, self._player_catalog_cache_path(cache_key), payload)

    @staticmethod
    def _catalog_schema() -> dict[str, Any]:
        return {
            "name": "scoutlas.player-catalog",
            "version": PLAYER_CATALOG_VERSION,
            "fingerprint": PLAYER_CATALOG_FINGERPRINT,
            "fields": [*CATALOG_FIELDS, "status_codes"],
            "status_fields": list(CATALOG_STATUS_FIELDS),
            "status_encoding": CATALOG_STATUS_ENCODING,
            "playstyle_fields": list(CATALOG_PLAYSTYLE_FIELDS),
        }

    @staticmethod
    def _compact_player(player: Mapping[str, Any]) -> dict[str, Any]:
        compact = {field: player.get(field) for field in CATALOG_FIELDS}
        league_key = player.get("league_key") if player.get("league_key") is not None else player.get("competition_key")
        compact["league_logo_asset_id"] = league_key - 1 if isinstance(league_key, int) and league_key >= 1 else None
        # Summary highlights are object-shaped and use these derived display
        # aliases directly. Positional catalog rows omit them and the browser
        # recreates them from their numeric identifiers.
        compact.update({
            "snapshot_id": player.get("snapshot_id"),
            "nationality_name": player.get("nationality_name") or player.get("nationality"),
            "pace": player.get("pace") if player.get("pace") is not None else player.get("sprint_speed"),
            "portrait_url": player.get("portrait_url"),
            "team_logo_url": player.get("team_logo_url"),
            "league_logo_url": player.get("league_logo_url"),
        })
        compact["preferred_positions"] = compact.get("positions") or []
        for field in ("playstyles", "playstyles_plus"):
            compact[field] = [
                [item.get(name) for name in CATALOG_PLAYSTYLE_FIELDS]
                for item in (player.get(field) or []) if isinstance(item, Mapping)
            ]
        compact["player_roles"] = [
            [item.get("position"), item.get("name"), item.get("tier")]
            for item in (player.get("player_roles") or []) if isinstance(item, Mapping)
        ]
        field_status = player.get("field_status") or {}
        aliases = {
            "display_name": "name_resolution_status",
            "team": "team_id_status",
        }
        codes: list[str] = []
        for field in CATALOG_STATUS_FIELDS:
            status = field_status.get(field)
            if not status:
                status = player.get(f"{field}_status")
            if not status and field in aliases:
                status = player.get(aliases[field])
            codes.append(CATALOG_STATUS_CODES.get(str(status or "UNKNOWN"), "U"))
        compact["status_codes"] = "".join(codes)
        return compact

    @staticmethod
    def _last_mini_update(connection: sqlite3.Connection, snapshot_id: int) -> dict | None:
        """Newest applied Mini Update on this snapshot (id and in-game date) for the header."""
        table = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mini_updates'").fetchone()
        if not table:
            return None
        columns = {row[1] for row in connection.execute("PRAGMA table_info(mini_updates)")}
        if "projection_version" not in columns:
            return None
        row = connection.execute(
            "SELECT mini_update_id, patch_date FROM mini_updates WHERE previous_snapshot_id=? "
            "AND projection_version IS NOT NULL AND status='APPLIED' ORDER BY patch_date DESC, mini_update_id DESC LIMIT 1",
            (snapshot_id,),
        ).fetchone()
        return {"mini_update_id": row[0], "patch_date": row[1]} if row else None

    @staticmethod
    def _mini_update_signature(connection: sqlite3.Connection, snapshot_id: int) -> tuple[int, int]:
        """Return a cache discriminator for verified patches anchored to a full snapshot."""
        table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='mini_updates'"
        ).fetchone()
        if not table:
            return (0, 0)
        columns = {row[1] for row in connection.execute("PRAGMA table_info(mini_updates)")}
        if "projection_version" not in columns:
            return (0, 0)
        row = connection.execute(
            "SELECT COALESCE(MAX(mini_update_id), 0), COUNT(*) FROM mini_updates "
            "WHERE previous_snapshot_id=? AND projection_version IS NOT NULL AND status='APPLIED'",
            (snapshot_id,),
        ).fetchone()
        return (int(row[0] or 0), int(row[1] or 0))

    @staticmethod
    def _snapshot_player_rows_batch(
        connection: sqlite3.Connection,
        snapshot_id: int,
        player_ids: Iterable[int],
    ) -> dict[str, dict[str, Any]]:
        id_list = list(player_ids)
        if not id_list:
            return {}
        version_columns = {row[1] for row in connection.execute("PRAGMA table_info(player_versions)")}
        status_expression = "pv.field_status_json" if "field_status_json" in version_columns else "'{}'"
        identity_expression = "pv.identity_json" if "identity_json" in version_columns else "NULL"
        evidence_expression = "pv.field_evidence_json" if "field_evidence_json" in version_columns else "NULL"
        shared_texts.load(connection)

        result: dict[str, dict[str, Any]] = {}
        for chunk_start in range(0, len(id_list), 500):
            chunk = id_list[chunk_start : chunk_start + 500]
            placeholders = ",".join("?" for _ in chunk)
            rows = connection.execute(
                f"""
                SELECT sp.occurrence_key, sp.player_id, sp.content_hash,
                       pv.display_name, pv.name_status, pv.fields_json, pv.links_json,
                       {status_expression}, {identity_expression}, {evidence_expression}
                FROM snapshot_players AS sp
                JOIN player_versions AS pv
                  ON pv.player_id IS sp.player_id AND pv.content_hash = sp.content_hash
                WHERE sp.snapshot_id = ? AND sp.player_id IN ({placeholders})
                ORDER BY sp.occurrence_key
                """,
                (snapshot_id, *chunk),
            ).fetchall()
            for row in rows:
                identity = json.loads(row[8]) if row[8] else {}
                fields, field_status = json.loads(row[5]), shared_texts.read_status(row[7])
                item = {
                    "occurrence_key": row[0],
                    "player_id": row[1],
                    "content_hash": row[2],
                    "display_name": row[3],
                    "name_status": row[4],
                    "fields": fields,
                    "links": json.loads(row[6]),
                    "field_status": field_status,
                    "field_evidence": _decode_field_evidence(row[9], fields, field_status),
                }
                item.update({key: identity.get(key) for key in IDENTITY_FIELDS})
                item["display_name"] = identity.get("display_name") or row[3]
                item["name_status"] = identity.get("name_resolution_status") or row[4]
                result[str(row[0])] = item
        return result

    @staticmethod
    def _read_mini_overlay(
        connection: sqlite3.Connection,
        snapshot_id: int,
        career_id: int,
        branch_id: int,
        *,
        include_context: bool = False,
    ):
        """Replay the same scoped, validated field chain used by preview."""
        from .mini_projection import project_players
        from .mini_baseline import replay_mini_baseline
        columns = {r[1] for r in connection.execute('PRAGMA table_info(mini_updates)')}
        if 'projection_version' not in columns:
            return ({}, [], []) if include_context else {}
        meta = connection.execute('SELECT career_date,schema_version FROM snapshots WHERE snapshot_id=? AND career_id=? AND branch_id=?',
                                  (snapshot_id, career_id, branch_id)).fetchone()
        if meta is None:
            return ({}, [], []) if include_context else {}
        ids = [r[0] for r in connection.execute(
            'SELECT DISTINCT pc.player_id FROM mini_update_player_changes pc JOIN mini_updates m '
            'ON m.mini_update_id=pc.mini_update_id WHERE m.previous_snapshot_id=? '
            "AND m.career_id=? AND m.branch_id=? AND m.status='APPLIED' AND m.projection_version='mini-projection-v1'",
            (snapshot_id, career_id, branch_id))]
        rows = list(Store._snapshot_player_rows_batch(connection, snapshot_id, ids).values())
        if str(meta[1] or "").startswith("fc27"):
            from .fc27_mini import club_links_only, _loan_proofs
            baseline, _ = project_players(club_links_only(rows), verified_save_links=True, loan_proofs=_loan_proofs(rows))
        else:
            baseline, _ = project_players(rows, verified_save_links=True)
        current, _, applied, diagnostics = replay_mini_baseline(connection, snapshot_id, career_id, branch_id, baseline, meta[0])
        overlay = {pid: {f: v for f, v in fields.items() if v != baseline[pid].get(f)}
                   for pid, fields in current.items() if fields != baseline[pid]}
        return (overlay, applied, diagnostics) if include_context else overlay

    def _mini_overlay(self, connection: sqlite3.Connection, snapshot_id: int, career_id: int, branch_id: int):
        """One replay per snapshot and Mini Update state; opening a career asks for it several times."""
        key = (snapshot_id, career_id, branch_id, self._mini_update_signature(connection, snapshot_id))
        cached = getattr(self, "_mini_overlay_cache", None)
        if cached is None or cached[0] != key:
            cached = (key, self._read_mini_overlay(connection, snapshot_id, career_id, branch_id, include_context=True))
            self._mini_overlay_cache = cached
        overlay, applied, diagnostics = cached[1]
        return {pid: dict(fields) for pid, fields in overlay.items()}, list(applied), copy.deepcopy(diagnostics)

    def _snapshot_team_league_maps(
        self,
        players: list[dict[str, Any]],
    ) -> tuple[dict[int, str], dict[int, dict[str, Any]]]:
        """Build complete team_id -> name and team_id -> league maps for Mini Update overlays.

        Reads the verified FC27 snapshot file's lyxL/onMQ/qdZF tables once per snapshot_id
        so transferred players NEVER fall back to 'Team <id>' when FC26 game_data is absent.
        """
        teams_map: dict[int, str] = {
            111591: "Free agents",
            131367: "Free agents (women)",
        }
        leagues_map: dict[int, dict[str, Any]] = {}

        snap_id = None
        for p in players:
            sid = p.get("snapshot_id") or p.get("data_snapshot_id")
            if isinstance(sid, int):
                snap_id = sid
                break

        if snap_id is not None:
            cached = self._snapshot_team_cache.get(snap_id)
            if cached is None:
                snap_teams: dict[int, str] = {}
                snap_leagues: dict[int, dict[str, Any]] = {}
                try:
                    with closing(self._readonly_history()) as conn:
                        row = conn.execute(
                            "SELECT snapshot_path FROM snapshots WHERE snapshot_id = ?",
                            (snap_id,),
                        ).fetchone()
                    if row and row[0] and Path(row[0]).is_file():
                        from .fc27_save import (
                            load_payload_bytes, _player_db,
                            LEGACY_FREE_AGENT_TEAM_IDS, LEGACY_YOUTH_POOL_TEAM_ID, YOUTH_POOL_NAME_PREFIX,
                        )
                        from .game_data import _decode_teams, _decode_leagues
                        payload = load_payload_bytes(Path(row[0]).read_bytes())
                        if payload is not None:
                            block, database = _player_db(payload)
                            raw_teams, _ = _decode_teams(block, database)
                            raw_leagues, _ = _decode_leagues(block, database)
                            snap_teams.update(raw_teams)
                            snap_leagues.update(raw_leagues)
                            for tid, tname in raw_teams.items():
                                if isinstance(tname, str) and tname in LEGACY_FREE_AGENT_TEAM_IDS:
                                    ltid = LEGACY_FREE_AGENT_TEAM_IDS[tname]
                                    snap_teams[ltid] = "Free agents" if ltid == 111591 else "Free agents (women)"
                                    if tid in raw_leagues:
                                        snap_leagues[ltid] = raw_leagues[tid]
                                elif isinstance(tname, str) and tname.startswith(YOUTH_POOL_NAME_PREFIX):
                                    snap_teams[LEGACY_YOUTH_POOL_TEAM_ID] = tname
                                    if tid in raw_leagues:
                                        snap_leagues[LEGACY_YOUTH_POOL_TEAM_ID] = raw_leagues[tid]
                except Exception:
                    pass
                cached = (snap_teams, snap_leagues)
                self._snapshot_team_cache[snap_id] = cached
            teams_map.update(cached[0])
            leagues_map.update(cached[1])

        # Also harvest any already-resolved team/league pairs directly from the snapshot players
        for p in players:
            tid = p.get("team_id")
            tname = p.get("team")
            if isinstance(tid, int) and isinstance(tname, str) and tname.strip() and not tname.startswith("Team "):
                teams_map.setdefault(tid, tname)
                if tid not in leagues_map and p.get("league"):
                    leagues_map[tid] = {
                        "league_name": p.get("league"),
                        "league_id": p.get("league_id"),
                        "league_key": p.get("league_key") if p.get("league_key") is not None else p.get("competition_key"),
                    }
        return teams_map, leagues_map

    @staticmethod
    def _is_international_team(
        team_id: int | None,
        game_data: Any,
        leagues_map: Mapping[int, Mapping[str, Any]] | None = None,
    ) -> bool:
        if team_id is None:
            return False
        info = (leagues_map.get(team_id) if leagues_map else None) or (
            game_data.leagues.get(team_id) if game_data else None
        )
        if not info:
            return False
        lname = str(info.get("league_name") or "")
        return (
            lname in ("International", "International Women")
            or info.get("league_id") in (75, 78, 222)
            or info.get("league_key") in (77, 79, 2135)
            or info.get("competition_key") in (77, 79, 2135)
        )

    def _apply_mini_overlay(
        self,
        players: list[dict[str, Any]],
        overlay: Mapping[int, Mapping[str, FieldState]],
    ) -> None:
        """Expose sparse current-state fields while preserving full evidence payloads."""
        if not overlay:
            return
        snapshot_teams, snapshot_leagues = self._snapshot_team_league_maps(players)
        game_data = self._cached_game_data
        if game_data is None and not snapshot_teams:
            try:
                game_data = load_game_data(None, self.workspace)
                self._cached_game_data = game_data
            except (ContainerError, OSError):
                game_data = None
        for player in players:
            fields = overlay.get(player.get("player_id"))
            if not fields:
                continue
            # Keep the immutable full-snapshot team link beside any sparse
            # Mini Update overlay.  My Team membership must not be expanded by
            # a transient match/tournament team assignment unless the same
            # player also carries a verified managed-club contract.
            player.setdefault("snapshot_team_id", player.get("team_id"))
            player.setdefault("snapshot_team_name", player.get("team"))
            player["mini_projection"] = {
                name: {"value": state.value, "confidence": state.confidence, "provenance": list(state.provenance)}
                for name, state in fields.items()
            }
            team_state = fields.get("team_id")
            if team_state and isinstance(team_state.value, (tuple, list)):
                candidate_ids = [int(v) for v in team_state.value if isinstance(v, (int, str)) and str(v).isdigit()]
                if candidate_ids and team_state.confidence == "VERIFIED":
                    clubs = [
                        tid for tid in candidate_ids
                        if not self._is_international_team(tid, game_data, snapshot_leagues)
                    ]
                    team_id = clubs[0] if clubs else candidate_ids[0]
                    player["team_id"] = team_id
                    player["team_id_status"] = "VERIFIED"
                    player["team"] = (
                        snapshot_teams.get(team_id)
                        or (game_data.teams.get(team_id) if game_data else None)
                        # the youth pool is a relabelled team id: its name only exists on the snapshot link
                        or (player.get("snapshot_team_name") if team_id == player.get("snapshot_team_id") else None)
                        or f"Team {team_id}"
                    )
                    player["team_logo_url"] = (
                        None if team_id in (111591, 131367, 112263)
                        else f"/api/assets/clubs/{team_id - 1}.png"
                    )
                    if team_id in (111591, 131367):
                        player["free_agent"] = True
                        player["roster_type"] = "FREE_AGENT"
                        player["roster_status"] = "COMPUTED"
                        player["league"] = "Free Agents League"
                        player["league_id"] = 210
                        player["league_key"] = 381
                        player["league_status"] = "COMPUTED"
                        player["league_logo_url"] = None
                        if "field_status" in player and isinstance(player["field_status"], dict):
                            player["field_status"]["free_agent"] = "COMPUTED"
                            player["field_status"]["roster_type"] = "COMPUTED"
                        if "evidence" in player and isinstance(player["evidence"], dict):
                            player["evidence"]["free_agent"] = {
                                "value": True,
                                "status": "COMPUTED",
                                "source": "Mini update transfer to free agent pool (NG - FA)",
                                "provenance": "MINI_UPDATE_SAVE",
                            }
                    else:
                        player["free_agent"] = None
                        player["roster_type"] = "CURRENT_SQUAD"
                        player["roster_status"] = "COMPUTED"
                        if "field_status" in player and isinstance(player["field_status"], dict):
                            player["field_status"]["free_agent"] = "COMPUTED"
                            player["field_status"]["roster_type"] = "COMPUTED"
                        if "evidence" in player and isinstance(player["evidence"], dict):
                            player["evidence"]["free_agent"] = {
                                "value": None,
                                "status": "COMPUTED",
                                "source": f"Mini update transfer to club ({player['team']})",
                                "provenance": "MINI_UPDATE_SAVE",
                            }
                        info = snapshot_leagues.get(team_id) or (
                            game_data.leagues.get(team_id) if game_data else None
                        )
                        if info:
                            player["league"] = info.get("league_name")
                            player["league_id"] = info.get("league_id")
                            lkey = info.get("league_key")
                            player["league_key"] = lkey
                            player["league_status"] = "VERIFIED"
                            player["league_logo_url"] = (
                                f"/api/assets/leagues/{int(lkey) - 1}.png"
                                if isinstance(lkey, int) and lkey >= 1 else None
                            )
                elif not candidate_ids:
                    player["team_id"], player["team"], player["team_id_status"] = None, None, "UNKNOWN"
            league_state = fields.get("league_id")
            if "team_id" not in fields and league_state and isinstance(league_state.value, (tuple, list)) and len(league_state.value) == 1 and league_state.confidence == "VERIFIED":
                league_id = int(league_state.value[0])
                player["league_id"] = league_id
                player["league_status"] = "VERIFIED"
                info = next(
                    (v for v in snapshot_leagues.values() if v.get("league_id") == league_id),
                    None,
                ) or (
                    next((v for v in game_data.leagues.values() if v.get("league_id") == league_id), None)
                    if game_data else None
                )
                if info:
                    player["league"] = info.get("league_name")
                    lkey = info.get("league_key")
                    player["league_key"] = lkey
                    player["league_logo_url"] = (
                        f"/api/assets/leagues/{int(lkey) - 1}.png"
                        if isinstance(lkey, int) and lkey >= 1 else None
                    )
            contract_state = fields.get("contract_year")
            if contract_state and isinstance(contract_state.value, int) and contract_state.value > 0:
                player["contract_year"] = contract_state.value
                player["field_status"]["contract_year"] = contract_state.confidence
                player["evidence"]["contract_year"] = {
                    "value": contract_state.value, "status": contract_state.confidence,
                    "source": " + ".join(contract_state.provenance), "provenance": "MINI_UPDATE_SAVE",
                }
                day = player.get("career_date")
                if day:
                    remaining = (2000 + contract_state.value if contract_state.value < 100 else contract_state.value) - _season_end_year(day)
                    player["contract_years_remaining"] = remaining
                    player["contract_years_remaining_status"] = "COMPUTED" if remaining >= 0 else "HEURISTIC"
                    player["field_status"]["contract_years_remaining"] = player["contract_years_remaining_status"]
                    player["evidence"]["contract_years_remaining"] = {
                        "value": remaining, "status": player["contract_years_remaining_status"],
                        "source": "Mini contract end year - end year of the current season (0 = ends this season)", "provenance": "SAVE_DERIVED",
                    }

    @staticmethod
    def _apply_mini_ratings(players: list[dict[str, Any]], info: Mapping[str, Any] | None) -> None:
        """Current OVR/POT from the newest applied Mini Update; attributes stay as in the full snapshot."""
        if not info or not info.get("ratings"):
            return
        ratings = info["ratings"]
        source = {"mini_update_id": info["mini_update_id"], "patch_date": info["patch_date"]}
        for player in players:
            # Ages move with the in-game date: recompute at the Mini Update date so a birthday between
            # the full snapshot and the update is not missed (matters for the age <= 21 style filters).
            aged = _age(player.get("birthdate"), info["patch_date"]) if info.get("patch_date") else None
            if aged is not None:
                player["age"] = aged
                age_evidence = player.get("evidence", {}).get("age") if isinstance(player.get("evidence"), dict) else None
                if isinstance(age_evidence, dict):
                    age_evidence["value"] = aged
            # Seasons roll over on 1 July: when the update is in a later season than the full snapshot,
            # "contract years remaining" (computed at the snapshot date) is one lower per season passed.
            remaining = player.get("contract_years_remaining")
            snapshot_day = player.get("career_date")
            if info.get("patch_date") and snapshot_day and isinstance(remaining, int) and not isinstance(remaining, bool):
                try:
                    passed = _season_end_year(str(info["patch_date"])) - _season_end_year(str(snapshot_day))
                except ValueError:
                    passed = 0
                if passed > 0:
                    remaining -= passed
                    status = "COMPUTED" if remaining >= 0 else "HEURISTIC"
                    player["contract_years_remaining"] = remaining
                    player["contract_years_remaining_status"] = status
                    if isinstance(player.get("field_status"), dict):
                        player["field_status"]["contract_years_remaining"] = status
                    if isinstance(player.get("evidence"), dict):
                        player["evidence"]["contract_years_remaining"] = {
                            "value": remaining, "status": status, "provenance": "SAVE_DERIVED",
                            "source": "contract end year - end year of the season at the Mini Update date; 0 = ends this season",
                        }
            pair = ratings.get(player.get("player_id"))
            if not pair:
                continue
            ovr, pot = pair
            for key, value, names in (("overall_rating", ovr, ("overall", "overall_rating")), ("potential", pot, ("potential",))):
                if value is None:
                    continue
                for name in names:
                    player[name] = value
                if isinstance(player.get("field_status"), dict):
                    player["field_status"][key] = "VERIFIED"
                if isinstance(player.get("evidence"), dict):
                    player["evidence"][key] = {
                        "value": value, "status": "VERIFIED",
                        "source": f"Mini Update {info['mini_update_id']:02d} save · CZUM {key}", "provenance": "MINI_UPDATE_SAVE",
                    }
            player["rating_source"] = source

    def _make_catalog_payload(
        self,
        cache_key: tuple[Any, ...],
        snapshot_id: int,
        scope: Mapping[str, Any],
        players: list[dict[str, Any]],
        started_at: float,
    ) -> dict[str, Any]:
        rows = [[player.get(field) for field in CATALOG_FIELDS] + [player["status_codes"]] for player in players]
        return {
            "status": "ready",
            "snapshot_id": snapshot_id,
            "scope": dict(scope),
            "schema": self._catalog_schema(),
            "count": len(rows),
            "scope_count": sum(1 for player in players if _scope_matches(player, str(scope.get("gender_scope") or "UNKNOWN"))),
            "rows": rows,
            "metrics": {
                "prepare_ms": round((perf_counter() - started_at) * 1000, 1),
                "cache": 0.0,
            },
        }

    def catalog_etag(self, payload: Mapping[str, Any]) -> str:
        # The cache key carries the Mini Update signature: the same snapshot has different rows after each update.
        cache = self._catalog_cache
        identity = {
            "context": cache[0] if cache and cache[1] is payload else None,
            "snapshot_id": payload.get("snapshot_id"),
            "scope": payload.get("scope"),
            "fingerprint": (payload.get("schema") or {}).get("fingerprint"),
        }
        digest = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str).encode("utf-8")).hexdigest()
        return f'"{digest}"'

    @staticmethod
    def bootstrap_etag(payload: Mapping[str, Any]) -> str:
        """Stable validator for one immutable bootstrap context."""
        meta = payload.get("meta", {})
        scope = payload.get("scope") or meta.get("scope") or {}
        identity = {
            "snapshot_id": meta.get("active_snapshot_id"),
            "source_hash": meta.get("save_hash"),
            "game_data_hash": meta.get("game_data_hash"),
            "career_id": scope.get("career_id"),
            "branch_id": scope.get("branch_id"),
            "gender_scope": scope.get("gender_scope"),
            "scope_source": scope.get("scope_source"),
            "scope_status": scope.get("scope_status"),
            "competition_scope": scope.get("competition_scope"),
            "playstyle_contract_version": meta.get("playstyle_contract_version"),
            "roster_source": (payload.get('my_team') or {}).get('source_sha256'),
            "roster_preview": meta.get('roster_preview'),
        }
        digest = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str).encode("utf-8")).hexdigest()
        return f'"{digest}"'

    def get_asset(self, kind: str, asset_id: int) -> bytes | None:
        """Read an image from this computer only: Scoutlas never downloads player, club or league images."""
        if kind not in {"players", "clubs", "leagues"}:
            return None
        prefix = "l" if kind in ("clubs", "leagues") else "p"
        candidates: list[Path] = []
        # 1. Images already in this workspace
        assets_dir = self.workspace / "assets" / kind
        candidates.append(assets_dir / f"{asset_id}.png")
        # 2. The user's own image pack: game_assets/{players,clubs,leagues}/<id>.png
        game_assets_dir = self.workspace / "game_assets" / kind
        if game_assets_dir.is_dir():
            for stem in (f"{asset_id}", f"{prefix}{asset_id}"):
                for ext in (".png", ".webp", ".jpg"):
                    candidates.append(game_assets_dir / f"{stem}{ext}")
        # 3. Images of another Scoutlas workspace on this computer
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            for sibling in ("Scoutlas-27", "Scoutlas"):
                sib_dir = Path(local_app) / sibling / "assets" / kind
                if sib_dir != assets_dir:
                    candidates.append(sib_dir / f"{asset_id}.png")
        for path in candidates:
            try:
                if path.is_file() and path.stat().st_size > 200:
                    return path.read_bytes()
            except OSError:
                continue
        return None

    def snapshot_list(
        self,
        connection: sqlite3.Connection,
        *,
        career_id: int | None = None,
        branch_id: int | None = None,
    ) -> list[dict[str, Any]]:
        snapshot_columns = {row[1] for row in connection.execute("PRAGMA table_info(snapshots)")}
        if not snapshot_columns:
            return []
        has_career = "career_id" in snapshot_columns
        if career_id is not None and branch_id is not None and has_career:
            rows = connection.execute(
                "SELECT * FROM snapshots WHERE career_id = ? AND branch_id = ? ORDER BY snapshot_id DESC",
                (career_id, branch_id),
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT * FROM snapshots ORDER BY snapshot_id DESC"
            ).fetchall()
        return [
            {
                "snapshot_id": row["snapshot_id"],
                "label": f"Snapshot {row['snapshot_id']:02d}",
                "career_date": row["career_date"],
                "career_date_source": row["career_date_source"] if "career_date_source" in snapshot_columns else None,
                "career_date_status": row["career_date_status"] if "career_date_status" in snapshot_columns else "UNKNOWN",
                "career_date_original": row["career_date_original"] if "career_date_original" in snapshot_columns else None,
                "imported_at": row["imported_at"],
                "player_count": row["player_count"],
                "source_hash": row["source_sha256"],
                "source_hash_short": f"{row['source_sha256'][:8]}…{row['source_sha256'][-4:]}",
                "career_id": row["career_id"] if has_career else None,
                "branch_id": row["branch_id"] if has_career else None,
                "status": "VERIFIED",
            }
            for row in rows
        ]

    def _scope_context(
        self, connection: sqlite3.Connection, career_id: int, branch_id: int
    ) -> dict[str, Any]:
        row = connection.execute(
            "SELECT b.*, c.label AS career_label, c.created_at AS career_created_at "
            "FROM branches b JOIN careers c ON c.career_id = b.career_id "
            "WHERE b.career_id = ? AND b.branch_id = ?",
            (career_id, branch_id),
        ).fetchone()
        if row is None:
            raise ContainerError(f"Branch {branch_id} does not belong to career {career_id}")
        snapshot_count = int(
            connection.execute(
                "SELECT COUNT(*) FROM snapshots WHERE career_id = ? AND branch_id = ?",
                (career_id, branch_id),
            ).fetchone()[0]
        )
        scope = _scope_metadata(row)
        scope.update({
            "career_name": row["career_label"],
            "career_label": row["career_label"],
            "branch_name": row["label"],
            "workspace_name": f"{row['career_label']} / {row['label']}",
            "snapshot_count": snapshot_count,
        })
        return scope

    def _active_scope_ids(
        self,
        connection: sqlite3.Connection,
        career_id: int | None,
        branch_id: int | None,
    ) -> tuple[int, int] | None:
        if (career_id is None) != (branch_id is None):
            raise ContainerError("career_id and branch_id must be selected together")
        requested = (
            (career_id, branch_id)
            if career_id is not None and branch_id is not None
            else self._committed_import_scope
            or self.workspace_registry.load_active_scope()
        )
        if requested is not None:
            valid = connection.execute(
                "SELECT 1 FROM branches WHERE career_id = ? AND branch_id = ?",
                requested,
            ).fetchone()
            if valid:
                return int(requested[0]), int(requested[1])
            if career_id is not None:
                raise ContainerError(
                    f"Branch {branch_id} does not belong to career {career_id}"
                )
        available = connection.execute(
            "SELECT s.career_id, s.branch_id "
            "FROM snapshots s WHERE s.career_id IS NOT NULL AND s.branch_id IS NOT NULL "
            "GROUP BY s.career_id, s.branch_id ORDER BY MAX(s.snapshot_id) DESC"
        ).fetchall()
        # An unset active scope is an intentional first-use/selection state.
        # Do not silently open the only career: the user must explicitly choose
        # it from the workspace entry screen before player data is loaded.
        return None

    def activate_workspace(self, career_id: int, branch_id: int) -> dict[str, Any]:
        if self._history_initialization_blocked or not self.history_db.is_file():
            raise ContainerError("Create or restore a career database before opening a workspace")
        with closing(self.connect()) as connection:
            scope = self._scope_context(connection, career_id, branch_id)
        self.workspace_registry.save_active_scope(career_id, branch_id)
        self._committed_import_scope = (career_id, branch_id)
        self._reset_runtime_caches()
        return {"status": "active", "scope": scope, "workspace": self.workspace_info()}

    def _game_data(self) -> dict[str, Any]:
        path = self.workspace / "game_data" / "metadata.json"
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def _last_import(self) -> dict[str, Any] | None:
        path = self.workspace / "reports" / "last-import.json"
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def empty_bootstrap(
        self,
        *,
        status: str = "no_snapshot",
        scope: Mapping[str, Any] | None = None,
        snapshots: list[dict[str, Any]] | None = None,
        message: str | None = None,
    ) -> dict[str, Any]:
        scope_payload = dict(scope or _scope_metadata(None))
        return {
            "status": status,
            "message": message,
            "meta": {
                "prototype": False,
                "active_snapshot_id": None,
                "save_player_count": 0,
                "filterable_player_count": 0,
                "unique_player_id_count": 0,
                "verified_player_count": 0,
                "unknown_player_count": 0,
                "verified_save_field_count": 0,
                "save_field_count": 0,
                "game_data_name_count": 0,
                "game_data_team_count": 0,
                "full_name_resolved": 0,
                "common_name_only": 0,
                "first_name_only": 0,
                "last_name_only": 0,
                "unresolved_names": 0,
                "resolved_teams": 0,
                "unresolved_teams": 0,
                "total_installed_game_data_name_records": 0,
                "parser_version": "0.1.0",
                "bootstrap_contract_version": BOOTSTRAP_CONTRACT_VERSION,
                "schema_version": "UNKNOWN",
                "save_hash": None,
                "game_data_hash": None,
                "import_status": "NO_SNAPSHOT",
                "read_only": True,
            "field_availability": {},
            "scope": scope_payload,
            },
            "snapshots": snapshots or [],
            "summary": {"new_players": 0, "disappeared_players": 0, "changed_players": 0,
                        "overall_rating_changes": 0, "overall_rating_up": 0,
                        "overall_rating_down": 0, "potential_changes": 0,
                        "team_link_changes": 0, "previous_label": None,
                        "confidence": {"VERIFIED": 0, "COMPUTED": 0, "HEURISTIC": 0, "UNKNOWN": 0},
                        "name_identity_confidence": {"VERIFIED": 0, "COMPUTED": 0, "HEURISTIC": 0, "UNKNOWN": 0},
                        "confidence_counts": {"VERIFIED": 0, "UNKNOWN": 0},
                        "field_coverage": {"VERIFIED": 0, "COMPUTED": 0, "HEURISTIC": 0, "UNKNOWN": 0},
                        "field_coverage_counts": {"VERIFIED": 0, "COMPUTED": 0, "HEURISTIC": 0, "UNKNOWN": 0}},
            "diff_events": [],
            "new_player_ids": [],
            "season_new_player_ids": [],
            "season_label": None,
            "catalog": {
                "status": "not_available",
                "endpoint": "/api/player-catalog",
                "count": 0,
                "schema": self._catalog_schema(),
                "highlights": [],
                "candidate_summary": {"status": "NOT_AVAILABLE", "count": 0},
            },
            "field_availability": {},
            "data_health": {
                "save_player_count": 0,
                "field_availability": {},
                "scope": scope_payload,
            },
            "my_team": {
                "status": "UNKNOWN",
                "managed_club_id": None,
                "managed_club_name": None,
                "snapshot_id": None,
                "career_date": None,
                "players": [],
                "counts": {"ACTIVE": 0, "LOANED_IN": 0, "LOANED_OUT": 0, "RETURNED_TO_PARENT": 0, "YOUTH_SQUAD": 0, "SCOUTED": 0, "TRANSFERRED": 0, "NOT_VISIBLE": 0, "UNKNOWN": 0, "CONFLICTING_EVIDENCE": 0},
                "provenance": "CAREER_CLUB_TENURE",
            },
            "last_import": self._last_import(),
            "scope": scope_payload,
            "workspace": self.workspace_info(),
        }

    @_gc_paused
    @_one_writer
    def import_save(self, source_path: Path, career_date: str | None, resolve_game_data: bool = True,
                    career_id: int | None = None, branch_id: int | None = None,
        progress_callback: Callable[[int | None, str | None], None] | None = None,
        without_names: bool = False) -> dict[str, Any]:
        from .save_scanner import read_save_header
        assignment = {
            "snapshot_id": None,
            "career_id": career_id,
            "branch_id": branch_id,
        }

        copied_path: Path | None = None

        def failed_before_commit(cause: Exception | str, **extra: Any) -> dict[str, Any]:
            message = storage.error_text(cause)
            if copied_path is not None:
                self._discard_failed_copy(copied_path, source_path)
            return {
                "status": "IMPORT_FAILED_BEFORE_COMMIT",
                "message": message,
                "warnings": [],
                "assignment": assignment,
                **extra,
            }

        if self.profile == "FC27_REFERENCE":
            return failed_before_commit(
                "FC27 Reference is read-only until the FC27 save parser is verified; no snapshot was created.",
                error_code="REFERENCE_PROFILE_READ_ONLY",
            )

        try:
            if career_id is None or branch_id is None:
                raise ContainerError("Choose a career and branch before importing the save.")
            with closing(self.connect()) as connection:
                assigned_branch = connection.execute(
                    "SELECT 1 FROM branches WHERE branch_id = ? AND career_id = ?",
                    (branch_id, career_id),
                ).fetchone()
                if assigned_branch is None:
                    raise ContainerError(f"Branch {branch_id} does not belong to career {career_id}")
            storage.ensure_free_space(self.history_db.parent, storage.FULL_IMPORT_SPACE)
            snapshot = snapshot_file(source_path, self.workspace)
            snapshot_path = copied_path = Path(snapshot.snapshot_path)
            header = read_save_header(snapshot_path)
            if header.error:
                raise ContainerError(f"Could not read save header: {header.error}")
            if header.game_version == "fc27":
                # FC27 career saves are Zstandard-wrapped; fc27_save decodes the payload directly.
                structural = None
                structural_payload = {"status": "structure_supported", "compatibility": "fc27-zstd-payload", "schema_id": "fc27-cmmgr-structural-v1"}
            else:
                structural = analyze_snapshot(snapshot)
                structural_payload = structural.to_dict()
                if structural.status != "structure_supported":
                    return failed_before_commit(
                        "The save structure is not supported; no snapshot was committed.",
                        error=structural_payload,
                    )

            warnings: list[str] = []
            if header.game_version == "fc27":
                if header.calendar_date_status == "VERIFIED" and header.valid_in_game_date:
                    if career_date is not None and career_date != header.valid_in_game_date:
                        raise ContainerError("The client-supplied date does not match verified save evidence.")
                    career_date = header.valid_in_game_date
                    career_date_source = header.calendar_date_source
                    career_date_status = header.calendar_date_status
                else:
                    if not career_date:
                        raise ContainerError(
                            "DATE_REQUIRED_USER_CONFIRMATION: Scoutlas could not read the in-game date from this FC27 save "
                            "(for example on transfer-deadline day). Enter it from the in-game save screen. "
                            "No snapshot or database rows were created."
                        )
                    try:
                        date.fromisoformat(career_date)
                    except ValueError as error:
                        raise ContainerError("The user-confirmed career date must use YYYY-MM-DD.") from error
                    career_date_source = "USER_CONFIRMED_IN_GAME"
                    career_date_status = "USER_CONFIRMED"
                from .fc27_save import build_fc27_save_report, fc27_managed_club_proof
                from .managed_club import remember_fc27_proof

                semantic = build_fc27_save_report(
                    snapshot,
                    career_date=career_date,
                    manager_profile=header.fingerprint_dict(),
                )
                # The proof needs only player ids and team links, which the report already carries.
                # Without this, write_history_snapshot decodes the whole save a second time.
                remember_fc27_proof(snapshot.snapshot_sha256, fc27_managed_club_proof(b"", {
                    "managed_club_raw_id": semantic["managed_club_id"], "players": semantic["players"],
                }))
                game_data_report = semantic.get("game_data")
                if not semantic["names_available"] and not without_names:
                    return failed_before_commit(
                        "Player names could not be read from your game. Choose the EA SPORTS FC 27 folder and try again.",
                        error_code="GAME_NAMES_REQUIRED",
                    )
            else:
                if header.calendar_date_status != "VERIFIED" or not header.valid_in_game_date:
                    raise ContainerError(
                        "DATE_UNAVAILABLE: Scoutlas could not verify the current in-game date. "
                        "No snapshot or database rows were created."
                    )
                if career_date is not None and career_date != header.valid_in_game_date:
                    raise ContainerError("The client-supplied date does not match verified save evidence.")
                career_date = header.valid_in_game_date
                semantic = extract_semantic(snapshot, structural)
                game_data_report = None
                if resolve_game_data:
                    try:
                        game_data = load_game_data(None, self.workspace)
                        semantic = enrich_semantic(semantic, game_data)
                        game_data_report = game_data.to_report()
                    except (ContainerError, OSError) as error:
                        warnings.append(f"game_data: Installed game-data pool was not resolved: {error}")
                career_date_source = header.calendar_date_source
                career_date_status = header.calendar_date_status
            career = date.fromisoformat(career_date) if career_date else None
            verification = build_verification_report(semantic, career_date=career)
            history_path, diff = write_history_snapshot(
                semantic, self.history_db, career_date=career_date,
                career_date_source=career_date_source,
                career_date_status=career_date_status,
                career_id=career_id, branch_id=branch_id,
            )
        except Exception as error:
            return failed_before_commit(error)

        snapshot_id = int(diff.get("snapshot_id")) if diff.get("snapshot_id") is not None else None
        assignment["snapshot_id"] = snapshot_id
        self._committed_import_scope = (career_id, branch_id)
        try:
            derived_scope = _normalise_scope(semantic.get("derived_gender_scope")) if isinstance(semantic, Mapping) else "UNKNOWN"
            if derived_scope in {"MEN", "WOMEN"}:
                with closing(self._writable_history()) as scope_conn:
                    current = scope_conn.execute("SELECT scope_source FROM branches WHERE branch_id = ? AND career_id = ?", (branch_id, career_id)).fetchone()
                    # Never overwrite a choice the user made; only fill an unset scope.
                    if current is not None and str(current["scope_source"] or "UNKNOWN") in {"UNKNOWN", "SAVE_DERIVED"}:
                        for table, key, key_id in (("careers", "career_id", career_id), ("branches", "branch_id", branch_id)):
                            scope_conn.execute(
                                f"UPDATE {table} SET gender_scope = ?, scope_source = 'SAVE_DERIVED', scope_status = 'COMPUTED', competition_scope = ? WHERE {key} = ?",
                                (derived_scope, derived_scope, key_id))
                        scope_conn.commit()
        except Exception:
            pass  # scope stays UNKNOWN; the user can still pick it manually
        warning_artifacts: list[str] = []

        def derived_warning(artifact: str, error: Exception) -> None:
            if artifact not in warning_artifacts:
                warning_artifacts.append(artifact)
            warnings.append(f"{artifact}: {error}")

        try:
            if progress_callback is not None:
                progress_callback(snapshot_id, str(diff.get("status") or "snapshot_created"))
        except Exception as error:
            derived_warning("ui_bootstrap", error)

        report_dir = self.workspace / "reports"
        verification_path = report_dir / f"verification-{snapshot.snapshot_sha256[:16]}.json"
        try:
            write_verification_report(verification, verification_path)
        except Exception as error:
            derived_warning("verification_report", error)

        diff_path = None
        try:
            if snapshot_id is not None:
                diff_path = self._write_diff_artifact(snapshot_id, diff)
        except Exception as error:
            derived_warning("diff_report", error)

        diff_summary = self._diff_summary(diff, snapshot_id=snapshot_id)
        roster_summary: dict[str, int] = {}
        try:
            roster_summary = self._committed_roster_summary(career_id, branch_id)
        except Exception as error:
            derived_warning("roster_summary", error)
        diff_summary["roster_summary"] = roster_summary

        last = {
            "status": "SNAPSHOT_CREATED_WITH_WARNINGS" if warnings else "SNAPSHOT_CREATED",
            "structural": structural_payload,
            "verification": verification,
            "game_data": game_data_report,
            "history_db": str(history_path),
            "diff_summary": diff_summary,
            "diff_file": str(diff_path) if diff_path else None,
            "warnings": warnings,
        }
        try:
            _atomic_write_json(report_dir / "last-import.json", last)
        except Exception as error:
            derived_warning("last_import", error)

        try:
            self.workspace_registry.save_active_scope(career_id, branch_id)
        except Exception as error:
            derived_warning("settings", error)

        try:
            self._prepare_committed_bootstrap(snapshot_id, career_id, branch_id)
        except Exception as error:
            derived_warning("ui_bootstrap", error)

        self._refresh_backup_in_background()
        result_status = "SNAPSHOT_CREATED_WITH_WARNINGS" if warnings else "SNAPSHOT_CREATED"
        return {
            "status": result_status,
            "message": (
                "Snapshot saved; some extra reports could not be prepared."
                if result_status == "SNAPSHOT_CREATED_WITH_WARNINGS"
                else "Snapshot saved."
            ),
            "action": diff.get("status", "snapshot_created"),
            "warnings": warnings,
            "warning_artifacts": warning_artifacts,
            "summary": diff_summary,
            "diff_file": str(diff_path) if diff_path else None,
            "assignment": assignment,
        }

    def _discard_failed_copy(self, copied: Path, source: Path) -> None:
        """Do not keep the copy of a save that was not imported. The file the user picked is never touched."""
        try:
            if copied.resolve() == Path(source).expanduser().resolve():
                return
            with closing(self._readonly_history()) as connection:
                storage.discard_unreferenced_copy(connection, self.workspace, copied)
        except (OSError, sqlite3.Error):
            pass

    def _refresh_backup_in_background(self) -> None:
        def run() -> None:
            if self._backup_lock.acquire(blocking=False):
                try:
                    storage.refresh_rolling_backup(self.history_db, self.workspace)
                finally:
                    self._backup_lock.release()

        threading.Thread(target=run, name="scoutlas-backup", daemon=True).start()

    def storage_info(self) -> dict[str, Any]:
        """What Scoutlas keeps on this drive, and what the user may choose to clean."""
        if self._history_initialization_blocked or not self.history_db.is_file():
            return {"status": "empty", "free": storage.free_bytes(self.workspace), "folder": str(self.workspace)}
        with closing(self._readonly_history()) as connection:
            return {"status": "ready", **storage.usage(connection, self.workspace, self.history_db)}

    def storage_cleanup(self) -> dict[str, Any]:
        """Remove replaced save copies after storing what later screens read from them. EA's saves are never touched."""
        with self._import_jobs_lock:
            importing = any(job.get("status") in {"QUEUED", "RUNNING", "DB_COMMITTED"} for job in self._import_jobs.values())
        if importing or not self._history_writer.acquire(blocking=False):
            raise ContainerError("Wait for the current import to finish, then try again.")
        try:
            return self._storage_cleanup()
        finally:
            self._history_writer.release()

    def _storage_cleanup(self) -> dict[str, Any]:
        from .managed_club import preserve_facts

        with closing(self._readonly_history()) as connection:
            candidates = storage.cleanable_copies(connection, self.workspace)
        freed = removed = kept = 0
        for path, sha256 in candidates:
            if sha256 is not None and not preserve_facts(path, sha256):
                kept += 1
                continue
            try:
                size = path.stat().st_size
                path.unlink()
            except OSError:
                kept += 1
                continue
            freed += size
            removed += 1
        try:
            freed += storage.compact_database(self.history_db)
        except (sqlite3.Error, OSError, ContainerError) as error:
            _api_log.warning("Database was not compacted: %s", type(error).__name__)
        return {"status": "cleaned", "removed_files": removed, "kept_files": kept, "freed_bytes": freed,
                "storage": self.storage_info()}

    def _iter_diff_events(
        self,
        diff: Mapping[str, Any],
        baseline_snapshot_id: int | None = None,
        target_snapshot_id: int | None = None,
        *,
        catalog_by_id: Mapping[int, Mapping[str, Any]] | None = None,
    ):
        catalog_by_id = catalog_by_id or {}

        def resolved_name(row: Mapping[str, Any]) -> str:
            catalog_player = catalog_by_id.get(row.get("player_id")) or {}
            return catalog_player.get("display_name") or row.get("name") or "UNKNOWN"

        def team_label(links: Any, only_ids: frozenset | None = None) -> str:
            """Name the club side of a change: only the teams that differ."""

            if not isinstance(links, list) or not links:
                return "None" if only_ids is not None else "UNKNOWN"
            mappings = [link for link in links if isinstance(link, Mapping)]
            club_links = [link for link in mappings if not is_international_link(link)]
            pool = club_links or mappings
            if only_ids is not None:
                pool = [link for link in pool if link.get("team_id") in only_ids]
                if not pool:
                    return "None"
            names: list[str] = []
            for link in pool:
                label = link.get("team_name") or (
                    f"Team {link['team_id']}" if link.get("team_id") is not None else "UNKNOWN"
                )
                if label not in names:
                    names.append(label)
            return ", ".join(names) if names else "UNKNOWN"

        def playstyle_labels(values: Any) -> list[str]:
            if not isinstance(values, list):
                return []
            labels: list[str] = []
            for value in values:
                if isinstance(value, Mapping):
                    label = value.get("name") or value.get("label_tr")
                    if not label and value.get("slot") is not None:
                        label = f"Slot {value['slot']}"
                    labels.append(str(label or "UNKNOWN"))
                else:
                    labels.append(str(value))
            return labels

        for row in diff.get("changed_players", []):
            for field, change in row.get("field_changes", {}).items():
                if field not in {"overall_rating", "potential"}:
                    continue
                yield {
                    "event_id": f"{row['occurrence_key']}:{field}",
                    "player_id": row.get("player_id"),
                    "occurrence_key": row["occurrence_key"],
                    "name": resolved_name(row),
                    "kind": "FIELD_CHANGE",
                    "field": "OVR" if field == "overall_rating" else "POT",
                    "before": change["before"],
                    "after": change["after"],
                    "delta": change["after"] - change["before"],
                    "status": "VERIFIED",
                    "reason": "Both values are decoded from immutable snapshots.",
                }
            before_ids = team_membership(row.get("links_before"))
            after_ids = team_membership(row.get("links_after"))
            if before_ids != after_ids:
                yield {
                    "event_id": f"{row['occurrence_key']}:team",
                    "player_id": row.get("player_id"),
                    "occurrence_key": row["occurrence_key"],
                    "name": resolved_name(row),
                    "kind": "TEAM_CHANGE",
                    "field": "Team",
                    "before": team_label(row.get("links_before"), before_ids - after_ids),
                    "after": team_label(row.get("links_after"), after_ids - before_ids),
                    "delta": None,
                    "status": "VERIFIED",
                    "reason": "Verified player-team link changed.",
                }
            fields_before = row.get("fields_before", {})
            fields_after = row.get("fields_after", {})
            previous_playstyles_plus = fields_before.get("playstyles_plus") or []
            current_playstyles_plus = fields_after.get("playstyles_plus") or []
            had_plus = bool(fields_before.get("has_playstyle_plus") is True or previous_playstyles_plus)
            has_plus = bool(fields_after.get("has_playstyle_plus") is True or current_playstyles_plus)
            if not had_plus and has_plus:
                previous_labels = playstyle_labels(previous_playstyles_plus)
                current_labels = playstyle_labels(current_playstyles_plus)
                yield {
                    "event_id": f"{row['occurrence_key']}:playstyle_plus_gained",
                    "player_id": row.get("player_id"),
                    "occurrence_key": row["occurrence_key"],
                    "name": resolved_name(row),
                    "player_name": resolved_name(row),
                    "kind": "PLAYSTYLE_PLUS_GAINED",
                    "field": "PlayStyle+",
                    "baseline_snapshot_id": baseline_snapshot_id,
                    "target_snapshot_id": target_snapshot_id,
                    "previous_playstyles_plus": previous_playstyles_plus,
                    "current_playstyles_plus": current_playstyles_plus,
                    "before": ", ".join(previous_labels) if previous_labels else "None",
                    "after": ", ".join(current_labels) if current_labels else "Present",
                    "delta": None,
                    "status": "COMPUTED",
                    "provenance": "SAVE_DERIVED",
                    "source": "CZUM.OjQY mask != 0 / bit slots",
                    "reason": "PlayStyle+ is absent in the baseline fields and present in the target fields.",
                }
        for row in diff.get("new_players", []):
            yield {
                "event_id": f"{row['occurrence_key']}:new",
                "player_id": row.get("player_id"),
                "occurrence_key": row["occurrence_key"],
                "name": resolved_name(row),
                "kind": "NEW", "field": None, "before": None,
                "after": "Visible in target snapshot", "delta": None,
                "status": "VERIFIED", "reason": "Occurrence exists in target but not baseline.",
            }
        for row in diff.get("disappeared_players", []):
            catalog_player = catalog_by_id.get(row.get("player_id")) or {}
            fields = row.get("fields") or {}
            positions = [fields.get(f"preferred_position_{index}_label") for index in range(1, 5)]
            positions = [value for value in positions if value not in (None, "", "UNKNOWN")]
            if not positions and catalog_player.get("positions"):
                positions = list(catalog_player["positions"])
            links = row.get("links") or []
            primary_team = links[0] if isinstance(links, list) and links and isinstance(links[0], Mapping) else {}
            nat_id = fields.get("nationality_id") or catalog_player.get("nationality_id")
            birthdate = fields.get("birthdate") or catalog_player.get("birthdate")
            overall = fields.get("overall_rating") if fields.get("overall_rating") is not None else catalog_player.get("overall")
            potential = fields.get("potential") if fields.get("potential") is not None else catalog_player.get("potential")
            yield {
                "event_id": f"{row['occurrence_key']}:disappeared",
                "player_id": row.get("player_id"),
                "occurrence_key": row["occurrence_key"],
                "name": resolved_name(row),
                "display_name": resolved_name(row),
                "kind": "DISAPPEARED",
                "field": None,
                "before": "Visible in baseline snapshot",
                "after": None,
                "delta": None,
                "status": "UNKNOWN",
                "reason": "No longer visible; absence does not prove retirement.",
                "nationality_id": nat_id,
                "nationality_name": catalog_player.get("nationality_name") or catalog_player.get("nationality") or "Unknown",
                "birthdate": birthdate,
                "preferred_positions": positions,
                "positions": positions,
                "overall": overall,
                "potential": potential,
                "team": primary_team.get("team_name"),
                "current_team": primary_team.get("team_name"),
                "team_id": primary_team.get("team_id"),
                "player_id_category": "GENERATED" if isinstance(row.get("player_id"), int) and row.get("player_id") > 280000 else "BASE",
            }

    def _diff_events(
        self,
        diff: Mapping[str, Any],
        baseline_snapshot_id: int | None = None,
        target_snapshot_id: int | None = None,
    ) -> list[dict[str, Any]]:
        return list(self._iter_diff_events(diff, baseline_snapshot_id, target_snapshot_id))

    def diff_snapshots(self, baseline_id: int, target_id: int) -> dict[str, Any]:
        """Return a compact, verified, forward-only diff summary."""
        if baseline_id == target_id:
            raise ContainerError("Baseline and target snapshots must be different.")
        with closing(self.connect()) as connection:
            rows = connection.execute("SELECT * FROM snapshots WHERE snapshot_id IN (?, ?)", (baseline_id, target_id)).fetchall()
            by_id = {int(row["snapshot_id"]): row for row in rows}
            baseline = by_id.get(baseline_id)
            target = by_id.get(target_id)
            if baseline is None or target is None:
                raise ContainerError("The requested baseline or target snapshot does not exist.")
            baseline_scope = (baseline["career_id"], baseline["branch_id"])
            target_scope = (target["career_id"], target["branch_id"])
            if None in baseline_scope or None in target_scope:
                raise ContainerError("Snapshots must be assigned to a verified career and branch before comparison.")
            if baseline_scope != target_scope:
                raise ContainerError("Snapshots from different careers or branches cannot be compared.")
            if target_id <= baseline_id:
                raise ContainerError("Target snapshot must be newer than the baseline within the same branch.")
            if baseline["career_date"] and target["career_date"]:
                try:
                    target_date = date.fromisoformat(target["career_date"])
                    baseline_date = date.fromisoformat(baseline["career_date"])
                except ValueError as error:
                    raise ContainerError("Snapshot career dates are invalid; comparison was stopped safely.") from error
                if target_date < baseline_date:
                    raise ContainerError("Target career date is earlier than the baseline; comparison was stopped safely.")
            previous = connection.execute(
                "SELECT snapshot_id FROM snapshots "
                "WHERE career_id = ? AND branch_id = ? AND snapshot_id < ? "
                "ORDER BY snapshot_id DESC LIMIT 1",
                (target_scope[0], target_scope[1], target_id),
            ).fetchone()
            adjacent_pair = previous is not None and int(previous["snapshot_id"]) == baseline_id
            cached_payload = self._cached_bootstrap_diff(baseline_id, target_id) if adjacent_pair else None
            if cached_payload is not None and (cached_payload.get("meta") or {}).get("preparation_status") != "READY":
                cached_payload = None       # the quick first payload has a summary but no events yet
            diff_source = "computed_read_only"
            if cached_payload is not None:
                diff_source = "bootstrap_cache"
            else:
                baseline_rows = _snapshot_rows(connection, baseline_id)
                target_rows = _snapshot_rows(connection, target_id)
                self._resolve_snapshot_identities(connection, baseline_id, baseline_rows)
                self._resolve_snapshot_identities(connection, target_id, target_rows)
                diff = _diff(baseline_rows, target_rows)

            # Only the players of the career's own scope count, as on Overview and in the player list.
            gender_scope = self._scope_context(connection, *target_scope)["gender_scope"]
            catalog_by_id = ratings = self._diff_catalog_by_id(target_id)
            if cached_payload is not None and not catalog_by_id:
                self.player_catalog()       # the saved payload was read before the player list
                catalog_by_id = ratings = self._diff_catalog_by_id(target_id)
            if cached_payload is not None:
                new_players = [
                    player for player in self._compact_delta_records(connection, target_id, baseline_id, catalog_by_id)
                    if player["player_id"] in catalog_by_id
                ]
                disappeared_players = [
                    player for player in self._compact_delta_records(connection, baseline_id, target_id, None, gender_scope)
                    if _scope_matches(player, gender_scope)
                ]
                events = [
                    event for event in cached_payload.get("diff_events") or []
                    if event.get("player_id") in catalog_by_id
                ]
            else:
                if not catalog_by_id:       # an older save than the active one: rank its lists by its own ratings
                    ratings = {row.get("player_id"): {"overall": row["fields"].get("overall_rating")} for row in target_rows.values()}
                scopes = {**self._row_scopes(baseline_rows), **self._row_scopes(target_rows)}
                for group in ("new_players", "disappeared_players", "changed_players"):
                    diff[group] = [
                        row for row in diff.get(group, [])
                        if _scope_matches({"gender_scope": scopes.get(row["occurrence_key"])}, gender_scope)
                    ]
                new_players = [
                    self._compact_diff_record(row, target_id, catalog_by_id.get(row.get("player_id")))
                    for row in diff["new_players"]
                ]
                disappeared_players = [
                    self._compact_diff_record(row, baseline_id)
                    for row in diff["disappeared_players"]
                ]
                events = list(self._iter_diff_events(
                    diff,
                    baseline_id,
                    target_id,
                    catalog_by_id=catalog_by_id,
                ))
            summary = self._diff_event_summary(events, len(new_players), len(disappeared_players))
            return {
                "status": "diff_supported",
                "baseline": {"snapshot_id": baseline_id, "label": f"Snapshot {baseline_id:02d}", "career_date": baseline["career_date"]},
                "target": {"snapshot_id": target_id, "label": f"Snapshot {target_id:02d}", "career_date": target["career_date"]},
                "scope": {"career_id": baseline_scope[0], "branch_id": baseline_scope[1]},
                "summary": summary,
                "diff_events": [],
                "leading_events": self._leading_events(events, ratings),
                "event_total": len(events),
                "events_endpoint": f"/api/snapshot/{target_id}/diff?baseline={baseline_id}&offset=0&limit=200",
                "new_players": new_players,
                "disappeared_players": disappeared_players,
                "changed_players": [],
                "changed_players_count": summary["changed_players"],
                "full_diff_available": True,
                "diff_source": diff_source,
                "retirement_status": "UNKNOWN: disappearance is not independently verified as retirement",
            }

    @staticmethod
    def _field_coverage(rows: dict[str, dict[str, Any]]) -> tuple[dict[str, int], dict[str, int]]:
        counts = {"VERIFIED": 0, "COMPUTED": 0, "HEURISTIC": 0, "UNKNOWN": 0}
        for row in rows.values():
            fields = row.get("fields", {})
            statuses = row.get("field_status", {})
            for field_name in fields:
                status = statuses.get(field_name, "UNKNOWN")
                counts[status if status in counts else "UNKNOWN"] += 1
        total = max(sum(counts.values()), 1)
        percentages = {status: round(value * 100 / total) for status, value in counts.items()}
        return counts, percentages

    def _resolve_snapshot_identities(
        self,
        connection: sqlite3.Connection,
        snapshot_id: int,
        rows: dict[str, dict[str, Any]],
    ) -> None:
        """Read-through enrichment for legacy rows without mutating history."""

        source = connection.execute(
            "SELECT schema_version, game_data_sha256 FROM snapshots WHERE snapshot_id = ?", (snapshot_id,)).fetchone()
        if source is not None and "fc27" in str(source[0] or "").lower():
            # The save itself carries teams and leagues; only a save imported without the game lacks names.
            if not source[1]:
                from . import game_names
                from .fc27_save import _squads_dc_names

                def sample() -> list[dict[str, Any]]:
                    return [{"player_id": row[0], "fields": json.loads(row[1])} for row in connection.execute(
                        "SELECT source.player_id, version.fields_json FROM snapshot_players AS source "
                        "JOIN player_versions AS version ON version.player_id = source.player_id "
                        "AND version.content_hash = source.content_hash WHERE source.snapshot_id = ? LIMIT 2000", (snapshot_id,))]

                game_names.fill_rows(rows.values(), _squads_dc_names()[0], sample)
            return

        needs_name_resolution = any(
            row.get("name_resolution_status") != "VERIFIED"
            or row.get("name_resolution_kind") in (None, "", "UNRESOLVED")
            for row in rows.values()
        )
        needs_team_resolution = any(
            link.get("team_name_status") != "VERIFIED" or link.get("league_status") != "VERIFIED"
            for row in rows.values()
            for link in row.get("links", [])
        )
        needs_nationality_resolution = any(
            (
                row.get("field_status", {}).get("nationality")
                or row.get("field_evidence", {}).get("nationality", {}).get("status")
            ) != "VERIFIED"
            for row in rows.values()
        )
        needs_scope_resolution = any(
            link.get("roster_type") is None or (link.get("team_id") in VERIFIED_TEAM_OVERRIDES and link.get("gender_status") != "COMPUTED")
            for row in rows.values()
            for link in row.get("links", [])
        )
        if not needs_name_resolution and not needs_team_resolution and not needs_nationality_resolution and not needs_scope_resolution:
            return
        snapshot = connection.execute(
            "SELECT game_data_sha256 FROM snapshots WHERE snapshot_id = ?", (snapshot_id,)
        ).fetchone()
        expected_hash = snapshot[0] if snapshot else None
        try:
            if self._cached_game_data is None:
                self._cached_game_data = load_game_data(None, self.workspace)
            game_data = self._cached_game_data
        except (ContainerError, OSError):
            return
        if expected_hash and expected_hash != game_data.source.db_sha256:
            return
        for row in rows.values():
            if row.get("name_resolution_status") != "VERIFIED" or row.get("name_resolution_kind") in (None, "", "UNRESOLVED"):
                fields = row.get("fields", {})
                identity = resolve_player_identity(
                    {
                        "first_name_id": fields.get("first_name_id"),
                        "last_name_id": fields.get("last_name_id"),
                        "common_name_id": fields.get("common_name_id"),
                    },
                    game_data.names,
                    game_data_sha256=game_data.source.db_sha256,
                )
                apply_identity(row, identity)
            for link in row.get("links", []):
                team_id = link.get("team_id")
                if team_id is not None:
                    if link.get("team_name_status") != "VERIFIED" and team_id in game_data.teams:
                        link["team_name"] = game_data.teams[team_id]
                        link["team_name_status"] = "VERIFIED"
                    if team_id in game_data.leagues:
                        league_info = game_data.leagues[team_id]
                        link["league_id"] = league_info["league_id"]
                        link["league_key"] = league_info["league_key"]
                        link["competition_key"] = league_info["league_key"]
                        link["league_name"] = league_info["league_name"]
                        link["league_status"] = "VERIFIED"
                        link["league_source"] = "RrqT.mCXg -> qdZF.aQrQ -> onMQ.aQrQ -> onMQ.HEQX"
                        link["league_provenance"] = "GAME_REFERENCE"
                    else:
                        link["league_id"] = None
                        link["league_key"] = None
                        link["competition_key"] = None
                        link["league_name"] = None
                        link["league_status"] = "UNKNOWN"
                        link["league_source"] = "qdZF bridge unmapped or missing team link"
                        link["league_provenance"] = "GAME_REFERENCE"
                    scope_res = _scope_keeping_youth_gender(team_id, game_data.leagues.get(team_id), link)
                    link.update(scope_res)
                else:
                    link["league_id"] = None
                    link["league_key"] = None
                    link["competition_key"] = None
                    link["league_name"] = None
                    link["league_status"] = "UNKNOWN"
                    link["league_source"] = "qdZF bridge unmapped or missing team link"
                    link["league_provenance"] = "GAME_REFERENCE"
                    scope_res = resolve_team_scope(None, None)
                    link.update(scope_res)

            primary_link = row.get("links", [])[0] if row.get("links") else None
            field_evidence = row.setdefault("field_evidence", {})
            if primary_link and primary_link.get("league_status") == "VERIFIED":
                field_evidence["league"] = {
                    "value": primary_link["league_name"],
                    "status": "VERIFIED",
                    "league_id": primary_link.get("league_id"),
                    "league_key": primary_link.get("league_key"),
                    "competition_key": primary_link.get("competition_key"),
                    "source": "RrqT.mCXg -> qdZF.aQrQ -> onMQ.aQrQ -> onMQ.HEQX",
                    "provenance": "GAME_REFERENCE",
                }
            else:
                field_evidence["league"] = {
                    "value": None,
                    "status": "UNKNOWN",
                    "league_id": None,
                    "league_key": None,
                    "competition_key": None,
                    "source": "qdZF bridge unmapped or missing team link",
                    "provenance": "GAME_REFERENCE",
                }
            if primary_link and primary_link.get("gender_status") == "COMPUTED":
                field_evidence["gender"] = {
                    "value": primary_link["gender"],
                    "status": "COMPUTED",
                    "league_key": primary_link.get("league_key"),
                    "competition_key": primary_link.get("competition_key"),
                    "source": primary_link["gender_source"],
                    "provenance": primary_link.get("gender_provenance", "GAME_REFERENCE_DERIVED"),
                }
                row["gender_scope"] = primary_link["gender"]
            else:
                field_evidence["gender"] = {
                    "value": None,
                    "status": "UNKNOWN",
                    "league_key": primary_link.get("league_key") if primary_link else None,
                    "competition_key": primary_link.get("competition_key") if primary_link else None,
                    "source": primary_link.get("gender_source", "No verified gender field in save; league is generic/unmapped") if primary_link else "No verified gender field in save; unmapped team link",
                    "provenance": primary_link.get("gender_provenance", "SAVE") if primary_link else "SAVE",
                }
                row["gender_scope"] = "UNKNOWN"

            if primary_link and "roster_type" in primary_link:
                row["roster_type"] = primary_link["roster_type"]
                row["roster_status"] = primary_link.get("roster_status", "UNKNOWN")

            fields = row.setdefault("fields", {})
            nat_id = fields.get("nationality_id")
            field_status = row.setdefault("field_status", {})
            if nat_id is not None and hasattr(game_data, "nations") and nat_id in game_data.nations:
                nat_info = game_data.nations[nat_id]
                fields["nationality"] = nat_info["nationality_name"]
                fields["nationality_name"] = nat_info["nationality_name"]
                fields["nationality_iso"] = nat_info["nationality_iso"]
                field_status["nationality"] = "VERIFIED"
                field_status["nationality_name"] = "VERIFIED"
                field_status["nationality_iso"] = "VERIFIED"
                field_evidence["nationality"] = {
                    "value": nat_info["nationality_name"],
                    "status": "VERIFIED",
                    "nationality_id": nat_id,
                    "nationality_iso": nat_info["nationality_iso"],
                    "source": "CZUM.enmm -> Crbb.LEtt -> Crbb.zMVU",
                    "provenance": "GAME_REFERENCE",
                }
                field_evidence["nationality_name"] = {
                    "value": nat_info["nationality_name"],
                    "status": "VERIFIED",
                    "nationality_id": nat_id,
                    "source": "CZUM.enmm -> Crbb.LEtt -> Crbb.zMVU",
                    "provenance": "GAME_REFERENCE",
                }
                field_evidence["nationality_iso"] = {
                    "value": nat_info["nationality_iso"],
                    "status": "VERIFIED",
                    "nationality_id": nat_id,
                    "source": "CZUM.enmm -> Crbb.LEtt -> Crbb.UItq",
                    "provenance": "GAME_REFERENCE",
                }
            else:
                fields["nationality"] = None
                fields["nationality_name"] = None
                fields["nationality_iso"] = None
                field_status["nationality"] = "UNKNOWN"
                field_status["nationality_name"] = "UNKNOWN"
                field_status["nationality_iso"] = "UNKNOWN"
                field_evidence["nationality"] = {
                    "value": None,
                    "status": "UNKNOWN",
                    "nationality_id": nat_id,
                    "source": f"CZUM.enmm ID {nat_id} not found in Crbb game data" if nat_id is not None else "CZUM.enmm is missing",
                    "provenance": "GAME_REFERENCE",
                }
                field_evidence["nationality_name"] = {
                    "value": None,
                    "status": "UNKNOWN",
                    "nationality_id": nat_id,
                    "source": f"CZUM.enmm ID {nat_id} not found in Crbb game data" if nat_id is not None else "CZUM.enmm is missing",
                    "provenance": "GAME_REFERENCE",
                }
                field_evidence["nationality_iso"] = {
                    "value": None,
                    "status": "UNKNOWN",
                    "nationality_id": nat_id,
                    "source": f"CZUM.enmm ID {nat_id} not found in Crbb game data" if nat_id is not None else "CZUM.enmm is missing",
                    "provenance": "GAME_REFERENCE",
                }

    @staticmethod
    def _identity_health(rows: dict[str, dict[str, Any]]) -> dict[str, int]:
        names = {
            "full_name_resolved": 0,
            "common_name_only": 0,
            "first_name_only": 0,
            "last_name_only": 0,
            "unresolved_names": 0,
        }
        kind_to_counter = {
            "FULL_NAME": "full_name_resolved",
            "COMMON_NAME_ONLY": "common_name_only",
            "FIRST_NAME_ONLY": "first_name_only",
            "LAST_NAME_ONLY": "last_name_only",
            "UNRESOLVED": "unresolved_names",
        }
        resolved_teams = 0
        resolved_nationalities = 0
        for row in rows.values():
            counter = kind_to_counter.get(row.get("name_resolution_kind"), "unresolved_names")
            names[counter] += 1
            links = row.get("links", [])
            if links and all(link.get("team_name_status") == "VERIFIED" for link in links):
                resolved_teams += 1
            if (
                row.get("field_status", {}).get("nationality")
                or row.get("field_evidence", {}).get("nationality", {}).get("status")
            ) == "VERIFIED":
                resolved_nationalities += 1
        return {
            **names,
            "resolved_teams": resolved_teams,
            "unresolved_teams": len(rows) - resolved_teams,
            "resolved_nationalities": resolved_nationalities,
            "unresolved_nationalities": len(rows) - resolved_nationalities,
        }

    def _metadata_bootstrap(
        self,
        connection: sqlite3.Connection,
        snapshots: list[dict[str, Any]],
        snapshot_row: sqlite3.Row,
        previous: Mapping[str, Any] | None,
        scope_context: Mapping[str, Any],
        cache_key: tuple[Any, ...],
        started_at: float,
    ) -> dict[str, Any]:
        """Build the cold-start contract without decoding player JSON rows."""

        current_id = int(snapshot_row["snapshot_id"])
        filterable, unique_ids = connection.execute(
            "SELECT COUNT(player_id), COUNT(DISTINCT player_id) FROM snapshot_players "
            "WHERE snapshot_id = ? AND player_id IS NOT NULL",
            (current_id,),
        ).fetchone()
        tenure_row = connection.execute(
            "SELECT tenure_id, club_id, club_name, start_career_date FROM career_club_tenures "
            "WHERE career_id = ? AND (branch_id = ? OR (branch_id IS NULL AND ? IS NULL)) AND is_active = 1",
            (scope_context.get("career_id"), scope_context.get("branch_id"), scope_context.get("branch_id")),
        ).fetchone()
        club_tenure = self._snapshot_club_tenure(connection, scope_context.get("career_id"),
                                                       scope_context.get("branch_id"), current_id)
        roster_history = [dict(row) for row in connection.execute(
            "SELECT * FROM career_roster_history WHERE career_id = ? "
            "AND (branch_id = ? OR (branch_id IS NULL AND ? IS NULL))",
            (scope_context.get("career_id"), scope_context.get("branch_id"), scope_context.get("branch_id")),
        ).fetchall()]
        transfer_history = [dict(row) for row in connection.execute(
            "SELECT * FROM transfer_events WHERE career_id = ? "
            "AND (branch_id = ? OR (branch_id IS NULL AND ? IS NULL)) ORDER BY event_id DESC",
            (scope_context.get("career_id"), scope_context.get("branch_id"), scope_context.get("branch_id")),
        ).fetchall()]
        roster_history, transfer_history, tenure_snapshot_ids = self._scope_history_for_ui(
            connection, scope_context.get("career_id"), scope_context.get("branch_id"), club_tenure,
            roster_history, transfer_history)
        snapshot_columns = set(snapshot_row.keys())
        game_names = int(snapshot_row["game_data_name_count"] or 0) if "game_data_name_count" in snapshot_columns else 0
        game_teams = int(snapshot_row["game_data_team_count"] or 0) if "game_data_team_count" in snapshot_columns else 0
        pending_summary = {
            "preparation_status": "PREPARING",
            "new_players": None,
            "disappeared_players": None,
            "changed_players": None,
            "overall_rating_changes": None,
            "overall_rating_up": None,
            "overall_rating_down": None,
            "potential_changes": None,
            "team_link_changes": None,
            "playstyle_plus_gained": None,
            "previous_label": previous.get("label") if previous else None,
            "confidence": None,
            "name_identity_confidence": None,
            "confidence_counts": None,
            "field_coverage": None,
            "field_coverage_counts": None,
        }
        empty_counts = {"ACTIVE": 0, "LOANED_IN": 0, "LOANED_OUT": 0, "RETURNED_TO_PARENT": 0, "YOUTH_SQUAD": 0, "SCOUTED": 0, "TRANSFERRED": 0, "NOT_VISIBLE": 0, "UNKNOWN": 0, "CONFLICTING_EVIDENCE": 0}
        payload = {
            "status": "ready",
            "meta": {
                "prototype": False,
                "active_snapshot_id": current_id,
                "save_player_count": int(snapshot_row["player_count"] or 0),
                "filterable_player_count": int(filterable or 0),
                "scope_player_count": None,
                "unique_player_id_count": int(unique_ids or 0),
                "verified_player_count": None,
                "unknown_player_count": None,
                "verified_save_field_count": None,
                "save_field_count": None,
                "game_data_name_count": game_names,
                "game_data_team_count": game_teams,
                "total_installed_game_data_name_records": game_names,
                "parser_version": "0.1.0",
                "playstyle_contract_version": PLAYSTYLE_CONTRACT_VERSION,
                "bootstrap_contract_version": BOOTSTRAP_CONTRACT_VERSION,
                "player_catalog_version": PLAYER_CATALOG_VERSION,
                "player_catalog_fingerprint": PLAYER_CATALOG_FINGERPRINT,
                "schema_version": snapshot_row["schema_version"] if "schema_version" in snapshot_columns and snapshot_row["schema_version"] else "UNKNOWN",
                "save_hash": snapshot_row["source_sha256"],
                "game_data_hash": snapshot_row["game_data_sha256"] if "game_data_sha256" in snapshot_columns else None,
                "import_status": "READY",
                "preparation_status": "METADATA_READY",
                "read_only": True,
                "field_availability": {},
                "scope": dict(scope_context),
                "bootstrap_timings_ms": {
                    "metadata": round((perf_counter() - started_at) * 1000, 1),
                    "total": round((perf_counter() - started_at) * 1000, 1),
                    "cache": 0.0,
                },
            },
            "snapshots": snapshots,
            "summary": pending_summary,
            "diff_events": [],
            "new_player_ids": [],
            **dict(zip(
                ("season_new_player_ids", "season_label"),
                _season_new_player_ids(
                    connection,
                    int(snapshot_row["snapshot_id"]),
                    scope_context.get("branch_id"),
                    snapshot_row["career_date"],
                ),
            )),
            "catalog": {
                "status": "loading",
                "endpoint": "/api/player-catalog",
                "count": int(snapshot_row["player_count"] or 0) + _missing_managed_count(
                    connection, snapshot_row["snapshot_id"], scope_context.get("career_id"), scope_context.get("branch_id")),
                "scope_count": None,
                "schema": self._catalog_schema(),
                "highlights": [],
                "candidate_summary": {"status": "DEFERRED_TO_CATALOG", "count": None},
            },
            "field_availability": {},
            "scope": dict(scope_context),
            "club_tenure": club_tenure,
            "roster_history": roster_history,
            "transfer_history": transfer_history,
            "tenure_snapshot_ids": tenure_snapshot_ids,
            "my_team": {
                "status": "PREPARING",
                "managed_club_id": club_tenure.get("club_id") if club_tenure else None,
                "managed_club_name": club_tenure.get("club_name") if club_tenure else None,
                "snapshot_id": current_id,
                "career_date": snapshot_row["career_date"],
                "players": [],
                "counts": empty_counts,
                "provenance": "CAREER_CLUB_TENURE",
            },
            "data_health": {
                "preparation_status": "PREPARING",
                "save_player_count": int(snapshot_row["player_count"] or 0),
                "total_installed_game_data_name_records": game_names,
                "field_availability": {},
                "scope": dict(scope_context),
            },
            "workspace": self.workspace_info(),
        }
        self._bootstrap_cache = (cache_key, payload)
        return payload

    @_gc_paused
    def bootstrap(
        self,
        *,
        prepare: bool = False,
        career_id: int | None = None,
        branch_id: int | None = None,
    ) -> dict[str, Any]:
        preview = getattr(self, '_roster_preview', None)
        if preview:
            if ((career_id is not None and career_id != preview['career_id'])
                    or (branch_id is not None and branch_id != preview['branch_id'])):
                raise ContainerError('Preview is outside the requested career/branch.')
            if hashlib.sha256(storage.read_shared(preview['path'])).hexdigest() != preview['sha256']:
                raise ContainerError('Preview source changed; reopen the read-only preview.')
            return preview['payload']
        started_at = perf_counter()
        if self._history_initialization_blocked:
            return self.empty_bootstrap(
                status="workspace_restore_available",
                message="A previous Scoutlas database was found. Choose Restore or create a clean career; no empty database was created.",
            )
        if not self.history_db.is_file():
            return self.empty_bootstrap()
        with closing(self.connect()) as connection:
            all_snapshots = self.snapshot_list(connection)
            scope_ids = self._active_scope_ids(connection, career_id, branch_id)
            if scope_ids is None:
                if not all_snapshots:
                    return self.empty_bootstrap()
                return self.empty_bootstrap(
                    status="career_selection_required",
                    message="Choose a career workspace before loading player data.",
                )
            active_career, active_branch = scope_ids
            scope_context = self._scope_context(
                connection, active_career, active_branch
            )
            snapshots = self.snapshot_list(
                connection, career_id=active_career, branch_id=active_branch
            )
            if not snapshots:
                return self.empty_bootstrap(
                    scope=scope_context,
                    message="This career branch has no snapshots yet.",
                )
            active = snapshots[0]
            current_id = active["snapshot_id"]
            prev_row = connection.execute(
                "SELECT snapshot_id FROM snapshots "
                "WHERE career_id = ? AND branch_id = ? AND snapshot_id < ? "
                "ORDER BY snapshot_id DESC LIMIT 1",
                (active_career, active_branch, current_id),
            ).fetchone()
            previous = next(
                (s for s in snapshots if prev_row and s["snapshot_id"] == prev_row[0]),
                None,
            )
            snapshot_row = connection.execute(
                "SELECT * FROM snapshots WHERE snapshot_id = ? AND career_id = ? AND branch_id = ?",
                (current_id, active_career, active_branch),
            ).fetchone()
            if snapshot_row is None:
                raise FileNotFoundError(f"Snapshot {current_id} is missing from the active career branch")
            snapshot_columns = set(snapshot_row.keys())
            mini_signature = self._mini_update_signature(connection, current_id)
            last_mini_update = self._last_mini_update(connection, current_id)
            # Validate the effective source before ANY cached roster can return.
            club_tenure = self._snapshot_club_tenure(connection, active_career, active_branch, current_id)
            cache_key = (
                current_id, snapshot_row["source_sha256"],
                snapshot_row["game_data_sha256"] if "game_data_sha256" in snapshot_columns else None,
                scope_context.get("career_id"), scope_context.get("branch_id"),
                scope_context.get("gender_scope"), scope_context.get("scope_source"),
                PLAYSTYLE_CONTRACT_VERSION,
                BOOTSTRAP_CONTRACT_VERSION,
                PLAYER_CATALOG_FINGERPRINT,
                mini_signature,
                "canonical-roster-v14",
                (club_tenure or {}).get("source_sha256"),
                (club_tenure or {}).get("status"),
                (club_tenure or {}).get("reason"),
            )
            if self._bootstrap_cache and self._bootstrap_cache[0] == cache_key:
                memory_payload = self._bootstrap_cache[1]
                if not prepare or (memory_payload.get("meta") or {}).get("preparation_status") == "READY":
                    memory_payload["workspace"] = self.workspace_info()
                    return memory_payload
            persisted = self._read_bootstrap_cache(cache_key)
            if persisted is not None:
                persisted["workspace"] = self.workspace_info()
                persisted["scope"] = scope_context
                if persisted.get("meta"):
                    persisted["meta"]["scope"] = scope_context
                self._bootstrap_cache = (cache_key, persisted)
                self._remember_squad(persisted)
                return persisted
            if not prepare:
                return self._metadata_bootstrap(
                    connection,
                    snapshots,
                    snapshot_row,
                    previous,
                    scope_context,
                    cache_key,
                    started_at,
                )
            current_rows = take_snapshot_rows(connection, current_id)
            rows_loaded_at = perf_counter()
            previous_rows = take_snapshot_rows(connection, previous["snapshot_id"]) if previous else {}
            self._resolve_snapshot_identities(connection, current_id, current_rows)
            if previous:
                self._resolve_snapshot_identities(connection, previous["snapshot_id"], previous_rows)
            identities_resolved_at = perf_counter()
            from .mini_managed import merge_managed_rows
            merge_managed_rows(connection, current_id, active_career, active_branch, current_rows)
            diff = _diff(previous_rows, current_rows) if previous else {
                "summary": {"new_players": 0, "disappeared_players": 0,
                             "changed_players": 0, "overall_rating_changes": 0,
                             "potential_changes": 0, "team_link_changes": 0},
                "new_players": [], "disappeared_players": [], "changed_players": [],
            }

            # Own-club players newer than the full snapshot (scouted / new youth) appear after the diff, so the diff stays a snapshot-to-snapshot fact.
            from .mini_managed import add_missing_managed_rows
            add_missing_managed_rows(connection, current_id, active_career, active_branch, current_rows)

            filterable = connection.execute(
                "SELECT COUNT(*) FROM snapshot_players WHERE snapshot_id = ? AND player_id IS NOT NULL",
                (current_id,),
            ).fetchone()[0]
            unique_ids = connection.execute(
                "SELECT COUNT(DISTINCT player_id) FROM snapshot_players WHERE snapshot_id = ? AND player_id IS NOT NULL",
                (current_id,),
            ).fetchone()[0]
            verified = sum(
                row.get("name_resolution_status") == "VERIFIED"
                for row in current_rows.values()
            )
            game_names = int(snapshot_row["game_data_name_count"] or 0) if "game_data_name_count" in snapshot_columns else 0
            game_teams = int(snapshot_row["game_data_team_count"] or 0) if "game_data_team_count" in snapshot_columns else 0
            summary = dict(diff["summary"])
            events = self._diff_events(
                diff,
                previous["snapshot_id"] if previous else None,
                current_id,
            )
            summary["overall_rating_up"] = sum(1 for event in events if event.get("field") == "OVR" and (event.get("delta") or 0) > 0)
            summary["overall_rating_down"] = sum(1 for event in events if event.get("field") == "OVR" and (event.get("delta") or 0) < 0)
            summary["playstyle_plus_gained"] = sum(1 for event in events if event.get("kind") == "PLAYSTYLE_PLUS_GAINED")
            summary["previous_label"] = previous["label"] if previous else None
            confidence_total = max(filterable, 1)
            field_coverage_counts, field_coverage = self._field_coverage(current_rows)
            identity_health = self._identity_health(current_rows)
            field_availability = _field_availability(current_rows, snapshot_row["career_date"])
            name_identity_confidence = {
                "VERIFIED": round(verified * 100 / confidence_total),
                "COMPUTED": 0,
                "HEURISTIC": 0,
                "UNKNOWN": round((filterable - verified) * 100 / confidence_total),
            }
            all_players = self.players(connection, current_id, current_rows, previous_rows)
            mini_overlay, mini_applied, _ = self._mini_overlay(
                connection, current_id, active_career, active_branch)
            self._apply_mini_overlay(all_players, mini_overlay)
            self._apply_mini_ratings(all_players, mini_ratings.latest(
                connection, current_id, active_career, active_branch, allowed_ids=mini_applied))
            all_catalog_players = [self._compact_player(player) for player in all_players]
            players = [player for player in all_catalog_players if _scope_matches(player, scope_context["gender_scope"])]
            self._search_catalog = (current_id, players)
            # Query active club tenure and persistent roster history
            tenure_row = connection.execute(
                "SELECT tenure_id, club_id, club_name, start_career_date FROM career_club_tenures "
                "WHERE career_id = ? AND (branch_id = ? OR (branch_id IS NULL AND ? IS NULL)) AND is_active = 1",
                (scope_context.get("career_id"), scope_context.get("branch_id"), scope_context.get("branch_id")),
            ).fetchone()
            roster_rows = connection.execute(
                "SELECT * FROM career_roster_history "
                "WHERE career_id = ? AND (branch_id = ? OR (branch_id IS NULL AND ? IS NULL))",
                (scope_context.get("career_id"), scope_context.get("branch_id"), scope_context.get("branch_id")),
            ).fetchall()
            roster_history = [dict(r) for r in roster_rows]

            transfer_rows = connection.execute(
                "SELECT * FROM transfer_events "
                "WHERE career_id = ? AND (branch_id = ? OR (branch_id IS NULL AND ? IS NULL)) "
                "ORDER BY event_id DESC",
                (scope_context.get("career_id"), scope_context.get("branch_id"), scope_context.get("branch_id")),
            ).fetchall()
            transfer_history = [dict(r) for r in transfer_rows]
            roster_history, transfer_history, tenure_snapshot_ids = self._scope_history_for_ui(
                connection, scope_context.get("career_id"), scope_context.get("branch_id"), club_tenure,
                roster_history, transfer_history)
            my_team = self._managed_roster_payload(
                club_tenure,
                all_players,
                roster_history,
                current_id,
                (club_tenure or {}).get('source_date') or snapshot_row["career_date"],
                connection=connection,
                career_id=scope_context.get("career_id"),
                branch_id=scope_context.get("branch_id"),
            )

            season_new_player_ids, season_label = _season_new_player_ids(
                connection,
                current_id,
                scope_context.get("branch_id"),
                snapshot_row["career_date"],
            )
            payload = {
                "status": "ready",
                "meta": {
                    "prototype": False,
                    "active_snapshot_id": current_id,
                    "save_player_count": snapshot_row["player_count"],
                    "filterable_player_count": filterable,
                    "scope_player_count": len(players),
                    "unique_player_id_count": unique_ids,
                    "verified_player_count": verified,
                    "unknown_player_count": filterable - verified,
                    "verified_save_field_count": field_coverage_counts["VERIFIED"],
                    "save_field_count": sum(field_coverage_counts.values()),
                    "game_data_name_count": game_names,
                    "game_data_team_count": game_teams,
                    **identity_health,
                    "total_installed_game_data_name_records": game_names,
                    "parser_version": "0.1.0",
                    "playstyle_contract_version": PLAYSTYLE_CONTRACT_VERSION,
                    "bootstrap_contract_version": BOOTSTRAP_CONTRACT_VERSION,
                    "player_catalog_version": PLAYER_CATALOG_VERSION,
                    "player_catalog_fingerprint": PLAYER_CATALOG_FINGERPRINT,
                    "mini_update_signature": mini_signature,
                    "last_mini_update": last_mini_update,
                    "schema_version": snapshot_row["schema_version"] if "schema_version" in snapshot_columns and snapshot_row["schema_version"] else "UNKNOWN",
                    "save_hash": snapshot_row["source_sha256"],
                    "game_data_hash": snapshot_row["game_data_sha256"] if "game_data_sha256" in snapshot_columns else None,
                    "import_status": "READY",
                    "preparation_status": "READY",
                    "read_only": True,
                    "field_availability": field_availability,
                    "scope": scope_context,
                },
                "snapshots": snapshots,
                "summary": {
                    "preparation_status": "READY",
                    **summary,
                    "confidence": name_identity_confidence,
                    "name_identity_confidence": name_identity_confidence,
                    "confidence_counts": {"VERIFIED": verified, "UNKNOWN": filterable - verified},
                    "field_coverage": field_coverage,
                    "field_coverage_counts": field_coverage_counts,
                },
                "diff_events": events,
                "new_player_ids": sorted({
                    row.get("player_id") for row in diff.get("new_players", [])
                    if row.get("player_id") is not None
                }),
                "season_new_player_ids": season_new_player_ids,
                "season_label": season_label,
                "catalog": {
                    "status": "ready",
                    "endpoint": "/api/player-catalog",
                    "count": len(all_catalog_players),
                    "scope_count": len(players),
                    "schema": self._catalog_schema(),
                    "highlights": [
                        player for player in players
                        if isinstance(player.get("age"), int) and player["age"] <= 21
                        and isinstance(player.get("potential"), int) and player["potential"] >= 88
                    ][:7],
                    "candidate_summary": {
                        "status": "DEFERRED_TO_CATALOG",
                        "count": None,
                    },
                },
                "field_availability": field_availability,
                "scope": scope_context,
                "club_tenure": club_tenure,
                "roster_history": roster_history,
                "transfer_history": transfer_history,
                "tenure_snapshot_ids": tenure_snapshot_ids,
                "my_team": my_team,
                "data_health": {
                    "save_player_count": snapshot_row["player_count"],
                    **identity_health,
                    "total_installed_game_data_name_records": game_names,
                    "field_availability": field_availability,
                    "scope": scope_context,
                },
                "workspace": self.workspace_info(),
            }

            payload["meta"]["bootstrap_timings_ms"] = {
                "rows_load": round((rows_loaded_at - started_at) * 1000, 1),
                "identity_and_diff": round((identities_resolved_at - rows_loaded_at) * 1000, 1),
                "catalog_and_field_availability": round((perf_counter() - identities_resolved_at) * 1000, 1),
                "total": round((perf_counter() - started_at) * 1000, 1),
                "cache": 0.0,
            }
            # Bootstrap payloads are assembled read-only from immutable SQLite rows;
            # returning the cached object avoids a costly 20k-player deep copy.
            self._bootstrap_cache = (cache_key, payload)
            catalog_payload = self._make_catalog_payload(
                cache_key, current_id, scope_context, all_catalog_players, identities_resolved_at,
            )
            self._catalog_cache = (cache_key, catalog_payload)
            self._write_player_catalog_cache(cache_key, catalog_payload)
            self._write_bootstrap_cache(cache_key, payload)
            self._remember_squad(payload)
            return payload

    def search(self, query: str, limit: int) -> dict[str, Any]:
        """Search the active snapshot with one canonical deterministic scorer."""

        if self._history_initialization_blocked or not self.history_db.is_file():
            return search_players([], query, limit=limit)
        active = self.bootstrap()
        if active.get("status") != "ready":
            return search_players([], query, limit=limit)
        snapshot_id = int(active["meta"]["active_snapshot_id"])
        if self._search_catalog is None or self._search_catalog[0] != snapshot_id:
            catalog = self.player_catalog()
            if catalog.get("status") != "ready":
                return search_players([], query, limit=limit)
        assert self._search_catalog is not None
        return search_players(self._search_catalog[1], query, limit=limit)

    @_gc_paused
    def player_catalog(self) -> dict[str, Any]:
        """Return the full filterable catalog without verbose profile evidence."""

        started_at = perf_counter()
        bootstrap = self.bootstrap()
        if bootstrap.get("status") != "ready":
            return {
                "status": "no_snapshot",
                "snapshot_id": None,
                "scope": bootstrap.get("scope"),
                "schema": self._catalog_schema(),
                "count": 0,
                "rows": [],
            }
        cache_key = self._bootstrap_cache[0] if self._bootstrap_cache else None
        if cache_key is None:
            raise FileNotFoundError("Bootstrap context is unavailable")
        if self._catalog_cache and self._catalog_cache[0] == cache_key:
            return self._catalog_cache[1]
        cached = self._read_player_catalog_cache(cache_key)
        if cached is not None:
            if (bootstrap.get("meta") or {}).get("preparation_status") != "READY":
                self.bootstrap(prepare=True)
            fields = cached["schema"]["fields"]
            all_players = [dict(zip(fields, row)) for row in cached.get("rows", [])]
            players = [player for player in all_players if _scope_matches(player, str((cached.get("scope") or {}).get("gender_scope") or "UNKNOWN"))]
            self._search_catalog = (int(cached["snapshot_id"]), players)
            self._catalog_cache = (cache_key, cached)
            return cached

        prepared = self.bootstrap(prepare=True)
        if prepared.get("status") != "ready":
            raise FileNotFoundError("Prepared bootstrap context is unavailable")
        if self._catalog_cache and self._catalog_cache[0] == cache_key:
            return self._catalog_cache[1]
        raise FileNotFoundError("Player catalog preparation completed without a catalog payload")

    @staticmethod
    def _snapshot_player_rows(
        connection: sqlite3.Connection,
        snapshot_id: int,
        player_id: int,
        occurrence_key: str | None = None,
    ) -> dict[str, dict[str, Any]]:
        version_columns = {row[1] for row in connection.execute("PRAGMA table_info(player_versions)")}
        status_expression = "pv.field_status_json" if "field_status_json" in version_columns else "'{}'"
        identity_expression = "pv.identity_json" if "identity_json" in version_columns else "NULL"
        evidence_expression = "pv.field_evidence_json" if "field_evidence_json" in version_columns else "NULL"
        shared_texts.load(connection)
        occurrence_clause = " AND sp.occurrence_key = ?" if occurrence_key else ""
        parameters: tuple[Any, ...] = (snapshot_id, player_id, occurrence_key) if occurrence_key else (snapshot_id, player_id)
        rows = connection.execute(
            f"""
            SELECT sp.occurrence_key, sp.player_id, sp.content_hash,
                   pv.display_name, pv.name_status, pv.fields_json, pv.links_json,
                   {status_expression}, {identity_expression}, {evidence_expression}
            FROM snapshot_players AS sp
            JOIN player_versions AS pv
              ON pv.player_id IS sp.player_id AND pv.content_hash = sp.content_hash
            WHERE sp.snapshot_id = ? AND sp.player_id = ?{occurrence_clause}
            ORDER BY sp.occurrence_key
            """,
            parameters,
        ).fetchall()
        result: dict[str, dict[str, Any]] = {}
        for row in rows:
            identity = json.loads(row[8]) if row[8] else {}
            fields, field_status = json.loads(row[5]), shared_texts.read_status(row[7])
            item = {
                "occurrence_key": row[0], "player_id": row[1], "content_hash": row[2],
                "display_name": row[3], "name_status": row[4],
                "fields": fields, "links": json.loads(row[6]),
                "field_status": field_status,
                "field_evidence": _decode_field_evidence(row[9], fields, field_status),
            }
            item.update({key: identity.get(key) for key in IDENTITY_FIELDS})
            item["display_name"] = identity.get("display_name") or row[3]
            item["name_status"] = identity.get("name_resolution_status") or row[4]
            result[str(row[0])] = item
        return result

    def player_rating_history(self, player_ids: list[int], career_id: int, branch_id: int) -> dict[str, Any]:
        """Per-snapshot OVR/POT/age series for the given players (read-only, all snapshots of the branch).

        Full snapshots give one point each. Applied Mini Updates add points for the managed
        club's own players only. Values come from stored player_versions rows; nothing is computed
        beyond the age (birthdate + snapshot career date).
        """
        ids = sorted({int(p) for p in player_ids})[:120]
        if not ids:
            return {"status": "ready", "players": {}, "points": 0}
        series: dict[int, list[dict[str, Any]]] = {pid: [] for pid in ids}
        marks = ",".join("?" for _ in ids)
        with closing(self.connect()) as connection:
            rows = connection.execute(
                f"""
                SELECT s.snapshot_id, s.career_date, sp.player_id,
                       json_extract(pv.fields_json, '$.overall_rating'),
                       json_extract(pv.fields_json, '$.potential'),
                       json_extract(pv.fields_json, '$.birthdate')
                FROM snapshots AS s
                JOIN snapshot_players AS sp ON sp.snapshot_id = s.snapshot_id
                JOIN player_versions AS pv
                  ON pv.player_id IS sp.player_id AND pv.content_hash = sp.content_hash
                WHERE s.career_id = ? AND s.branch_id = ? AND sp.player_id IN ({marks})
                ORDER BY s.career_date, s.snapshot_id
                """,
                (career_id, branch_id, *ids),
            ).fetchall()
            seen: set[tuple[int, int]] = set()
            birth: dict[int, str] = {}
            for snapshot_id, career_date, pid, ovr, pot, birthdate in rows:
                if birthdate:
                    birth[pid] = birthdate
                if (pid, snapshot_id) in seen:
                    continue
                seen.add((pid, snapshot_id))
                if ovr is None and pot is None:
                    continue
                series[pid].append({
                    "snapshot_id": snapshot_id, "date": career_date, "ovr": ovr, "pot": pot,
                    "age": _age(birthdate, career_date), "source": "snapshot",
                })
            tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            rated_minis: set[int] = set()
            if "mini_updates" in tables and "mini_update_ratings" in tables:
                # Every applied Mini Update stores OVR/POT of all players: one point per update for each requested player.
                for mini_id, patch_date, blob in connection.execute(
                        "SELECT m.mini_update_id, m.patch_date, r.row_zlib FROM mini_updates m "
                        "JOIN mini_update_ratings r ON r.mini_update_id=m.mini_update_id "
                        "WHERE m.career_id=? AND m.branch_id=? AND m.status='APPLIED' AND m.projection_version IS NOT NULL "
                        "ORDER BY m.patch_date, m.mini_update_id", (career_id, branch_id)).fetchall():
                    try:
                        stored = mini_ratings.unpack(blob)
                    except Exception:
                        continue
                    rated_minis.add(mini_id)
                    for pid in ids:
                        pair = stored.get(pid)
                        if pair:
                            series[pid].append({
                                "snapshot_id": None, "date": patch_date, "ovr": pair[0], "pot": pair[1],
                                "age": _age(birth.get(pid), patch_date), "source": "mini", "mini_update_id": mini_id,
                            })
            if {"mini_updates", "mini_update_managed_players"} <= tables:
                from .mini_managed import _row_from_player
                import zlib
                updates = connection.execute(
                    "SELECT mini_update_id, patch_date FROM mini_updates WHERE career_id=? AND branch_id=? "
                    "AND status='APPLIED' AND projection_version IS NOT NULL ORDER BY patch_date, mini_update_id",
                    (career_id, branch_id)).fetchall()
                for mini_id, patch_date in updates:
                    if mini_id in rated_minis:
                        continue
                    for pid, blob in connection.execute(
                            f"SELECT player_id,row_zlib FROM mini_update_managed_players WHERE mini_update_id=? AND player_id IN ({marks})",
                            (mini_id, *ids)):
                        try:
                            raw = json.loads(zlib.decompress(blob).decode("utf-8"))
                            fields = _row_from_player(raw, compact=True)["fields"]
                        except Exception:
                            continue
                        if fields.get("overall_rating") is None and fields.get("potential") is None:
                            continue
                        series[pid].append({
                            "snapshot_id": None, "date": patch_date, "ovr": fields.get("overall_rating"),
                            "pot": fields.get("potential"), "age": _age(fields.get("birthdate"), patch_date),
                            "source": "mini",
                        })
        for pid in ids:
            series[pid].sort(key=lambda p: (p["date"] or "", 0 if p["source"] == "snapshot" else 1))
        return {"status": "ready", "career_id": career_id, "branch_id": branch_id,
                "players": {str(pid): pts for pid, pts in series.items() if pts},
                "points": sum(len(v) for v in series.values())}

    def my_team_match_usage(self, career_id: int | None = None, branch_id: int | None = None, snapshot_id: int | None = None) -> dict[str, Any]:
        """Read-only db0.TtHG match usage merged across all same-season saves & Mini Updates.

        EA caps db0.TtHG at 15 rolling rows per player in any single save file. Merging
        chronologically ordered verified snapshots + applied Mini Updates for the current
        season reconstructs the full verified match log without losing early-season games.
        """
        bootstrap = self.bootstrap(career_id=career_id, branch_id=branch_id)
        if bootstrap.get("status") != "ready":
            return {"status": "UNKNOWN", "match_count": 0, "players": {}, "message": "No active snapshot."}
        scope = bootstrap.get("scope") or {}
        cid = int(career_id if career_id is not None else scope.get("career_id"))
        bid = int(branch_id if branch_id is not None else scope.get("branch_id"))
        sid = int(snapshot_id if snapshot_id is not None else bootstrap["meta"]["active_snapshot_id"])

        def unknown(message: str) -> dict[str, Any]:
            return {"status": "UNKNOWN", "match_count": 0, "players": {}, "message": message}

        with closing(self.connect()) as connection:
            active_row = connection.execute(
                "SELECT snapshot_path, source_sha256, career_date FROM snapshots WHERE snapshot_id = ? AND career_id = ? AND branch_id = ?",
                (sid, cid, bid),
            ).fetchone()
            if not active_row:
                return unknown("Snapshot not found.")
            active_date = active_row[2]
            tenure = self._snapshot_club_tenure(connection, cid, bid, sid) or {}
            snapshots = connection.execute(
                "SELECT snapshot_path, source_sha256, career_date FROM snapshots "
                "WHERE career_id = ? AND branch_id = ? AND snapshot_id <= ? ORDER BY snapshot_id ASC",
                (cid, bid, sid),
            ).fetchall()
            # Mini Updates applied to the active snapshot, oldest first.
            minis: list[Any] = []
            if "projection_version" in {r[1] for r in connection.execute("PRAGMA table_info(mini_updates)")}:
                try:
                    _, applied_ids, _ = self._mini_overlay(connection, sid, cid, bid)
                except Exception:
                    return unknown("The Mini Updates of this snapshot could not be read.")
                if applied_ids:
                    minis = connection.execute(
                        "SELECT source_path, source_sha256, patch_date FROM mini_updates "
                        f"WHERE mini_update_id IN ({','.join('?' for _ in applied_ids)}) "
                        "AND previous_snapshot_id = ? AND career_id = ? AND branch_id = ? ORDER BY mini_update_id ASC",
                        (*applied_ids, sid, cid, bid),
                    ).fetchall()
        for _, _, day in minis:
            if day and (not active_date or day > active_date):
                active_date = day

        # The season starts on 1 July of the in-game year.
        season_start: str | None = None
        if active_date and len(active_date) >= 7:
            try:
                year, month = int(active_date[:4]), int(active_date[5:7])
                season_start = f"{year if month >= 7 else year - 1}-07-01"
            except ValueError:
                season_start = None

        from .managed_club import match_usage_rows, resolve_managed_club_source
        club_id = tenure.get("club_id") if tenure.get("status") == "VERIFIED_CANDIDATE" else None
        newest_sha = (minis[-1] if minis else active_row)[1]
        sources: list[tuple[str, str]] = []  # (sha256, file_path) in chronological order
        for path, sha, day in [*snapshots, *minis]:
            if not path or not sha or any(sha == known for known, _ in sources):
                continue
            if season_start and day and day < season_start:
                continue
            # Matches played for a previous club in the same season are not this squad's matches.
            if sha != newest_sha:
                proof = resolve_managed_club_source(path, sha)
                if club_id is None or proof.get("club_id") != club_id:
                    continue
            sources.append((sha, path))
        if not sources:
            return unknown("Verified snapshot file is not available on disk.")

        cache_key = (tuple(sha for sha, _ in sources), season_start)
        cache = getattr(self, "_match_usage_cache", None)
        if cache is None:
            cache = {}
            self._match_usage_cache = cache
        if cache_key in cache:
            return cache[cache_key]

        try:
            from .fc27_save import aggregate_match_usage
            all_rows: list[tuple[int, str | None, int, int, int]] = []
            valid_sources = 0
            for sha, path in sources:
                rows = match_usage_rows(path, sha)
                if rows is None:
                    continue
                valid_sources += 1
                all_rows.extend(rows)
            if valid_sources == 0:
                return unknown("TtHG match history table unavailable.")
            usage = aggregate_match_usage(all_rows, season_start=season_start, source_count=valid_sources)
            result = {
                "status": usage.get("status", "UNKNOWN"),
                "source": usage.get("source"),
                "match_count": int(usage.get("match_count") or 0),
                "source_count": int(usage.get("source_count") or valid_sources),
                # An unreadable save leaves a gap, so the totals are not presented as the whole season.
                "capped_window": bool(usage.get("capped_window")) or valid_sources < len(sources),
                "season_start": usage.get("season_start"),
                "date_from": usage.get("date_from"),
                "date_to": usage.get("date_to"),
                "players": {str(pid): rec for pid, rec in (usage.get("players") or {}).items()},
            }
            cache[cache_key] = result
            return result
        except Exception as exc:
            return unknown(f"Match usage unavailable: {exc}")

    def player_profile(
        self, player_id: int, occurrence_key: str | None = None, *,
        career_id: int | None = None, branch_id: int | None = None,
        snapshot_id: int | None = None,
    ) -> dict[str, Any]:
        """Load verbose evidence for exactly one unambiguous player occurrence."""

        bootstrap = self.bootstrap()
        if bootstrap.get("status") != "ready":
            raise FileNotFoundError("History database contains no snapshots")
        scope = bootstrap.get("scope") or {}
        active_context = (
            scope.get("career_id"), scope.get("branch_id"),
            int(bootstrap["meta"]["active_snapshot_id"]),
        )
        requested_context = (career_id, branch_id, snapshot_id)
        if any(value is not None for value in requested_context):
            if any(value is None for value in requested_context):
                raise ValueError("career_id, branch_id and snapshot_id must be provided together")
            if requested_context != active_context:
                raise ContainerError("Player profile context changed; reload the active workspace.")
        career_id, branch_id, snapshot_id = active_context
        preview = getattr(self, '_roster_preview', None)
        if preview:
            matches = [p for p in preview['players'] if p['player_id'] == player_id
                       and (occurrence_key is None or p['occurrence_key'] == occurrence_key)]
            if len(matches) > 1:
                raise ContainerError('Duplicate preview identity; choose an occurrence.')
            if matches:
                player = dict(matches[0])
                roster_record = next((p for p in bootstrap['my_team']['players'] if p['player_id'] == player_id), None)
                player.update(data_snapshot_id=None, is_historical=False, is_preview=True,
                              source_date=preview['date'], source_sha256=preview['sha256'])
                if roster_record:
                    player['managed_roster'] = dict(roster_record)
                    if not roster_record.get('identity_conflict'):
                        player.update(team_id=roster_record['current_team_id'], team=roster_record['current_team_name'],
                                      team_id_status=roster_record['current_team_status'])
                return {'status': 'ready', 'career_id': career_id, 'branch_id': branch_id,
                        'snapshot_id': snapshot_id, 'occurrence_key': player.get('occurrence_key'),
                        'source_preview': True, 'player': player}
        with closing(self.connect()) as connection:
            snapshot = connection.execute(
                "SELECT snapshot_id FROM snapshots WHERE snapshot_id = ? "
                "AND career_id = ? AND branch_id = ?",
                (snapshot_id, career_id, branch_id),
            ).fetchone()
            if snapshot is None:
                raise FileNotFoundError("Player snapshot is outside the active career branch")
            rows = self._snapshot_player_rows(connection, snapshot_id, player_id, occurrence_key)
            data_snapshot_id = snapshot_id
            roster_record = next((p for p in (bootstrap.get("my_team") or {}).get("players", [])
                                  if p.get("player_id") == player_id), None)
            if not rows and occurrence_key is None and roster_record:
                last = connection.execute(
                    "SELECT MAX(sp.snapshot_id) FROM snapshot_players sp JOIN snapshots s ON s.snapshot_id=sp.snapshot_id "
                    "WHERE s.career_id=? AND s.branch_id=? AND s.snapshot_id<=? AND sp.player_id=?",
                    (career_id, branch_id, snapshot_id, player_id)).fetchone()[0]
                if last is not None:
                    data_snapshot_id = int(last)
                    rows = self._snapshot_player_rows(connection, data_snapshot_id, player_id)
            if not rows and occurrence_key is None and roster_record:
                from .mini_managed import load_managed_rows
                rows = {k: r for k, r in load_managed_rows(connection, snapshot_id, career_id, branch_id, compact=False).items()
                        if r.get("player_id") == player_id}
            if not rows:
                raise FileNotFoundError(f"Player {player_id} is unavailable in the active snapshot or verified roster history")
            if len(rows) > 1:
                raise ContainerError("player_id is duplicated in this snapshot; occurrence_key is required.")
            previous = connection.execute(
                "SELECT snapshot_id FROM snapshots WHERE career_id = ? AND branch_id = ? AND snapshot_id < ? "
                "ORDER BY snapshot_id DESC LIMIT 1",
                (career_id, branch_id, data_snapshot_id),
            ).fetchone()
            previous_rows = self._snapshot_player_rows(
                connection, int(previous[0]), player_id, next(iter(rows))
            ) if previous else {}
            self._resolve_snapshot_identities(connection, data_snapshot_id, rows)
            if previous:
                self._resolve_snapshot_identities(connection, int(previous[0]), previous_rows)
            if data_snapshot_id == snapshot_id:
                from .mini_managed import merge_managed_rows
                merge_managed_rows(connection, snapshot_id, career_id, branch_id, rows, compact=False)
            player = self.players(connection, data_snapshot_id, rows, previous_rows)[0]
            if data_snapshot_id == snapshot_id:
                profile_overlay, profile_applied, _ = self._mini_overlay(
                    connection, snapshot_id, career_id, branch_id)
                self._apply_mini_overlay([player], profile_overlay)
                self._apply_mini_ratings([player], mini_ratings.latest(
                    connection, snapshot_id, career_id, branch_id, allowed_ids=profile_applied))
            player["data_snapshot_id"] = data_snapshot_id
            player["is_historical"] = data_snapshot_id != snapshot_id
            if roster_record:
                player["managed_roster"] = dict(roster_record)
                if data_snapshot_id == snapshot_id and not roster_record.get("identity_conflict"):
                    player["team_id"] = roster_record.get("current_team_id")
                    player["team"] = roster_record.get("current_team_name")
                    player["team_id_status"] = roster_record.get("current_team_status")
        # Gender filters discovery, not snapshot membership. Managed-club rows
        # may have UNKNOWN gender (generic Create Club reference league); retain
        # that evidence without rejecting a verified occurrence in this context.
        return {
            "status": "ready",
            "career_id": career_id,
            "branch_id": branch_id,
            "snapshot_id": snapshot_id,
            "occurrence_key": player.get("occurrence_key"),
            "player": player,
        }

    def prepare_roster_preview(self, source_path: Path, career_id: int, branch_id: int) -> dict:
        """Show a real, unsaved source through the production My Team resolver.

        Available only in an explicitly read-only session. No temporary DB,
        snapshot insertion, Mini confirmation or full-attribute persistence.
        """
        if not getattr(self, 'read_only', False):
            raise ContainerError('A roster preview requires a read-only session.')
        from copy import deepcopy
        from .history import _occurrences
        from .mini_source import load_reference_cache, load_save_preview_projection
        from .save_scanner import read_save_header
        with closing(self._readonly_history()) as connection:
            early_hash = hashlib.sha256(storage.read_shared(source_path)).hexdigest()
            scope = check_source_scope(connection, read_save_header(source_path), career_id, branch_id, early_hash)
            if scope != 'SCOPE_MATCHED':
                raise ContainerError(scope)
            reference = load_reference_cache(self.workspace / 'game_data' / 'metadata.json')
            incoming = load_save_preview_projection(source_path, reference)
            if check_source_scope(connection, incoming.header, career_id, branch_id, incoming.sha256) != 'SCOPE_MATCHED':
                raise ContainerError('REJECTED_WRONG_SCOPE')
            if incoming.header.calendar_date_status != 'VERIFIED':
                raise ContainerError('Preview source date is not verified.')
            self._cached_game_data = reference
            self._roster_preview = None
            payload = deepcopy(self.bootstrap(prepare=True, career_id=career_id, branch_id=branch_id))
            if payload.get('status') != 'ready':
                raise ContainerError('A scoped full snapshot is required for roster-history preview.')
            sid = payload['meta']['active_snapshot_id']
            day = incoming.header.valid_in_game_date
            baseline_day = connection.execute('SELECT career_date FROM snapshots WHERE snapshot_id=?', (sid,)).fetchone()[0]
            if baseline_day and day < baseline_day:
                raise ContainerError('Preview source predates the active snapshot.')
            proof = dict(incoming.managed_club or {})
            if proof.get('club_id') == (payload.get('club_tenure') or {}).get('club_id'):
                proof['club_name'] = (payload.get('my_team') or {}).get('managed_club_name')
            stored_all = [dict(r) for r in connection.execute(
                "SELECT * FROM career_roster_history WHERE career_id = ? AND (branch_id = ? OR (branch_id IS NULL AND ? IS NULL))",
                (career_id, branch_id, branch_id)).fetchall()]
            history = recover_roster_history(connection, career_id, branch_id, sid, proof.get('club_id'), stored_all)
            relevant = {p['player_id'] for p in history} | set((proof.get('contract_clubs_by_player') or {}).keys())
            rows = {key: dict(row, content_hash=None, occurrence_key=key)
                    for key, pid, occurrence, row in _occurrences(incoming.semantic_report['players']) if pid in relevant}
            self._resolve_snapshot_identities(connection, sid, rows)
            players = self.players(connection, sid, rows, {}, career_date=day)
            team = self._managed_roster_payload(proof, players, history, sid, day,
                                               connection=connection, career_id=career_id, branch_id=branch_id)
            team['source_preview'] = True
            payload.update(my_team=team, club_tenure=proof)
            payload['meta']['roster_preview'] = {'source_date': day, 'source_sha256': incoming.sha256, 'persisted': False}
            self._roster_preview = {'career_id': career_id, 'branch_id': branch_id, 'date': day,
                                    'path': str(source_path), 'sha256': incoming.sha256, 'payload': payload, 'players': players}
            # Never serve the earlier serialized baseline bootstrap for this view.
            self._serialized_cache.pop('bootstrap', None)
            return team

    def _game_data_or_none(self) -> Any:
        if self._cached_game_data is None:
            try:
                self._cached_game_data = load_game_data(None, self.workspace)
            except (ContainerError, OSError):
                return None
        return self._cached_game_data

    def _career_club_link(self, links: list[Any], game_data: Any) -> tuple[list[Any], dict[str, Any]]:
        """The links to real clubs, and the one that stands for the player (a copy)."""

        club_links = [
            l for l in links
            if l.get("league_key") not in NON_CAREER_LEAGUE_KEYS
            and not (game_data and self._is_international_team(l.get("team_id"), game_data))
        ]
        return club_links, dict(club_links[0] if club_links else (links[0] if links else {}))

    def players(
        self,
        connection: sqlite3.Connection,
        snapshot_id: int,
        current_rows: dict[str, dict[str, Any]] | None = None,
        previous_rows: dict[str, dict[str, Any]] | None = None,
        *,
        career_date: str | None = None,
    ) -> list[dict[str, Any]]:
        current_rows = current_rows or _snapshot_rows(connection, snapshot_id)
        previous_rows = previous_rows or {}
        snapshot = connection.execute("SELECT career_date FROM snapshots WHERE snapshot_id = ?", (snapshot_id,)).fetchone()
        career_date = career_date or (snapshot[0] if snapshot else None)
        game_data = self._game_data_or_none()
        result: list[dict[str, Any]] = []
        youth_pool_gender = _youth_pool_gender(current_rows)
        for key, row in current_rows.items():
            fields = row["fields"]
            links = row["links"]
            club_links, link = self._career_club_link(links, game_data)
            team_id = link.get("team_id")
            scope_res = _scope_keeping_youth_gender(team_id, link, link, youth_pool_gender)
            link.update(scope_res)
            field_changes = {}
            if key in previous_rows:
                before = previous_rows[key]["fields"]
                field_changes = {name: (value, fields.get(name)) for name, value in before.items() if value != fields.get(name)}
            birthdate = fields.get("birthdate")
            join_date = fields.get("join_date")
            if join_date is None and isinstance(fields.get("join_date_lilian_day"), int):
                try:
                    join_date = (date(1582, 10, 14) + timedelta(days=fields["join_date_lilian_day"])).isoformat()
                except OverflowError:
                    join_date = None
            computed_age = _age(birthdate, career_date)
            field_status = dict(row.get("field_status", {}))
            evidence = (
                dict(row.get("field_evidence") or {})
                if row.get("field_evidence_compact")
                else (row.get("field_evidence") or field_evidence_for_fields(fields, field_status))
            )
            birthdate_evidence = evidence.get("birthdate") if isinstance(evidence.get("birthdate"), Mapping) else {}
            reference_catalog_row = isinstance(evidence.get("reference_club"), Mapping)
            reference_club_evidence = evidence.get("reference_club") if reference_catalog_row else {}
            reference_club = reference_club_evidence.get("value") if isinstance(reference_club_evidence, Mapping) else {}
            reference_club = reference_club if isinstance(reference_club, Mapping) else {}
            reference_league_evidence = evidence.get("reference_league") if isinstance(evidence.get("reference_league"), Mapping) else {}
            raw_reference_league_name = (
                reference_league_evidence.get("raw_value")
                or reference_club.get("league_name")
                or reference_league_evidence.get("value")
            )
            display_reference_league_name = _reference_display_league_name(raw_reference_league_name)
            if raw_reference_league_name:
                evidence["reference_league_raw"] = {
                    "value": raw_reference_league_name,
                    "status": "VERIFIED",
                    "source": "reference_fc27_cas08.db :: onMQ.HEQX raw league name",
                    "provenance": "GAME_REFERENCE",
                }
                evidence["reference_league"] = {
                    "value": display_reference_league_name,
                    "status": "COMPUTED",
                    "source": "reference_fc27_cas08.db :: onMQ.HEQX raw -> terminal (n) suffix normalization",
                    "provenance": "GAME_REFERENCE_DERIVED",
                    "raw_value": raw_reference_league_name,
                }
                reference_league_evidence = evidence["reference_league"]
            reference_team_name = reference_club.get("team_name")
            reference_team_id = reference_club.get("team_id")
            reference_league_name = display_reference_league_name
            reference_league_id = reference_club.get("league_id")
            reference_league_key = reference_club.get("league_key")
            reference_profile = (
                "FC27_REFERENCE"
                if reference_team_name and reference_club_evidence.get("provenance") == "GAME_REFERENCE"
                else "UNKNOWN"
            )
            evidence_provenance = "GAME_REFERENCE_DERIVED" if reference_catalog_row else "SAVE_DERIVED"
            field_status["birthdate"] = "COMPUTED" if birthdate else "UNKNOWN"
            field_status["age"] = "COMPUTED" if computed_age is not None else "UNKNOWN"
            field_status.setdefault("contract_year", "UNKNOWN")
            evidence["birthdate"] = {
                "value": birthdate,
                "status": field_status["birthdate"],
                "source": "CZUM.WVIU (Lilian day to ISO date)",
                "provenance": birthdate_evidence.get("provenance", evidence_provenance),
            }
            evidence["age"] = {
                "value": computed_age,
                "status": field_status["age"],
                "source": "birthdate + confirmed career date" if computed_age is not None else "confirmed career date or birthdate was unavailable",
                "provenance": evidence_provenance,
            }
            # contract_years_remaining: COMPUTED when career_date is known.
            # Negative = contract already expired (HEURISTIC — player may have
            # renewed or been released without this snapshot capturing it).
            # UNKNOWN when career_date was not supplied by the user.
            contract_year_val = fields.get("contract_end_year")
            if contract_year_val is None:
                contract_year_val = fields.get("contract_year")
                if isinstance(contract_year_val, int) and contract_year_val < 100:
                    contract_year_val = None
            if career_date and isinstance(contract_year_val, int):
                season_end = _season_end_year(career_date)
                remaining = contract_year_val - season_end
                if remaining >= 0:
                    cyr_status = "COMPUTED"
                    cyr_source = "contract end year (2000 + CZUM.qvmK) − end year of the current season; 0 = ends this season"
                else:
                    # Negative: contract expired in save — could have been
                    # renewed after this snapshot; do not present as fact.
                    cyr_status = "HEURISTIC"
                    cyr_source = "contract end year − current season end year: negative, contract already ended (free agent pool or renewed later)"
                contract_years_remaining: int | None = remaining
            else:
                contract_years_remaining = None
                cyr_status = "UNKNOWN"
                cyr_source = (
                    "verified career_date unavailable"
                    if not career_date
                    else "contract_year (CZUM.qvmK) not available for this player"
                )
            field_status["contract_years_remaining"] = cyr_status
            evidence["contract_years_remaining"] = {
                "value": contract_years_remaining,
                "status": cyr_status,
                "source": cyr_source,
                "provenance": "SAVE_DERIVED",
            }
            # A ZrAO record is only loan-shaped evidence.  The canonical reader
            # downgrades legacy presence-only claims to UNKNOWN until an
            # independent ownership/transition marker is available.
            # parent_club_name is resolved later via game-data enrichment
            # (same path as team name). If not available, stays UNKNOWN.
            loan_item = evidence.get("loan_status", {}) if isinstance(evidence, dict) else {}
            loan_end_date_val = (
                evidence.get("loan_end_date", {}).get("value")
                if isinstance(evidence.get("loan_end_date"), dict)
                else fields.get("loan_end_date")
            )
            parent_club_id_loan = evidence.get("parent_club_id", {}).get("value") if isinstance(evidence, dict) else None

            loan_is_verified = False
            is_on_loan_val = None
            if isinstance(loan_item, dict) and loan_item.get("status") == "VERIFIED" and loan_item.get("value") in {"ON_LOAN", "NOT_ON_LOAN"}:
                loan_is_verified = True
                is_on_loan_val = (loan_item.get("value") == "ON_LOAN")
            elif parent_club_id_loan is not None and loan_end_date_val and career_date:
                loan_is_verified = True
                is_on_loan_val = bool(loan_end_date_val >= career_date)
            elif parent_club_id_loan is not None:
                loan_is_verified = True
                is_on_loan_val = True

            field_status["is_on_loan"] = "VERIFIED" if loan_is_verified else "UNKNOWN"
            field_status["parent_club_id_from_loan"] = "VERIFIED" if (parent_club_id_loan is not None) else "UNKNOWN"
            evidence["is_on_loan"] = {
                "value": is_on_loan_val,
                "status": "VERIFIED" if loan_is_verified else "UNKNOWN",
                "source": "ZrAO.ykFq + ZrAO.gEHq (loan end date check)" if loan_is_verified else "ZrAO presence/absence without independent active-loan status",
                "provenance": "SAVE",
            }
            evidence["parent_club_id_from_loan"] = {
                "value": parent_club_id_loan,
                "status": "VERIFIED" if parent_club_id_loan is not None else "UNKNOWN",
                "source": "ZrAO.GlCc" if parent_club_id_loan is not None else "ZrAO parent code is not sufficient to establish current loan ownership",
                "provenance": "SAVE",
            }

            evidence["join_date"] = {
                "value": join_date,
                "status": "COMPUTED" if join_date is not None else "UNKNOWN",
                "source": "CZUM.vTpl (Lilian day to ISO date)",
                "provenance": "SAVE_DERIVED",
            }
            evidence["team"] = {
                "value": link.get("team_name"),
                "status": "VERIFIED" if link.get("team_name_status") == "VERIFIED" else "UNKNOWN",
                "source": (
                    "FC27 current career team is unresolved; reference_club is separate evidence"
                    if reference_catalog_row and not links
                    else "RrqT.mCXg + installed FC26 lyxL team pool"
                ),
                "provenance": "UNKNOWN" if reference_catalog_row and not links else "GAME_REFERENCE",
            }
            league_name = link.get("league_name") if link.get("league_status") == "VERIFIED" else None
            league_id = link.get("league_id") if link.get("league_status") == "VERIFIED" else None
            league_key = link.get("league_key") if link.get("league_status") == "VERIFIED" else None
            evidence["league"] = {
                "value": league_name,
                "status": "VERIFIED" if league_name else "UNKNOWN",
                "league_id": league_id,
                "league_key": league_key,
                "competition_key": league_key,
                "source": "RrqT.mCXg -> qdZF.aQrQ -> onMQ.aQrQ -> onMQ.HEQX" if league_name else (
                    "FC27 current career league is unresolved; reference_league is separate evidence"
                    if reference_catalog_row and not links else "qdZF bridge unmapped or missing team link"
                ),
                "provenance": "UNKNOWN" if reference_catalog_row and not links else "GAME_REFERENCE",
            }
            reference_gender = evidence.get("gender") if isinstance(evidence.get("gender"), Mapping) else {}
            reference_gender_is_derived = bool(
                reference_gender.get("value") in {"MEN", "WOMEN"}
                and reference_gender.get("provenance") == "GAME_REFERENCE_DERIVED"
            )
            link_gender_is_verified = link.get("gender") in {"MEN", "WOMEN"}
            gender = link.get("gender") if link_gender_is_verified else (
                reference_gender.get("value") if reference_gender_is_derived else None
            )
            gender_status = (link.get("gender_status") if link_gender_is_verified else None) or (
                "COMPUTED" if reference_gender_is_derived else reference_gender.get("status")
            ) or ("COMPUTED" if gender else "UNKNOWN")
            gender_source = (link.get("gender_source") if link_gender_is_verified else None) or (
                "reference club league classification" if reference_gender_is_derived else reference_gender.get("source")
            ) or ("RrqT.mCXg -> qdZF.aQrQ -> onMQ.aQrQ -> onMQ.HEQX/SDHe (league-key derived classification)" if gender else "No verified gender field in save; league is generic/unmapped")
            gender_provenance = (link.get("gender_provenance") if link_gender_is_verified else None) or (
                "GAME_REFERENCE_DERIVED" if reference_gender_is_derived else reference_gender.get("provenance")
            ) or ("GAME_REFERENCE_DERIVED" if gender else "SAVE")
            evidence["gender"] = {
                "value": gender,
                "status": gender_status,
                "league_key": league_key,
                "competition_key": league_key,
                "source": gender_source,
                "provenance": gender_provenance,
            }
            roster_type = link.get("roster_type") or row.get("roster_type") or "UNKNOWN"
            roster_status = link.get("roster_status") or row.get("roster_status") or "UNKNOWN"
            is_free_agent = (roster_type == "FREE_AGENT")
            evidence["free_agent"] = {
                "value": True if is_free_agent else None,
                "status": "COMPUTED" if is_free_agent else "UNKNOWN",
                "source": "verified team_id override (NG - FA / NG - FA Women)" if is_free_agent else "No independently verified free agent field or status code in save; lack of team link is not free agent evidence",
                "provenance": "GAME_REFERENCE_DERIVED" if is_free_agent else "SAVE",
            }
            contract = evidence.get("club_contract", {}).get("value") if isinstance(evidence.get("club_contract"), dict) else None
            weekly_wage = evidence.get("weekly_wage")
            if contract is None and isinstance(weekly_wage, dict) and isinstance(weekly_wage.get("details"), dict):
                contract = weekly_wage["details"]
            save_wage = weekly_wage if (isinstance(weekly_wage, dict) and str(weekly_wage.get("source", "")).startswith("CZUM.cmGX")) else None
            if save_wage is not None:
                evidence["weekly_wage"] = save_wage
            elif contract is not None:
                evidence["weekly_wage"] = {
                    "value": contract.get("weekly_wage"),
                    "status": contract.get("wage_status", "VERIFIED"),
                    "source": contract.get("wage_source", "DvsP.cmGX"),
                    "provenance": contract.get("wage_provenance", "SAVE"),
                    "details": contract,
                }
                evidence["club_contract"] = {
                    "value": contract,
                    "status": contract.get("wage_status", "VERIFIED"),
                    "source": contract.get("wage_source", "DvsP.cmGX"),
                    "provenance": contract.get("wage_provenance", "SAVE"),
                }
            else:
                evidence["weekly_wage"] = {
                    "value": None,
                    "status": "UNKNOWN",
                    "source": "DvsP.cmGX (no user-club contract row)",
                    "provenance": "SAVE",
                }
            _save_rc = evidence.get("release_clause")
            if isinstance(_save_rc, dict) and str(_save_rc.get("source", "")).startswith("CZUM.pSzm"):
                evidence["release_clause"] = _save_rc
            else:
                evidence["release_clause"] = {
                    "value": None,
                    "status": "UNKNOWN",
                    "source": "CZUM.pSzm not present in this snapshot (import a fresh snapshot)",
                    "provenance": "SAVE",
                }
            evidence["market_value"] = {
                "value": None,
                "status": "UNKNOWN",
                "source": "No statically stored player market value in save",
                "provenance": "SAVE",
            }
            nat_evidence = evidence.get("nationality") or {}
            nationality_name = fields.get("nationality") or fields.get("nationality_name") or nat_evidence.get("value")
            nationality_iso = fields.get("nationality_iso") or nat_evidence.get("nationality_iso")
            nationality_status = field_status.get("nationality") or nat_evidence.get("status") or ("VERIFIED" if nationality_name else "UNKNOWN")
            evidence["nationality"] = {
                "value": nationality_name,
                "status": nationality_status,
                "nationality_id": fields.get("nationality_id"),
                "nationality_iso": nationality_iso,
                "source": "CZUM.enmm -> Crbb.LEtt -> Crbb.zMVU" if nationality_name else "CZUM.enmm unmapped or Crbb pool not loaded",
                "provenance": "GAME_REFERENCE",
            }
            evidence["nationality_name"] = {
                "value": nationality_name,
                "status": nationality_status,
                "nationality_id": fields.get("nationality_id"),
                "source": "CZUM.enmm -> Crbb.LEtt -> Crbb.zMVU" if nationality_name else "CZUM.enmm unmapped or Crbb pool not loaded",
                "provenance": "GAME_REFERENCE",
            }
            evidence["nationality_iso"] = {
                "value": nationality_iso,
                "status": nationality_status if nationality_iso else "UNKNOWN",
                "nationality_id": fields.get("nationality_id"),
                "source": "CZUM.enmm -> Crbb.LEtt -> Crbb.UItq" if nationality_iso else "CZUM.enmm unmapped or Crbb pool not loaded",
                "provenance": "GAME_REFERENCE",
            }
            for name, item in evidence.items():
                # Compact evidence payloads carry scalar format metadata (for
                # example ``_fmt: 2``). It is not a player field and must not
                # be interpreted as an evidence object.
                if name.startswith("_") or not isinstance(item, Mapping):
                    continue
                field_status[name] = item.get("status", "UNKNOWN")
            manifest = _load_manifest("fc27-cmmgr-structural-v1")
            playstyle_map = {**manifest["playstyle_map"],      # goalkeeper PlayStyles are stored as slot 100 and up
                             **{str(100 + int(slot)): spec for slot, spec in manifest["gk_playstyle_map"].items()}}
            playstyle_provenance = (
                evidence.get("playstyles", {}).get("provenance", "SAVE_DERIVED")
                if isinstance(evidence.get("playstyles"), Mapping)
                else "SAVE_DERIVED"
            )
            playstyle_plus_provenance = (
                evidence.get("playstyles_plus", {}).get("provenance", playstyle_provenance)
                if isinstance(evidence.get("playstyles_plus"), Mapping)
                else playstyle_provenance
            )
            raw_playstyles = fields.get("playstyles", []) or []
            enriched_playstyles = [
                {
                    "slot": ps["slot"],
                    "kind": "standard",
                    "name": ps.get("name") if ps.get("provenance") == "GAME_REFERENCE_DERIVED" else playstyle_map.get(str(ps["slot"]), {}).get("name", ps.get("name")),
                    "category": ps.get("category") if ps.get("provenance") == "GAME_REFERENCE_DERIVED" else playstyle_map.get(str(ps["slot"]), {}).get("category", ps.get("category")),
                    "label_tr": ps.get("label_tr") if ps.get("provenance") == "GAME_REFERENCE_DERIVED" else playstyle_map.get(str(ps["slot"]), {}).get("label_tr", ps.get("label_tr")),
                    "status": "VERIFIED" if str(ps["slot"]) in playstyle_map else "UNKNOWN",
                    "provenance": ps.get("provenance", playstyle_provenance),
                }
                for ps in raw_playstyles
                if isinstance(ps, dict) and "slot" in ps
            ] if isinstance(raw_playstyles, list) else []
            raw_playstyles_plus = fields.get("playstyles_plus", []) or []
            enriched_playstyles_plus = [
                {
                    "slot": ps["slot"],
                    "kind": "plus",
                    "name": ps.get("name") if ps.get("provenance") == "GAME_REFERENCE_DERIVED" else playstyle_map.get(str(ps["slot"]), {}).get("plus_name", playstyle_map.get(str(ps["slot"]), {}).get("name", ps.get("name"))),
                    "category": ps.get("category") if ps.get("provenance") == "GAME_REFERENCE_DERIVED" else playstyle_map.get(str(ps["slot"]), {}).get("category", ps.get("category")),
                    "label_tr": ps.get("label_tr") if ps.get("provenance") == "GAME_REFERENCE_DERIVED" else playstyle_map.get(str(ps["slot"]), {}).get("plus_label_tr", playstyle_map.get(str(ps["slot"]), {}).get("label_tr", ps.get("label_tr"))),
                    "status": "VERIFIED" if str(ps["slot"]) in playstyle_map else "UNKNOWN",
                    "provenance": ps.get("provenance", playstyle_plus_provenance),
                }
                for ps in raw_playstyles_plus
                if isinstance(ps, dict) and "slot" in ps
            ] if isinstance(raw_playstyles_plus, list) else []
            overall = fields.get("overall_rating")
            potential = fields.get("potential")
            result.append({
                # Keep filterable semantic values at the top level. The compact
                # catalog projects these values without carrying their verbose
                # evidence objects; the profile endpoint still returns both.
                **fields,
                "snapshot_id": snapshot_id,
                "career_date": career_date,
                "team_ids": sorted({l["team_id"] for l in links if type(l.get("team_id")) is int}),
                # Same links without national-team call-ups, so a called-up player still has one club.
                "club_team_ids": sorted({l["team_id"] for l in club_links
                                          if type(l.get("team_id")) is int and not is_international_link(l)}),
                "gender_scope": link.get("gender_scope") or (gender or "UNKNOWN"),
                "competition_scope": "UNKNOWN",
                "scope_status": "COMPUTED" if (gender or link.get("gender_scope") in {"MEN", "WOMEN"}) else "UNKNOWN",
                "gender": gender,
                "gender_status": gender_status,
                "gender_source": gender_source,
                "gender_provenance": gender_provenance,
                "league": league_name,
                "league_id": league_id,
                "league_key": league_key,
                "competition_key": league_key,
                "league_status": "VERIFIED" if league_name else "UNKNOWN",
                "free_agent": True if is_free_agent else None,
                "free_agent_status": "COMPUTED" if is_free_agent else "UNKNOWN",
                "roster_type": roster_type,
                "roster_status": roster_status,
                "team_link_status": "VERIFIED" if link.get("team_name_status") == "VERIFIED" else ("YOUTH_SQUAD" if link.get("team_id") == 112263 else ("NO_LINK" if not row.get("links") else "TEAM_UNKNOWN")),
                # Reference club/league are presentation-only fields for the
                # FC27 reference-backed preview. Canonical current-career
                # team/league above remain UNKNOWN when save links are absent.
                "reference_profile": reference_profile,
                "reference_team": reference_team_name,
                "reference_team_id": reference_team_id,
                "reference_team_status": reference_club_evidence.get("status", "UNKNOWN") if reference_team_name else "UNKNOWN",
                "reference_team_provenance": reference_club_evidence.get("provenance", "UNKNOWN") if reference_team_name else "UNKNOWN",
                "reference_league": reference_league_name,
                "reference_league_id": reference_league_id,
                "reference_league_key": reference_league_key,
                "reference_league_status": reference_league_evidence.get("status", "UNKNOWN") if reference_league_name else "UNKNOWN",
                "reference_league_provenance": reference_league_evidence.get("provenance", "UNKNOWN") if reference_league_name else "UNKNOWN",
                "player_id": row["player_id"],
                "occurrence": int(key.rsplit(":", 1)[-1]),
                "occurrence_key": key,
                "content_hash": row["content_hash"],
                "field_status": field_status,
                "evidence": evidence,
                "attributes": {name: item for name, item in evidence.items() if name not in {"player_id", "first_name_id", "last_name_id", "common_name_id"}},
                "name": row.get("display_name") or "UNKNOWN",
                "first_name": row.get("first_name"),
                "last_name": row.get("last_name"),
                "common_name": row.get("common_name"),
                "display_name": row.get("display_name"),
                "search_aliases": row.get("search_aliases") or [],
                "name_resolution_status": row.get("name_resolution_status", "UNKNOWN"),
                "name_resolution_kind": row.get("name_resolution_kind", "UNRESOLVED"),
                "name_resolution_completeness": row.get("name_resolution_completeness", "NONE"),
                "name_resolution_source": row.get("name_resolution_source"),
                "nationality": nationality_name,
                "nationality_name": nationality_name,
                "nationality_iso": nationality_iso,
                "nationality_id": fields.get("nationality_id"),
                "nationality_status": nationality_status,
                "birthdate": birthdate,
                "age": computed_age,
                "overall": overall,
                "potential": potential,
                "position": fields.get("preferred_position_1_label") or "UNKNOWN",
                "pace": fields.get("sprint_speed"),
                "contract_year": fields.get("contract_year"),
                "contract_years_remaining": contract_years_remaining,
                "contract_years_remaining_status": cyr_status,
                "join_date_lilian_day": fields.get("join_date_lilian_day"),
                "join_date": join_date,
                "weekly_wage": evidence["weekly_wage"]["value"],
                "wage_scope": "USER_CLUB_CONTRACT",
                "wage_status": evidence["weekly_wage"]["status"],
                "wage_source": evidence["weekly_wage"]["source"],
                "wage_provenance": evidence["weekly_wage"]["provenance"],
                "contract_club_id": (evidence.get("club_contract", {}).get("value") or {}).get("contract_club_id") if isinstance(evidence.get("club_contract"), dict) else None,
                "played_club_id": (evidence.get("club_contract", {}).get("value") or {}).get("played_club_id") if isinstance(evidence.get("club_contract"), dict) else None,
                "parent_club_id": (evidence.get("club_contract", {}).get("value") or {}).get("parent_club_id") if isinstance(evidence.get("club_contract"), dict) else None,
                "linked_team_ids": (evidence.get("club_contract", {}).get("value") or {}).get("linked_team_ids", []) if isinstance(evidence.get("club_contract"), dict) else [],
                # Loan fields from ZrAO
                "is_on_loan": is_on_loan_val,
                "is_on_loan_status": "VERIFIED" if loan_is_verified else "UNKNOWN",
                "parent_club_id_from_loan": parent_club_id_loan if (loan_is_verified or parent_club_id_loan is not None) else None,
                "parent_club_id_from_loan_status": "VERIFIED" if parent_club_id_loan is not None else "UNKNOWN",
                "parent_club_name_from_loan": row.get("parent_club_name_from_loan") or fields.get("parent_club_name"),
                "parent_club_name": fields.get("parent_club_name") or row.get("parent_club_name_from_loan"),
                "loan_end_date": loan_end_date_val,

                "skill_moves": fields.get("skill_moves"),
                "weak_foot": fields.get("weak_foot"),
                "preferred_foot": fields.get("preferred_foot"),
                "height_cm": fields.get("height_cm"),
                "weight_kg": fields.get("weight_kg"),
                "acceleration": fields.get("acceleration"),
                "sprint_speed": fields.get("sprint_speed"),
                "positions": [fields.get(f"preferred_position_{index}_label") for index in range(1, 5) if fields.get(f"preferred_position_{index}_label")],
                "preferred_positions": [fields.get(f"preferred_position_{index}_label") for index in range(1, 5) if fields.get(f"preferred_position_{index}_label")],
                "physical": None,
                "team": link.get("team_name") or "UNKNOWN",
                "team_id": link.get("team_id"),
                "team_id_status": "VERIFIED" if isinstance(link.get("team_id"), int) else "UNKNOWN",
                "league": league_name,
                "league_id": link.get("league_id") if league_name else None,
                "league_status": "VERIFIED" if league_name else "UNKNOWN",
                "portrait_url": f"/api/assets/players/{row['player_id']}.png" if isinstance(row.get("player_id"), int) and row["player_id"] < 280000 else None,
                "team_logo_url": f"/api/assets/clubs/{link['team_id'] - 1}.png" if (isinstance(link.get("team_id"), int) and link["team_id"] >= 1) else None,
                "league_logo_url": f"/api/assets/leagues/{(link.get('league_key') if link.get('league_key') is not None else link.get('competition_key')) - 1}.png" if (isinstance(link.get("league_key") if link.get("league_key") is not None else link.get("competition_key"), int) and (link.get("league_key") if link.get("league_key") is not None else link.get("competition_key")) >= 1) else None,
                "ovr_delta": _delta(field_changes.get("overall_rating")),
                "pot_delta": _delta(field_changes.get("potential")),
                "status": row.get("name_status", "UNKNOWN"),
                "is_new": key not in previous_rows and bool(previous_rows),
                "gained_playstyle_plus": (
                    key in previous_rows
                    and not bool(previous_rows[key].get("fields", {}).get("has_playstyle_plus") or (previous_rows[key].get("fields", {}).get("playstyles_plus") and len(previous_rows[key].get("fields", {}).get("playstyles_plus")) > 0))
                    and bool(fields.get("has_playstyle_plus") or len(enriched_playstyles_plus) > 0)
                ),
                "team_changed": "team_id" in field_changes,
                "value": None,
                "market_value": None,
                "release_clause": fields.get("release_clause"),
                "international_reputation": fields.get("international_reputation"),
                "is_one_club_player": fields.get("is_one_club_player"),
                "is_injury_prone": fields.get("is_injury_prone"),
                "playstyles": enriched_playstyles,
                "playstyles_plus": enriched_playstyles_plus,
                "playstyle_count": fields.get("playstyle_count"),
                "has_playstyle_plus": fields.get("has_playstyle_plus"),
                "player_roles": fields.get("player_roles") or [],
                "has_role_plus_plus": bool(fields.get("has_role_plus_plus")),
            })
        return result

    @staticmethod
    def _scope_history_for_ui(connection, career_id, branch_id, club_tenure, roster_history, transfer_history):
        """After a job change only the viewed club's records (and snapshots) are shown. Single-club careers: unchanged."""
        club_id = (club_tenure or {}).get("club_id") if (club_tenure or {}).get("status") == "VERIFIED_CANDIDATE" else None
        scope = club_scope(connection, career_id, branch_id, club_id)
        if scope is None:
            return roster_history, transfer_history, None
        rows = [r for r in roster_history if r.get("tenure_id") is None or r.get("tenure_id") in scope["tenure_ids"]]
        events = [e for e in transfer_history if snapshot_in_scope(scope, e.get("snapshot_id"))]
        ids = [r[0] for r in connection.execute("SELECT snapshot_id FROM snapshots WHERE career_id=? AND branch_id IS ?",
                                                (career_id, branch_id)).fetchall() if snapshot_in_scope(scope, r[0])]
        return rows, events, ids

    def _snapshot_club_tenure(self, connection, career_id, branch_id, snapshot_id):
        """Resolve the effective source; tenure is label/history cache only."""
        mini_sig = self._mini_update_signature(connection, snapshot_id)
        cache_key = (career_id, branch_id, snapshot_id, mini_sig)
        if cache_key in getattr(self, "_tenure_cache", {}):
            return self._tenure_cache[cache_key]

        row = connection.execute(
            "SELECT snapshot_path,source_sha256,career_date FROM snapshots WHERE snapshot_id=? AND career_id=? AND branch_id=?",
            (snapshot_id, career_id, branch_id),
        ).fetchone()
        if not row:
            return None
        source_path, source_sha256 = row[0], row[1]
        source_date = row[2]
        mini_columns = {r[1] for r in connection.execute('PRAGMA table_info(mini_updates)')}
        has_mini = 'projection_version' in mini_columns
        _, applied, diagnostics = (self._mini_overlay(connection, snapshot_id, career_id, branch_id)
                                   if has_mini else ({}, [], []))
        if any(d.get('field') is None for d in diagnostics):
            res = {'status': 'UNKNOWN', 'club_id': None, 'reason': 'EFFECTIVE_SOURCE_CHAIN_UNVERIFIED'}
            self._tenure_cache[cache_key] = res
            return res
        mini = connection.execute(
            'SELECT source_path,source_sha256,patch_date FROM mini_updates WHERE mini_update_id=? '
            'AND previous_snapshot_id=? AND career_id=? AND branch_id=?',
            (applied[-1], snapshot_id, career_id, branch_id)).fetchone() if applied else None
        if mini:
            source_path, source_sha256 = mini[0], mini[1]
            source_date = mini[2]
        from .managed_club import resolve_managed_club_source
        resolved = resolve_managed_club_source(source_path, source_sha256)
        resolved['source_date'] = source_date
        if resolved.get("status") != "VERIFIED_CANDIDATE":
            self._tenure_cache[cache_key] = resolved
            return resolved
        # A legacy tenure carries a human label only. Its club_id is never used
        # to select current members.
        cached = connection.execute(
            "SELECT club_name FROM career_club_tenures WHERE career_id=? AND branch_id IS ? "
            "AND club_id=? ORDER BY start_snapshot_id DESC LIMIT 1",
            (career_id, branch_id, resolved["club_id"]),
        ).fetchone()
        resolved["club_name"] = cached[0] if cached else None
        self._tenure_cache[cache_key] = resolved
        return resolved

    @staticmethod
    def _historical_return_context(
        connection: sqlite3.Connection,
        career_id: int | None,
        branch_id: int | None,
        snapshot_id: int,
        player_ids: set[int],
        managed_club_id: int,
    ) -> dict[int, dict[str, Any]]:
        """Resolve verified loan returns without rewriting immutable history."""

        return {
            player_id: {
                "parent_club_id": parent_club_id,
                "status": "RETURNED_TO_PARENT",
            }
            for player_id, parent_club_id in historical_returned_parents(
                connection,
                career_id,
                branch_id,
                snapshot_id,
                player_ids,
                managed_club_id,
            ).items()
        }

    @staticmethod
    def _managed_roster_payload(
        club_tenure: dict[str, Any] | None,
        players: list[dict[str, Any]],
        roster_history: list[dict[str, Any]],
        snapshot_id: int,
        career_date: str | None,
        *,
        connection: sqlite3.Connection | None = None,
        career_id: int | None = None,
        branch_id: int | None = None,
    ) -> dict[str, Any]:
        """Build My Team from canonical source membership and retained history.

        RrqT/DvsP membership is independent of ZrAO loan uncertainty. An
        unresolved current club never authorises a cached club or erases history.
        """
        empty_counts = {
            "CURRENT_SQUAD": 0,
            "OTHER_CLUB": 0,
            "ACTIVE": 0,
            "LOANED_IN": 0,
            "LOANED_OUT": 0,
            "RETURNED_TO_PARENT": 0,
            "YOUTH_SQUAD": 0, "SCOUTED": 0,
            "TRANSFERRED": 0,
            "NOT_VISIBLE": 0,
            "UNKNOWN": 0,
            "CONFLICTING_EVIDENCE": 0,
        }
        club_tenure = club_tenure or {}
        club_resolved = club_tenure.get("status") == "VERIFIED_CANDIDATE"
        managed_club_id = club_tenure.get("club_id") if club_resolved else None
        managed_club_name = club_tenure.get("club_name")

        def usable_club_name(value: Any) -> bool:
            text = str(value or "").strip()
            if not text or text.lower() == "create club team":
                return False
            return not (text.lower().startswith("club ") and text[5:].strip().isdigit())

        # The tenure row may contain an ID placeholder from initial career
        # discovery. Prefer a save-derived name already present in the
        # verified roster history, without writing the placeholder back.
        if not usable_club_name(managed_club_name):
            managed_club_name = next(
                (
                    row.get("current_team_name")
                    for row in roster_history
                    if str(row.get("current_team_id")) == str(managed_club_id)
                    and usable_club_name(row.get("current_team_name"))
                ),
                managed_club_name,
            )

        verified_senior_ids = set(club_tenure.get("current_senior_player_ids") or ())
        verified_youth_ids = set(club_tenure.get("current_youth_player_ids") or ())

        def roster_team_id(player: Mapping[str, Any]) -> Any:
            """Current source wins; identical membership rules for full and mini."""

            pid = player.get("player_id")
            if club_resolved and pid in verified_senior_ids:
                return managed_club_id
            if pid in verified_youth_ids:
                return 112263
            source_ids = (club_tenure.get("team_ids_by_player") or {}).get(pid)
            if source_ids is not None:
                if len(source_ids) > 1:
                    # A national-team call-up is a second team link, not a second club.
                    club_ids = player.get("club_team_ids")
                    if club_ids:
                        source_ids = [team_id for team_id in source_ids if team_id in club_ids]
                return source_ids[0] if len(source_ids) == 1 else None

            mini_projection = player.get("mini_projection") or {}
            if "team_id" in mini_projection:
                ids = mini_projection["team_id"].get("value") or []
                if managed_club_id is not None and managed_club_id in ids:
                    return managed_club_id
                if len(ids) != 1:
                    return None
                return ids[0]
            elif len(player.get("team_ids") or []) > 1:
                if managed_club_id is not None and managed_club_id in player["team_ids"]:
                    # National-team links do not negate an explicit club link.
                    return managed_club_id
                club_ids = player.get("club_team_ids") or []
                if len(club_ids) == 1:
                    return club_ids[0]
                return None
            return player.get("team_id")

        if connection is not None:
            roster_history = recover_roster_history(connection, career_id, branch_id, snapshot_id,
                                                    managed_club_id, roster_history)
        history_by_pid = {row["player_id"]: row for row in roster_history if row.get("player_id") is not None}
        grouped = {}
        for player in players:
            if player.get("player_id") is not None:
                grouped.setdefault(player["player_id"], []).append(player)
        players_by_pid = {}
        for pid, occurrences in grouped.items():
            if len(occurrences) == 1:
                players_by_pid[pid] = occurrences[0]
            else:
                # Preserve a single identity diagnostic, not a silent last-row
                # overwrite. Only values common to all occurrences may display.
                common = {key: value for key, value in occurrences[0].items()
                          if all(p.get(key) == value for p in occurrences[1:])}
                common.update(player_id=pid, identity_conflict=True,
                              occurrence_keys=[p.get("occurrence_key") for p in occurrences])
                names = list(dict.fromkeys(p.get("display_name") for p in occurrences if p.get("display_name")))
                common["display_name"] = " / ".join(names) or None
                players_by_pid[pid] = common
        included_ids = set(history_by_pid)
        if club_resolved:
            included_ids.update(verified_senior_ids)
        included_ids.update(verified_youth_ids)
        included_ids.update(
            player_id
            for player_id, player in players_by_pid.items()
            if (managed_club_id is not None and player.get("parent_club_id_from_loan_status") == "VERIFIED"
                and player.get("parent_club_id_from_loan") == managed_club_id)
        )
        historical_returns = (
            Store._historical_return_context(
                connection,
                career_id,
                branch_id,
                snapshot_id,
                {int(player_id) for player_id in included_ids if isinstance(player_id, int)},
                managed_club_id,
            )
            if connection is not None and managed_club_id is not None else {}
        )

        def field_status(player: dict[str, Any], field: str, fallback: str = "UNKNOWN") -> str:
            evidence = player.get("evidence", {}).get(field)
            if isinstance(evidence, dict):
                return evidence.get("status") or fallback
            return player.get("field_status", {}).get(field) or player.get(f"{field}_status") or fallback

        result: list[dict[str, Any]] = []
        for player_id in sorted(included_ids):
            player = players_by_pid.get(player_id)
            history = history_by_pid.get(player_id, {})
            current_team_id = roster_team_id(player) if player else None
            # RrqT youth-pool and managed-club links are only My Team current
            # membership with the same-source DvsP intersection. Keep an old
            # roster-history record visible, but do not promote it to a squad.
            if player and managed_club_id is not None and current_team_id == managed_club_id and player_id not in verified_senior_ids:
                current_team_id = None
            if player and current_team_id == 112263 and player_id not in verified_youth_ids:
                current_team_id = None
            current_team_name = player.get("team") if player else None
            if player and current_team_id != player.get("team_id"):
                current_team_name = (managed_club_name if current_team_id is not None and current_team_id == managed_club_id
                                     else player.get("snapshot_team_name") if current_team_id is not None and current_team_id == player.get("snapshot_team_id")
                                     else None)
            if str(current_team_id) == str(managed_club_id) and not usable_club_name(current_team_name) and usable_club_name(managed_club_name):
                current_team_name = managed_club_name
            current_team_verified = isinstance(current_team_id, int)
            is_on_loan = player.get("is_on_loan") if player else None
            loan_status = player.get("is_on_loan_status") if player else "UNKNOWN"
            parent_club_id = player.get("parent_club_id_from_loan") if player else None
            parent_status = player.get("parent_club_id_from_loan_status") if player else "UNKNOWN"
            historical_return = historical_returns.get(player_id)
            if player is None:
                historical_departure = history.get("departure_type")
                historical_status = history.get("status")
                if historical_return:
                    status = "NOT_VISIBLE"
                    status_reason = "A prior verified LOANED_IN returned to its parent; current absence does not prove a transfer."
                    status_provenance = "CAREER_ROSTER_HISTORY + previous ZrAO.GlCc + snapshot absence"
                elif historical_departure == "TRANSFERRED" or historical_status == "TRANSFERRED":
                    status = "TRANSFERRED"
                    status_reason = "Last verified roster history records a transfer; current absence does not prove retirement."
                    status_provenance = "CAREER_ROSTER_HISTORY + RrqT.team_id"
                elif historical_status == "CONFLICTING_EVIDENCE":
                    status = "CONFLICTING_EVIDENCE"
                    status_reason = "Last roster evidence was contradictory; current absence does not resolve it."
                    status_provenance = "CAREER_ROSTER_HISTORY"
                else:
                    status = "NOT_VISIBLE"
                    status_reason = "Player is absent from the active snapshot; absence does not prove retirement."
                    status_provenance = "SNAPSHOT_ABSENCE"
            else:
                is_youth = current_team_id == 112263
                if player.get("identity_conflict"):
                    status = "CONFLICTING_EVIDENCE"
                elif is_youth:
                    status = "SCOUTED" if (player and (player.get("youth_scouted") or player.get("contract_year") == 0)) else "YOUTH_SQUAD"
                elif not club_resolved:
                    status = "UNKNOWN"
                elif (
                    historical_return
                    and current_team_id == historical_return.get("parent_club_id")
                ):
                    status = "RETURNED_TO_PARENT"
                else:
                    status = classify_managed_roster_status(
                        current_team_id,
                        managed_club_id,
                        is_on_loan,
                        loan_status,
                        parent_club_id,
                        parent_status,
                        loan_end_date=player.get("loan_end_date") if player else None,
                        career_date=career_date,
                    )
                status_reason = {
                    "CURRENT_SQUAD": "Verified current team matches the managed club; loan/ownership remains UNKNOWN.",
                    "OTHER_CLUB": "Verified current team differs; departure type remains UNKNOWN.",
                    "ACTIVE": "RrqT.team_id matches the managed club and ZrAO confirms the player is not on loan.",
                    "LOANED_IN": "ZrAO parent_club_id differs from the managed club and RrqT.team_id matches it.",
                    "LOANED_OUT": "ZrAO parent_club_id matches the managed club and RrqT.team_id differs.",
                    "RETURNED_TO_PARENT": "A previous verified LOANED_IN ended with RrqT.team_id matching the known parent club.",
                    "YOUTH_SQUAD": "Same-source RrqT youth link and DvsP youth contract agree.",
                    "SCOUTED": "Youth-pool member without a youth contract (CZUM.qvmK = 0): a prospect found by a youth scout, not yet in the academy squad (HEURISTIC).",
                    "TRANSFERRED": "RrqT.team_id differs and ZrAO confirms the player is not on loan.",
                    "UNKNOWN": "Current club or player team membership lacks unique verified source evidence; loan uncertainty is assessed separately.",
                    "CONFLICTING_EVIDENCE": "ZrAO loan evidence and RrqT team evidence contradict or cannot be reconciled.",
                }[status]
                if player.get("identity_conflict"):
                    status_reason = "Multiple distinct save occurrences share this player ID; no occurrence was selected or merged."
                status_provenance = (
                    "previous snapshot LOANED_IN + previous ZrAO.GlCc + RrqT.team_id"
                    if status == "RETURNED_TO_PARENT"
                    else "ZrAO.GlCc + ZrAO.ykFq + RrqT.team_id"
                )
                if player.get("identity_conflict"):
                    status_provenance = "snapshot_players.occurrence_key + player_versions"
                elif status in {"CURRENT_SQUAD", "YOUTH_SQUAD", "SCOUTED"}:
                    status_provenance = "SAVE|RrqT.mCXg + DvsP.mCXg (loan/ownership assessed separately)"
                elif status == "OTHER_CLUB":
                    status_provenance = "SAVE|RrqT.mCXg (loan/ownership assessed separately)"
                elif status == "UNKNOWN":
                    status_provenance = "SAVE|RrqT.mCXg + DvsP.mCXg + canonical club resolution"

            status_labels = {
                "CURRENT_SQUAD": "Current squad",
                "OTHER_CLUB": "At another club",
                "ACTIVE": "Active squad",
                "LOANED_IN": "Loaned in",
                "LOANED_OUT": f"On loan at {current_team_name or 'Unknown'}",
                "RETURNED_TO_PARENT": "Returned to parent club",
                "YOUTH_SQUAD": "Youth Squad",
                "SCOUTED": "Scouted prospect",
                "TRANSFERRED": f"Transferred: {current_team_name or 'Unknown'}",
                "NOT_VISIBLE": "No longer visible",
                "UNKNOWN": "Insufficient evidence",
                "CONFLICTING_EVIDENCE": "Conflicting evidence",
            }

            evidence = player.get("evidence", {}) if player else {}
            record = {
                "player_id": player_id,
                "occurrence_key": player.get("occurrence_key") if player else None,
                "occurrence_keys": player.get("occurrence_keys", []) if player else [],
                "identity_conflict": bool(player and player.get("identity_conflict")),
                "profile_snapshot_id": snapshot_id if player else history.get("last_seen_in_club_snapshot_id"),
                "display_name": (player.get("display_name") or history.get("display_name")) if player else history.get("display_name"),
                "current_team_id": current_team_id,
                "current_team_name": current_team_name,
                "current_team_status": "VERIFIED" if current_team_verified else "UNKNOWN",
                "nationality_name": player.get("nationality_name") if player else history.get("nationality_name"),
                "nationality_iso": player.get("nationality_iso") if player else history.get("nationality_iso"),
                "nationality_status": player.get("nationality_status") if player else "UNKNOWN",
                "position": player.get("position") if player else history.get("last_known_position"),
                "position_status": field_status(player, "preferred_position_1_label") if player else "UNKNOWN",
                "positions": player.get("positions", []) if player else [],
                "playstyles": (player.get("playstyles") or []) if player else [],
                "playstyles_plus": (player.get("playstyles_plus") or []) if player else [],
                "player_roles": (player.get("player_roles") or []) if player else [],
                "overall": player.get("overall") if player else history.get("last_known_overall"),
                "potential": player.get("potential") if player else history.get("last_known_potential"),
                "overall_status": field_status(player, "overall_rating") if player else "UNKNOWN",
                "potential_status": field_status(player, "potential") if player else "UNKNOWN",
                "age": player.get("age") if player else None,
                "birthdate": player.get("birthdate") if player else history.get("birthdate"),
                "contract_year": player.get("contract_year") if player else history.get("contract_year"),
                "contract_years_remaining": player.get("contract_years_remaining") if player else None,
                "contract_years_remaining_status": player.get("contract_years_remaining_status") if player else "UNKNOWN",
                "league": player.get("league") if player else None,
                "league_status": player.get("league_status") if player else "UNKNOWN",
                "weekly_wage": player.get("weekly_wage") if player else history.get("current_contract_wage"),
                "current_contract_wage": player.get("weekly_wage") if player else history.get("current_contract_wage"),
                "wage_status": player.get("wage_status") if player else "UNKNOWN",
                "wage_scope": player.get("wage_scope") if player else "USER_CLUB_CONTRACT",
                "is_on_loan": is_on_loan if player else None,
                "parent_club_id_from_loan": parent_club_id,
                "loan_status": loan_status,
                "parent_club_id_status": parent_status,
                "historical_parent_club_id": historical_return.get("parent_club_id") if historical_return else None,
                "historical_parent_club_status": "VERIFIED" if historical_return else "UNKNOWN",
                "roster_category": "CURRENT" if status in {"ACTIVE", "CURRENT_SQUAD"} else "UNKNOWN" if status == "CONFLICTING_EVIDENCE" else status,
                "status": status,
                "status_label": status_labels[status],
                "status_reason": status_reason,
                "status_provenance": status_provenance,
                "first_seen_snapshot_id": history.get("first_seen_snapshot_id"),
                "last_seen_in_club_snapshot_id": history.get("last_seen_in_club_snapshot_id"),
                "departure_type": (
                    "NOT_VISIBLE" if player is None and historical_return
                    else "RETURNED_TO_PARENT" if status == "RETURNED_TO_PARENT"
                    else history.get("departure_type")
                ),
            }
            result.append(record)
            empty_counts[status] = empty_counts.get(status, 0) + 1
            if status == "ACTIVE":
                empty_counts["CURRENT_SQUAD"] = empty_counts.get("CURRENT_SQUAD", 0) + 1
            elif status == "LOANED_IN":
                empty_counts["CURRENT_SQUAD"] = empty_counts.get("CURRENT_SQUAD", 0) + 1
            elif status == "TRANSFERRED":
                empty_counts["OTHER_CLUB"] = empty_counts.get("OTHER_CLUB", 0) + 1

        return {
            "status": "READY" if club_resolved else club_tenure.get("status", "UNKNOWN"),
            "managed_club_id": managed_club_id,
            "resolution_reason": club_tenure.get("reason"),
            "managed_club_confidence": club_tenure.get("confidence", "UNKNOWN"),
            "source_sha256": club_tenure.get("source_sha256"),
            "validation_limit": club_tenure.get("validation_limit"),
            "managed_club_name": managed_club_name,
            "snapshot_id": snapshot_id,
            "career_date": career_date,
            "players": result,
            "counts": empty_counts,
            "provenance": club_tenure.get('provenance', 'SOURCE_MANAGED_CLUB_UNRESOLVED'),
        }

    # ------------------------------------------------------------------ #
    # Career / branch management (writable)
    # ------------------------------------------------------------------ #

    def _writable_history(self) -> sqlite3.Connection:
        """Open a writable connection with migrations applied."""
        if getattr(self, 'read_only', False):
            raise ContainerError('This session is read-only; no database writes are allowed.')
        from .history import _backup_before_identity_migration
        if self._history_initialization_blocked or not self.history_db.is_file():
            self._initialize_history_explicitly()
        _backup_before_identity_migration(self.history_db)
        conn = sqlite3.connect(self.history_db)
        conn.row_factory = sqlite3.Row
        _init_schema(conn)
        conn.commit()
        return conn

    def _readonly_history(self) -> sqlite3.Connection:
        """Open the application DB without migrations or write privileges."""
        uri = storage.readonly_uri(self.history_db)
        connection = sqlite3.connect(uri, uri=True)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        return connection

    @staticmethod
    def _mini_preview_state(value: FieldState) -> dict[str, Any]:
        return {
            "value": value.value,
            "presence": value.presence,
            "confidence": value.confidence,
            "provenance": list(value.provenance),
        }

    @_gc_paused
    def mini_update_preview(
        self,
        *,
        career_id: int,
        branch_id: int,
        save_path: str,
        offset: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Build a sparse Mini Update preview with no database or writer call.

        This endpoint intentionally reads the selected source directly for an
        ephemeral preview. It uses the same canonical projection as the
        scratch writer, but never creates an import copy, snapshot, patch, or
        review row. The source hash and mtime are checked by the parser.
        """
        if self.profile == "FC27_REFERENCE":
            return {
                "status": "REFERENCE_PROFILE_READ_ONLY",
                "action": "REFERENCE_PROFILE_READ_ONLY",
                "persisted": False,
                "reason": "FC27 Reference is read-only until the FC27 save parser is verified.",
                "changes": [],
                "change_count": 0,
                "review_count": 0,
            }
        if type(career_id) is not int or type(branch_id) is not int:
            return {"status": "REJECTED_WRONG_SCOPE", "persisted": False,
                    "changes": [], "change_count": 0}
        target = Path(save_path).expanduser().resolve()
        if not target.is_file():
            raise ContainerError(f"Save file not found: {target}")
        from .save_scanner import read_save_header
        source_header = read_save_header(target)
        if source_header.error:
            raise ContainerError(f"Could not read save header: {source_header.error}")
        offset = max(0, int(offset))
        limit = min(max(int(limit), 1), 200)

        from .mini_source import load_reference_cache, load_save_preview_projection, load_historical_projection

        with closing(self._readonly_history()) as connection:
            scope_row = connection.execute(
                "SELECT c.label AS career_label, b.label AS branch_label "
                "FROM careers c JOIN branches b ON b.career_id=c.career_id "
                "WHERE c.career_id=? AND b.branch_id=?",
                (career_id, branch_id),
            ).fetchone()
            if scope_row is None:
                return {"status": "REJECTED_WRONG_SCOPE", "persisted": False,
                        "changes": [], "change_count": 0}
            latest = connection.execute(
                "SELECT snapshot_id, career_date, career_date_status "
                "FROM snapshots WHERE career_id=? AND branch_id=? "
                "ORDER BY snapshot_id DESC LIMIT 1",
                (career_id, branch_id),
            ).fetchone()
            if latest is None:
                return {"status": "MANUAL_REVIEW", "action": "MANUAL_REVIEW",
                        "persisted": False, "reason": "NO_FULL_SNAPSHOT_BASELINE",
                        "changes": [], "change_count": 0}

            last_mini = None
            table_exists = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='mini_updates'"
            ).fetchone()
            if table_exists:
                last_mini = connection.execute(
                    "SELECT mini_update_id, patch_date, patch_date_status, source_sha256 "
                    "FROM mini_updates WHERE career_id=? AND branch_id=? "
                    "ORDER BY CASE WHEN patch_date IS NULL THEN 1 ELSE 0 END, patch_date DESC, mini_update_id DESC LIMIT 1",
                    (career_id, branch_id),
                ).fetchone()
            effective_date = latest["career_date"] if latest["career_date_status"] == "VERIFIED" else None

            early_scope = check_source_scope(connection, source_header, career_id, branch_id,
                                             hashlib.sha256(storage.read_shared(target)).hexdigest())
            if early_scope != "SCOPE_MATCHED":
                return {"status": early_scope, "action": early_scope, "persisted": False,
                        "changes": [], "change_count": 0, "review_count": 0}
            reference_path = self.workspace / "game_data" / "metadata.json"
            reference = None if source_header.game_version == "fc27" else load_reference_cache(reference_path)
            incoming = load_save_preview_projection(target, reference)
            scope_status = check_source_scope(connection, incoming.header, career_id, branch_id, incoming.sha256)
            source = incoming.header.to_dict()
            base_meta = {
                "snapshot_id": int(latest["snapshot_id"]),
                "career_date": latest["career_date"],
                "career_date_status": latest["career_date_status"],
                "effective_date": effective_date,
                "last_mini_update": dict(last_mini) if last_mini is not None else None,
            }
            common = {
                "mode": "mini_update_preview",
                "persisted": False,
                "scope": {
                    "career_id": career_id,
                    "branch_id": branch_id,
                    "career_label": scope_row["career_label"],
                    "branch_label": scope_row["branch_label"],
                    "status": scope_status,
                },
                "source": {**source, "sha256": incoming.sha256},
                "baseline": base_meta,
                "projection_version": "mini-projection-v1",
                "fields": ["team_id", "league_id", "roster_status", "loan_status", "contract_year", "contract_status"],
            }
            if scope_status != "SCOPE_MATCHED":
                return {**common, "status": scope_status, "action": scope_status,
                        "changes": [], "change_count": 0,
                        "review_count": 0, "review_reasons": {}}
            if incoming.header.calendar_date_status not in {"VERIFIED", "TRANSFER_DEADLINE_REVIEW"} or not incoming.header.valid_in_game_date:
                return {**common, "status": "MANUAL_REVIEW", "action": "MANUAL_REVIEW",
                        "reason": "DATE_UNKNOWN", "changes": [], "change_count": 0,
                        "review_count": 1, "review_reasons": {"DATE_UNKNOWN": 1}}

            base = load_historical_projection(connection, int(latest["snapshot_id"]))
            from .mini_baseline import replay_mini_baseline
            current, effective_date, applied_ids, baseline_diagnostics = replay_mini_baseline(
                connection, base.snapshot_id, career_id, branch_id, base.players, base.header.valid_in_game_date)
            base_meta.update(effective_date=effective_date, applied_mini_update_ids=applied_ids,
                             diagnostics=baseline_diagnostics)
            try:
                from datetime import date as _date
                if effective_date and _date.fromisoformat(incoming.header.valid_in_game_date) < _date.fromisoformat(effective_date):
                    return {**common, "status": "OLDER_SAVE_REJECTED", "action": "OLDER_SAVE_REJECTED",
                            "reason": "SOURCE_DATE_OLDER_THAN_BASELINE", "changes": [], "change_count": 0,
                            "review_count": 0, "review_reasons": {}}
            except ValueError:
                return {**common, "status": "MANUAL_REVIEW", "action": "MANUAL_REVIEW",
                        "reason": "DATE_UNKNOWN", "changes": [], "change_count": 0,
                        "review_count": 1, "review_reasons": {"DATE_UNKNOWN": 1}}

            duplicate = False
            if table_exists:
                duplicate = connection.execute(
                    "SELECT 1 FROM mini_updates WHERE career_id=? AND branch_id=? AND source_sha256=? LIMIT 1",
                    (career_id, branch_id, incoming.sha256),
                ).fetchone() is not None
            plan = plan_patch(current, incoming.players)
            incoming_ratings = (getattr(incoming, "semantic_report", None) or {}).get("ratings") or {}
            rating_info = (mini_ratings.diff(mini_ratings.previous_ratings(connection, base), incoming_ratings, limit=60)
                           if incoming_ratings else {"count": 0, "ovr_up": 0, "ovr_down": 0, "pot_up": 0, "pot_down": 0, "players": []})
            # Duplicate/visibility diagnostics refer to identities, not every
            # field on an otherwise independently verified player.
            diagnostics = base.diagnostics + incoming.diagnostics + baseline_diagnostics
            # Table membership is not active-loan semantics. Duplicate raw loan
            # rows remain source diagnostics, not 36 new user decisions on each
            # preview. A duplicated player identity still blocks its own patch.
            review_diagnostics = [d for d in diagnostics if d.get("reason") != "DUPLICATE_LOAN_RECORD"]
            seen_diagnostics = set()
            for item in review_diagnostics:
                key = (item.get("player_id"), item.get("field"), item.get("reason"), item.get("mini_update_id"))
                if key not in seen_diagnostics:
                    seen_diagnostics.add(key)
                    if item.get("reason") == "DUPLICATE_OCCURRENCE":
                        plan.review = [r for r in plan.review if not (r.get("player_id") == item.get("player_id") and r.get("reason") == "VISIBILITY_CHANGE_ONLY")]
                    plan.review.append(item)
            review_counts: dict[str, int] = {}
            for item in plan.review:
                reason = str(item.get("reason") or "UNKNOWN")
                review_counts[reason] = review_counts.get(reason, 0) + 1
            changes = []
            for player_id, fields in sorted(plan.changes.items()):
                if player_id not in base.players or player_id not in incoming.players:
                    continue
                before = current[player_id]
                after = incoming.players[player_id]
                changes.append({
                    "player_id": player_id,
                    "fields": {
                        field: {
                            "before": self._mini_preview_state(before.get(field, FieldState())),
                            "after": self._mini_preview_state(value),
                        }
                        for field, value in sorted(fields.items())
                    },
                })
            visible = changes[offset:offset + limit]
            field_counts: dict[str, int] = {}
            for row in changes:
                for field in row["fields"]:
                    field_counts[field] = field_counts.get(field, 0) + 1
            action = "unchanged_update" if duplicate else plan.action
            if not duplicate and rating_info["count"] and action in {"no_relevant_changes", "MANUAL_REVIEW"}:
                # New OVR/POT readings are worth saving even when no team or contract moved.
                action = "patch_candidate"
            return {
                **common,
                "status": "ready",
                "action": action,
                "date_confirmation_required": incoming.header.calendar_date_status == "TRANSFER_DEADLINE_REVIEW",
                "source": {**source, "sha256": incoming.sha256},
                "source_date": incoming.header.valid_in_game_date,
                "baseline": {**base_meta, "source_sha256": base.sha256},
                "change_count": 0 if duplicate else len(changes),
                "changes": [] if duplicate else visible,
                "offset": offset,
                "limit": limit,
                "has_more": False if duplicate else offset + limit < len(changes),
                "field_counts": {} if duplicate else field_counts,
                "review_count": 0 if duplicate else len(plan.review),
                "review_player_count": 0 if duplicate else len({r["player_id"] for r in plan.review if r.get("player_id") is not None}),
                "reviews": [] if duplicate else plan.review[offset:offset + limit],
                "review_reasons": {} if duplicate else review_counts,
                "patch_fingerprint": canonical_patch_fingerprint(plan.changes),
                "diagnostics": diagnostics,
                "rating_change_count": 0 if duplicate else rating_info["count"],
                "rating_changes": {} if duplicate else rating_info,
            }

    @_gc_paused
    @_one_writer
    def mini_update_apply(
        self,
        *,
        career_id: int,
        branch_id: int,
        save_path: str,
        confirmation: str,
        expected_sha256: str | None = None,
        expected_patch_fingerprint: str | None = None,
    ) -> dict[str, Any]:
        """Persist one explicitly confirmed canonical Mini Update.

        The source is copied into the persistent LocalAppData workspace and
        revalidated by the same projection used by the read-only preview.  The
        writer can touch only the two mini tables; full snapshot history is not
        part of this transaction.
        """
        if self.profile == "FC27_REFERENCE":
            return {
                "action": "REFERENCE_PROFILE_READ_ONLY",
                "persisted": False,
                "change_count": 0,
                "reason": "FC27 Reference is read-only until the FC27 save parser is verified.",
            }
        from .mini_scratch import MINI_CONFIRMATION, apply_save_patch
        from .mini_source import load_reference_cache

        if confirmation != MINI_CONFIRMATION:
            return {"action": "CONFIRMATION_REQUIRED", "persisted": False, "change_count": 0}
        target = Path(save_path).expanduser().resolve()
        if not target.is_file():
            raise ContainerError(f"Save file not found: {target}")
        if type(career_id) is not int or type(branch_id) is not int:
            return {"action": "REJECTED_WRONG_SCOPE", "persisted": False, "change_count": 0}
        from .save_scanner import read_save_header as _read_header
        reference = None if _read_header(target).game_version == "fc27" else load_reference_cache(
            self.workspace / "game_data" / "metadata.json")
        # Do not route the first Mini Update write through the general writable
        # history helper: that helper is allowed to run legacy schema migrations
        # before the Mini backup is created.  Mini persistence must be strictly
        # opt-in and additive, so open the already-migrated canonical database
        # directly and fail closed when the v006 tables are absent.
        storage.ensure_free_space(self.history_db.parent, storage.MINI_UPDATE_SPACE)
        connection = sqlite3.connect(self.history_db)
        connection.row_factory = sqlite3.Row
        try:
            required_tables = {"mini_updates", "mini_update_player_changes", "snapshots"}
            present_tables = {
                row[0] for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if not required_tables <= present_tables:
                return {
                    "action": "BLOCKED_MINI_SCHEMA_REQUIRED",
                    "reason": "Mini Update storage is not available; no migration was run.",
                    "persisted": False,
                    "change_count": 0,
                }
            result = apply_save_patch(
                connection,
                source_path=target,
                scratch_workspace=self.workspace,
                reference=reference,
                career_id=career_id,
                branch_id=branch_id,
                allow_production=True,
                confirmation=confirmation,
                expected_sha256=expected_sha256,
                expected_patch_fingerprint=expected_patch_fingerprint,
            )
        finally:
            connection.close()
        if result.get("persisted"):
            self._reset_runtime_caches()
            self._refresh_backup_in_background()
        elif result.get("source_sha256"):
            for copied in (self.workspace / "imports").glob(f"*.{str(result['source_sha256'])[:16]}.snapshot"):
                self._discard_failed_copy(copied, target)
        return result

    def list_careers(self) -> dict[str, Any]:
        """Return all careers with their branches and snapshot counts."""
        if self._history_initialization_blocked or not self.history_db.is_file():
            return {
                "careers": [],
                "unassigned_snapshot_count": 0,
                "active": None,
                "workspace": self.workspace_info(),
            }
        with closing(self._readonly_history()) as conn:
            careers_rows = conn.execute(
                "SELECT * FROM careers ORDER BY career_id"
            ).fetchall()
            result: list[dict[str, Any]] = []
            for c in careers_rows:
                c_keys = set(c.keys())
                fingerprint = {
                    "manager_id": c["manager_id"] if "manager_id" in c_keys else None,
                    "manager_head_id": c["manager_head_id"] if "manager_head_id" in c_keys else None,
                    "career_epoch": c["career_epoch"] if "career_epoch" in c_keys else None,
                    "manager_name": c["manager_name"] if "manager_name" in c_keys else None,
                }
                branch_rows = conn.execute(
                    "SELECT b.*, "
                    "(SELECT COUNT(*) FROM snapshots s WHERE s.career_id = b.career_id AND s.branch_id = b.branch_id) AS snapshot_count, "
                    "(SELECT MAX(snapshot_id) FROM snapshots s WHERE s.career_id = b.career_id AND s.branch_id = b.branch_id) AS latest_snapshot_id "
                    "FROM branches b WHERE b.career_id = ? ORDER BY b.branch_id",
                    (c["career_id"],),
                ).fetchall()
                result.append({
                    "career_id": c["career_id"],
                    "label": c["label"],
                    "created_at": c["created_at"],
                    "scope": _scope_metadata(c),
                    "fingerprint": fingerprint,
                    "branches": [
                        {
                            "branch_id": b["branch_id"],
                            "label": b["label"],
                            "snapshot_count": b["snapshot_count"],
                            "latest_snapshot_id": b["latest_snapshot_id"],
                            "scope": _scope_metadata(b),
                            **self._branch_overview(conn, c["career_id"], b["branch_id"]),
                        }
                        for b in branch_rows
                    ],
                })
            unassigned = conn.execute(
                "SELECT COUNT(*) FROM snapshots WHERE career_id IS NULL"
            ).fetchone()[0]
            active_scope = self.workspace_registry.load_active_scope()
            return {
                "careers": result,
                "unassigned_snapshot_count": unassigned,
                "active": {
                    "career_id": active_scope[0], "branch_id": active_scope[1]
                } if active_scope else None,
                "workspace": self.workspace_info(),
            }

    def _squad_card_path(self, career_id: int, branch_id: int) -> Path:
        return self.workspace / "cache" / f"squad-{career_id}-{branch_id}.json"

    def _remember_squad(self, payload: Mapping[str, Any]) -> None:
        """Keep My Team's verified current squad for the start screen, which must not build a whole career."""
        team, meta, scope = payload.get("my_team") or {}, payload.get("meta") or {}, payload.get("scope") or {}
        if getattr(self, "read_only", False) or team.get("status") != "READY" or scope.get("career_id") is None:
            return
        players = [
            {"name": p.get("display_name"), "ovr": p["overall"], "pot": p.get("potential"), "age": p.get("age"), "wage": p.get("weekly_wage")}
            for p in team.get("players") or []
            if p.get("status") in ("ACTIVE", "CURRENT_SQUAD", "LOANED_IN") and isinstance(p.get("overall"), int)
        ]
        card = {
            "snapshot_id": meta.get("active_snapshot_id"),
            "mini_update_id": (meta.get("last_mini_update") or {}).get("mini_update_id"),
            "squad": self._squad_summary(players),
        }
        path = self._squad_card_path(scope["career_id"], scope["branch_id"])
        try:
            if not path.is_file() or json.loads(path.read_text(encoding="utf-8")) != card:
                _atomic_write_json(path, card)
        except (OSError, ValueError):
            logging.getLogger(__name__).warning("squad_card_not_saved", exc_info=True)

    @staticmethod
    def _squad_summary(players: list[dict[str, Any]]) -> dict[str, Any] | None:
        if not players:
            return None
        players = sorted(players, key=lambda p: (-p["ovr"], -(p["pot"] or 0)))
        ages = [p["age"] for p in players if p["age"] is not None]
        wages = [p["wage"] for p in players if p["wage"]]
        named = [p for p in players if p["name"]]
        young = [p for p in named if p["pot"] is not None and p["age"] is not None and p["age"] <= 21]
        prospect = max(young, key=lambda p: (p["pot"] > p["ovr"], p["pot"]), default=None)
        return {
            "size": len(players),
            "average_overall": round(sum(p["ovr"] for p in players) / len(players)),
            "average_age": round(sum(ages) / len(ages), 1) if ages else None,
            "weekly_wage": sum(wages) if wages else None,
            "best": {"name": named[0]["name"], "overall": named[0]["ovr"]} if named else None,
            "prospect": {"name": prospect["name"], "overall": prospect["ovr"], "potential": prospect["pot"]} if prospect else None,
            "players": [[p["ovr"], p["pot"], p["name"]] for p in players],
        }

    def _branch_overview(self, conn: sqlite3.Connection, career_id: int, branch_id: int) -> dict[str, Any]:
        """Small club card for the start screen, read only from data the last import already verified."""
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        scope = (career_id, branch_id)
        latest = conn.execute(
            "SELECT snapshot_id, career_date FROM snapshots WHERE career_id=? AND branch_id=? ORDER BY snapshot_id DESC LIMIT 1", scope,
        ).fetchone()
        snapshot_date = career_date = latest["career_date"] if latest else None
        last_mini = self._last_mini_update(conn, latest["snapshot_id"]) if latest else None
        if last_mini and last_mini["patch_date"]:
            career_date = max(career_date or "", last_mini["patch_date"])
        overview: dict[str, Any] = {"career_date": career_date, "club": None, "club_history": [], "squad": None}
        if not {"career_club_tenures", "career_roster_history"} <= tables:
            return overview
        tenures = conn.execute(
            "SELECT tenure_id, club_id, club_name, start_career_date, is_active FROM career_club_tenures "
            "WHERE career_id=? AND branch_id IS ? ORDER BY start_snapshot_id", scope,
        ).fetchall()
        overview["club_history"] = [
            {"club_id": t["club_id"], "club_name": t["club_name"], "since": t["start_career_date"]} for t in tenures
        ]
        active = next((t for t in reversed(tenures) if t["is_active"]), None)
        if active is None or latest is None:
            return overview
        overview["club"] = {"club_id": active["club_id"], "club_name": active["club_name"], "since": active["start_career_date"]}
        try:
            card = json.loads(self._squad_card_path(career_id, branch_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            card = {}
        if (card.get("snapshot_id"), card.get("mini_update_id")) == (latest["snapshot_id"], last_mini and last_mini["mini_update_id"]):
            overview["squad"] = card["squad"]
            return overview
        # Not opened since the last import: the roster table holds the squad of the last full snapshot, which a
        # Mini Update does not rewrite. Say which day it belongs to instead of passing it off as today's squad.
        rows = conn.execute(
            "SELECT display_name, last_known_overall AS ovr, last_known_potential AS pot, "
            "birthdate, current_contract_wage AS wage FROM career_roster_history "
            "WHERE career_id=? AND branch_id IS ? AND tenure_id=? AND status IN ('ACTIVE','CURRENT_SQUAD','LOANED_IN') "
            "AND last_known_overall IS NOT NULL",
            (*scope, active["tenure_id"]),
        ).fetchall()
        overview["squad"] = self._squad_summary([
            {"name": r["display_name"], "ovr": r["ovr"], "pot": r["pot"], "age": _age(r["birthdate"], snapshot_date), "wage": r["wage"]}
            for r in rows
        ])
        if overview["squad"] and career_date != snapshot_date:
            overview["squad"]["as_of"] = snapshot_date
        return overview

    def list_save_files(self) -> dict[str, Any]:
        """List every career save in the EA folder with the career it belongs to (read-only, never imports)."""
        from .save_scanner import hash_save_source, read_save_header

        directory = self.workspace_registry.load_save_directory()
        result: dict[str, Any] = {"status": "ready", "save_directory": str(directory), "saves": []}
        if not directory.is_dir():
            return {**result, "status": "DIRECTORY_MISSING"}
        cache = self.__dict__.setdefault("_save_file_cache", {})
        found = []
        for path in directory.glob("CmMgrC*"):
            try:
                stat = path.stat()
                key = (str(path), stat.st_size, stat.st_mtime_ns)
                if key not in cache:
                    header = read_save_header(path)
                    if header.error or header.game_version == "fc26":
                        continue
                    cache[key] = (header, hash_save_source(path))
            except OSError:
                continue
            found.append((key, *cache[key]))
        for key in set(cache) - {item[0] for item in found}:
            cache.pop(key, None)
        found.sort(key=lambda item: item[1].file_mtime, reverse=True)

        targets = [
            (career, branch) for career in self.list_careers()["careers"] for branch in career["branches"]
        ]
        used: dict[str, set[tuple[int, int]]] = {}
        contexts: dict = {}
        if not targets:
            for _, header, _digest in found:
                result["saves"].append({**header.to_dict(), "match": None})
            return result
        with closing(self._readonly_history()) as conn:
            has_mini = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='mini_updates'"
            ).fetchone() is not None
            for table in ("snapshots", "mini_updates") if has_mini else ("snapshots",):
                for row in conn.execute(f"SELECT source_sha256, career_id, branch_id FROM {table}"):
                    if row[0]:
                        used.setdefault(str(row[0]), set()).add((row[1], row[2]))
            for _, header, digest in found:
                match = None
                for career, branch in targets:
                    if not branch["snapshot_count"]:
                        continue
                    scope = (int(career["career_id"]), int(branch["branch_id"]))
                    status = check_source_scope(conn, header, *scope, digest, contexts)
                    same_club = (branch.get("club") or {}).get("club_id") == header.current_club_id
                    same_manager = career["fingerprint"].get("manager_name") == header.manager_name
                    certain = status == "SCOPE_MATCHED"
                    if not certain and not (status == "MANUAL_REVIEW" and same_club and same_manager):
                        continue
                    if match and not certain:
                        continue
                    game_date, known = header.valid_in_game_date, branch["career_date"]
                    match = {
                        "career_id": scope[0], "branch_id": scope[1],
                        "career_label": career["label"], "branch_label": branch["label"],
                        "career_date": known, "certain": certain,
                        "relation": (
                            "IMPORTED" if scope in used.get(digest, set())
                            else "UNKNOWN" if not game_date or not known
                            else "NEWER" if game_date > known
                            else "OLDER" if game_date < known
                            else "SAME_DATE"
                        ),
                    }
                    if certain:
                        break
                result["saves"].append({
                    **header.to_dict(), "match": match, "already_imported": digest in used,
                })
        return result

    def get_save_directory(self) -> dict[str, Any]:
        """Return configured and default FC save directories (profile-aware)."""
        from .workspace import default_save_directory_for
        configured = self.workspace_registry.load_save_directory()
        default_dir = default_save_directory_for(self.workspace_registry.workspace)
        return {
            "save_directory": str(configured),
            "is_default": configured == default_dir,
            "exists": configured.is_dir(),
            "default_directory": str(default_dir),
        }

    def set_save_directory(self, path: str) -> dict[str, Any]:
        """Update and persist the FC save directory."""
        resolved = Path(path).expanduser().resolve()
        if not resolved.is_dir():
            raise ContainerError(f"Directory does not exist: {resolved}")
        if resolved == self.workspace or self.workspace in resolved.parents:
            raise ContainerError("This is Scoutlas's own data folder. Choose the folder where the game keeps its saves.")
        self.workspace_registry.save_save_directory(resolved)
        return self.get_save_directory()

    def detect_update_save(self, career_id: int | None = None, branch_id: int | None = None) -> dict[str, Any]:
        """Scan save directory and evaluate candidates against active career fingerprint."""
        from .save_scanner import evaluate_update_candidates
        active_scope = self.workspace_registry.load_active_scope()
        if career_id is None and active_scope:
            career_id, branch_id = active_scope

        save_dir = self.workspace_registry.load_save_directory()
        careers_info = self.list_careers()
        known = careers_info["careers"]

        active_fingerprint = None
        active_career_label = None
        active_club_id = None
        active_slot = None
        if career_id is not None:
            with closing(self._readonly_history()) as conn:
                c_row = conn.execute("SELECT * FROM careers WHERE career_id = ?", (career_id,)).fetchone()
                if c_row:
                    active_career_label = c_row["label"]
                    c_keys = set(c_row.keys())
                    if "manager_id" in c_keys and c_row["manager_id"] is not None:
                        active_fingerprint = {
                            "manager_id": c_row["manager_id"],
                            "manager_head_id": c_row["manager_head_id"] if "manager_head_id" in c_keys else None,
                            "career_epoch": c_row["career_epoch"] if "career_epoch" in c_keys else None,
                            "manager_name": c_row["manager_name"] if "manager_name" in c_keys else None,
                        }
                if branch_id is not None:
                    from .mini_scope import confirmed_context
                    has_mini = conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='mini_updates'"
                    ).fetchone() is not None
                    fp_tuple = (
                        (
                            active_fingerprint["manager_id"],
                            active_fingerprint["manager_head_id"],
                            active_fingerprint["career_epoch"],
                            active_fingerprint["manager_name"],
                        )
                        if active_fingerprint is not None
                        else None
                    )
                    ctx = confirmed_context(conn, int(career_id), int(branch_id), fp_tuple, has_mini)
                    if ctx is not None:
                        active_slot, active_club_id = ctx

        result = evaluate_update_candidates(
            save_dir,
            active_fingerprint,
            known,
            active_club_id=active_club_id,
            active_slot=active_slot,
        )
        result["active_scope"] = {
            "career_id": career_id,
            "branch_id": branch_id,
            "label": active_career_label,
            "fingerprint": active_fingerprint,
            "club_id": active_club_id,
            "slot": active_slot,
        }
        result["save_directory"] = str(save_dir)
        return result

    def detect_mini_update(self, career_id: int | None = None, branch_id: int | None = None) -> dict[str, Any]:
        """Find a safe, newer Mini Update source without opening a file dialog.

        The Full Snapshot detector remains unchanged.  Mini detection reuses its
        settings-folder scanner and composite fingerprint matcher, then applies
        the read-only baseline/date/source-hash policy before the UI asks for a
        projection preview.
        """
        from .save_scanner import evaluate_mini_update_candidates

        if self.profile == "FC27_REFERENCE":
            return {
                "status": "REFERENCE_PROFILE_READ_ONLY",
                "message": "FC27 Reference is read-only until the FC27 save parser is verified.",
                "candidates": [],
            }

        active_scope = self.workspace_registry.load_active_scope()
        if career_id is None and active_scope:
            career_id, branch_id = active_scope
        if type(career_id) is not int or type(branch_id) is not int:
            return {"status": "REJECTED_WRONG_SCOPE", "message": "Choose a career and branch before previewing a Mini Update.", "candidates": []}

        with closing(self._readonly_history()) as connection:
            career = connection.execute("SELECT * FROM careers WHERE career_id=?", (career_id,)).fetchone()
            branch = connection.execute("SELECT * FROM branches WHERE branch_id=?", (branch_id,)).fetchone()
            if career is None or branch is None or int(branch["career_id"]) != career_id:
                return {"status": "REJECTED_WRONG_SCOPE", "message": "The selected career and branch do not form a valid scope.", "candidates": []}

            keys = ("manager_id", "manager_head_id", "career_epoch", "manager_name")
            def fingerprint(row):
                return tuple(row[key] if key in row.keys() else None for key in keys)

            career_fp = fingerprint(career)
            branch_fp = fingerprint(branch)
            def fingerprint_json_matches(row, expected):
                if "fingerprint_json" not in row.keys():
                    return False
                try:
                    recorded = json.loads(row["fingerprint_json"] or "{}")
                except (TypeError, ValueError, KeyError):
                    return False
                return tuple(recorded.get(key) for key in keys) == expected

            # If career fingerprint is empty (e.g. freshly created FC27 career), populate from latest snapshot header
            latest_snap_for_fp = connection.execute(
                "SELECT snapshot_path FROM snapshots WHERE career_id=? AND branch_id=? ORDER BY snapshot_id DESC LIMIT 1",
                (career_id, branch_id),
            ).fetchone()
            if latest_snap_for_fp and (career["manager_id"] is None or career_fp[0] is None):
                from .save_scanner import read_save_header
                hdr = read_save_header(Path(latest_snap_for_fp["snapshot_path"]))
                if hdr.manager_id is not None:
                    fp_dict = hdr.fingerprint_dict()
                    fp_str = json.dumps(fp_dict, sort_keys=True)
                    with closing(self._writable_history()) as wconn:
                        wconn.execute(
                            "UPDATE careers SET manager_id=?, manager_head_id=?, career_epoch=?, manager_name=?, fingerprint_json=? WHERE career_id=?",
                            (hdr.manager_id, hdr.manager_head_id, hdr.career_epoch, hdr.manager_name, fp_str, career_id),
                        )
                        wconn.execute(
                            "UPDATE branches SET manager_id=?, manager_head_id=?, career_epoch=?, manager_name=?, fingerprint_json=? WHERE career_id=? AND branch_id=?",
                            (hdr.manager_id, hdr.manager_head_id, hdr.career_epoch, hdr.manager_name, fp_str, career_id, branch_id),
                        )
                        wconn.commit()
                    career = connection.execute("SELECT * FROM careers WHERE career_id=?", (career_id,)).fetchone()
                    branch = connection.execute("SELECT * FROM branches WHERE branch_id=?", (branch_id,)).fetchone()
                    career_fp = fingerprint(career)
                    branch_fp = fingerprint(branch)

            # In FC 27, manager_head_id is not stored in container header and is None.
            # Essential fields for fingerprint identity are manager_id and manager_name.
            fp_mismatch = (
                career_fp != branch_fp
                or career_fp[0] is None  # manager_id must be present
                or not fingerprint_json_matches(career, career_fp)
                or not fingerprint_json_matches(branch, branch_fp)
            )
            if fp_mismatch:
                return {
                    "status": "MANUAL_REVIEW",
                    "message": "Career/branch composite fingerprint evidence is incomplete or inconsistent; Mini Update selection is blocked.",
                    "reason": "FINGERPRINT_EVIDENCE_MISMATCH",
                    "candidates": [],
                }
            active_fingerprint = dict(zip(keys, career_fp))
            latest = connection.execute(
                "SELECT snapshot_id, career_date, career_date_status, source_sha256 "
                "FROM snapshots WHERE career_id=? AND branch_id=? ORDER BY snapshot_id DESC LIMIT 1",
                (career_id, branch_id),
            ).fetchone()
            if latest is None:
                return {
                    "status": "MANUAL_REVIEW",
                    "message": "A full snapshot baseline is required before Mini Update preview.",
                    "reason": "NO_FULL_SNAPSHOT_BASELINE",
                    "candidates": [],
                }

            used_hashes = {str(row[0]) for row in connection.execute(
                "SELECT source_sha256 FROM snapshots WHERE career_id=? AND branch_id=? AND source_sha256 IS NOT NULL",
                (career_id, branch_id),
            ) if row[0]}
            last_mini = None
            table_exists = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='mini_updates'"
            ).fetchone()
            if table_exists:
                used_hashes.update(str(row[0]) for row in connection.execute(
                    "SELECT source_sha256 FROM mini_updates WHERE career_id=? AND branch_id=? AND source_sha256 IS NOT NULL",
                    (career_id, branch_id),
                ) if row[0])
                last_mini = connection.execute(
                    "SELECT mini_update_id, patch_date, patch_date_status, source_sha256 "
                    "FROM mini_updates WHERE career_id=? AND branch_id=? "
                    "ORDER BY CASE WHEN patch_date IS NULL THEN 1 ELSE 0 END, patch_date DESC, mini_update_id DESC LIMIT 1",
                    (career_id, branch_id),
                ).fetchone()

            baseline_date = latest["career_date"] if latest["career_date_status"] == "VERIFIED" else None
            if last_mini is not None and last_mini["patch_date_status"] == "VERIFIED" and last_mini["patch_date"]:
                if baseline_date is None or str(last_mini["patch_date"]) > str(baseline_date):
                    baseline_date = str(last_mini["patch_date"])

            result = evaluate_mini_update_candidates(
                self.workspace_registry.load_save_directory(),
                active_fingerprint,
                baseline_date,
                used_hashes,
                source_scope=lambda header, source_hash: check_source_scope(
                    connection, header, career_id, branch_id, source_hash,
                ),
            )
            result["active_scope"] = {
                "career_id": career_id,
                "branch_id": branch_id,
                "career_label": career["label"],
                "branch_label": branch["label"],
                "fingerprint": active_fingerprint,
                "status": "SCOPE_MATCHED",
            }
            result["baseline"] = {
                "snapshot_id": int(latest["snapshot_id"]),
                "career_date": latest["career_date"],
                "career_date_status": latest["career_date_status"],
                "source_sha256": latest["source_sha256"],
                "effective_date": baseline_date,
                "last_mini_update": dict(last_mini) if last_mini is not None else None,
            }
            result["selection_policy"] = {
                "date": "VERIFIED and newer than baseline",
                "scope": "career/branch match before ranking by date",
                "source": "unused source SHA-256",
                "ambiguous": "same newest date is never auto-selected",
            }
            return result

    def inspect_save(self, save_path: str) -> dict[str, Any]:
        """Return read-only preflight evidence for one explicitly selected save."""
        from .save_scanner import read_save_header
        target = Path(save_path).expanduser().resolve()
        if not target.is_file():
            raise ContainerError(f"Save file not found: {target}")
        header = read_save_header(target)
        if header.error:
            raise ContainerError(f"Could not read save header: {header.error}")
        return {"status": "PREFLIGHT", "candidate": header.to_dict()}

    def update_save(
        self,
        career_id: int | None = None,
        branch_id: int | None = None,
        save_path: str | None = None,
    ) -> dict[str, Any]:
        """Perform one-click atomic save update with validated calendar date."""
        from .save_scanner import read_save_header
        active_scope = self.workspace_registry.load_active_scope()
        if career_id is None and active_scope:
            career_id, branch_id = active_scope
        if career_id is None or branch_id is None:
            raise ContainerError("Choose a career and branch before updating the save.")

        if not save_path:
            detection = self.detect_update_save(career_id, branch_id)
            if detection.get("status") == "SINGLE_MATCH":
                candidate = detection["candidate"]
                save_path = candidate["path"]
            elif detection.get("status") == "FIRST_LINK_REQUIRED":
                raise ContainerError("First career linking required. Please select your save file explicitly.")
            elif detection.get("status") == "AMBIGUOUS_MATCHES":
                raise ContainerError("Multiple save files match this career date. Please choose one explicitly.")
            elif detection.get("status") == "DIFFERENT_CAREER_DETECTED":
                raise ContainerError(detection.get("message", "Newest save belongs to another career."))
            else:
                raise ContainerError(detection.get("message", "No matching save file found to update."))

        target = Path(save_path).expanduser().resolve()
        if not target.is_file():
            raise ContainerError(f"Save file not found: {target}")

        header = read_save_header(target)
        if header.error:
            raise ContainerError(f"Could not read save header: {header.error}")

        if header.calendar_date_status != "VERIFIED" or not header.valid_in_game_date:
            raise ContainerError(
                "DATE_UNAVAILABLE: Save preview is available, but its current in-game date "
                "could not be verified. No snapshot or database rows were created."
            )

        # Use only the independently verified in-game calendar date.
        career_date = header.valid_in_game_date

        # Execute standard atomic snapshot import and diff pipeline
        import_result = self.import_save(
            target,
            career_date=career_date,
            resolve_game_data=True,
            career_id=career_id,
            branch_id=branch_id,
        )
        import_result["save_header"] = header.to_dict()
        return import_result


    def create_career(self, label: str) -> dict[str, Any]:
        """Create a new career with an automatic 'main' branch."""
        from datetime import datetime, timezone
        with closing(self._writable_history()) as conn:
            now = datetime.now(timezone.utc).isoformat()
            cursor = conn.execute(
                "INSERT INTO careers(label, created_at) VALUES (?, ?)",
                (label, now),
            )
            career_id = int(cursor.lastrowid)
            branch_cursor = conn.execute(
                "INSERT INTO branches(career_id, label, created_at) VALUES (?, 'main', ?)",
                (career_id, now),
            )
            branch_id = int(branch_cursor.lastrowid)
            conn.commit()
            self.workspace_registry.save_active_scope(career_id, branch_id)
            self._reset_runtime_caches()
            return {
                "career_id": career_id,
                "branch_id": branch_id,
                "label": label,
                "branch_label": "main",
            }

    def delete_career(self, career_id: int, branch_id: int) -> dict[str, Any]:
        """Remove one career branch (and the career when it was the last branch).

        Only Scoutlas history rows and Scoutlas-owned snapshot copies are removed.
        Original EA save files are never touched.
        """
        removed_files = 0
        with closing(self._writable_history()) as conn:
            conn.execute("PRAGMA foreign_keys = OFF")
            branch = conn.execute(
                "SELECT branch_id FROM branches WHERE career_id = ? AND branch_id = ?",
                (career_id, branch_id),
            ).fetchone()
            if not branch:
                raise ContainerError(f"Career {career_id} / branch {branch_id} does not exist")
            snap_rows = conn.execute(
                "SELECT snapshot_id, snapshot_path FROM snapshots WHERE career_id = ? AND branch_id = ?",
                (career_id, branch_id),
            ).fetchall()
            snap_ids = [int(r[0]) for r in snap_rows]
            tables = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()]
            copies = [r[1] for r in snap_rows]
            if "mini_updates" in tables:
                copies += [r[0] for r in conn.execute(
                    "SELECT source_path FROM mini_updates WHERE career_id = ? AND branch_id = ?",
                    (career_id, branch_id)).fetchall()]
            cols = {t: {c[1] for c in conn.execute(f'PRAGMA table_info("{t}")').fetchall()} for t in tables}
            try:
                conn.execute("BEGIN")
                for t in tables:
                    if t in ("snapshots", "branches", "careers"):
                        continue
                    c = cols[t]
                    if "career_id" in c and "branch_id" in c:
                        conn.execute(f'DELETE FROM "{t}" WHERE career_id = ? AND branch_id = ?', (career_id, branch_id))
                    if "snapshot_id" in c and snap_ids:
                        for i in range(0, len(snap_ids), 500):
                            chunk = snap_ids[i:i + 500]
                            conn.execute(
                                f'DELETE FROM "{t}" WHERE snapshot_id IN ({",".join("?" for _ in chunk)})', chunk)
                conn.execute("DELETE FROM snapshots WHERE career_id = ? AND branch_id = ?", (career_id, branch_id))
                conn.execute("DELETE FROM branches WHERE career_id = ? AND branch_id = ?", (career_id, branch_id))
                left = conn.execute("SELECT COUNT(*) FROM branches WHERE career_id = ?", (career_id,)).fetchone()[0]
                career_removed = left == 0
                if career_removed:
                    for t in tables:
                        if t in ("snapshots", "branches", "careers"):
                            continue
                        if "career_id" in cols[t]:
                            conn.execute(f'DELETE FROM "{t}" WHERE career_id = ?', (career_id,))
                    conn.execute("DELETE FROM careers WHERE career_id = ?", (career_id,))
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            for path_value in {value for value in copies if value}:
                removed_files += storage.discard_unreferenced_copy(conn, self.workspace, path_value)
        active = self.workspace_registry.load_active_scope()
        if active and active[0] == career_id and (active[1] == branch_id or career_removed):
            self.workspace_registry.save_active_scope(None, None)
        self._reset_runtime_caches()
        return {"status": "deleted", "career_id": career_id, "branch_id": branch_id,
                "career_removed": career_removed, "snapshots_removed": len(snap_ids),
                "files_removed": removed_files}

    def create_branch(self, career_id: int, label: str) -> dict[str, Any]:
        """Create a new branch under an existing career."""
        from datetime import datetime, timezone
        with closing(self._writable_history()) as conn:
            career = conn.execute(
                "SELECT career_id FROM careers WHERE career_id = ?",
                (career_id,),
            ).fetchone()
            if not career:
                raise ContainerError(f"Career {career_id} does not exist")
            now = datetime.now(timezone.utc).isoformat()
            cursor = conn.execute(
                "INSERT INTO branches(career_id, label, created_at) VALUES (?, ?, ?)",
                (career_id, label, now),
            )
            branch_id = int(cursor.lastrowid)
            conn.commit()
            self._reset_runtime_caches()
            return {
                "branch_id": branch_id,
                "career_id": career_id,
                "label": label,
            }

    _WATCHLIST_DDL = (
        "CREATE TABLE IF NOT EXISTS watchlist_items ("
        "career_id INTEGER NOT NULL, branch_id INTEGER NOT NULL, player_id INTEGER NOT NULL, "
        "item_json TEXT NOT NULL, added_at TEXT NOT NULL, PRIMARY KEY (career_id, branch_id, player_id))"
    )

    def watchlist_list(self, career_id: int, branch_id: int) -> dict[str, Any]:
        """Watchlist entries of one career branch, newest first. Stored in the workspace DB, not in the browser."""
        with closing(self._writable_history()) as conn:
            conn.execute(self._WATCHLIST_DDL)
            rows = conn.execute(
                "SELECT item_json FROM watchlist_items WHERE career_id = ? AND branch_id = ? ORDER BY added_at DESC, player_id",
                (career_id, branch_id)).fetchall()
            conn.commit()
        items = []
        for row in rows:
            try:
                items.append(json.loads(row[0]))
            except (TypeError, ValueError):
                continue
        return {"status": "ok", "items": items}

    def watchlist_change(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        career_id, branch_id = int(payload["career_id"]), int(payload["branch_id"])
        action = str(payload.get("action") or "")
        now = datetime.now(timezone.utc).isoformat()
        with closing(self._writable_history()) as conn:
            conn.execute(self._WATCHLIST_DDL)
            if action == "remove":
                conn.execute("DELETE FROM watchlist_items WHERE career_id = ? AND branch_id = ? AND player_id = ?",
                             (career_id, branch_id, int(payload["player_id"])))
            elif action in ("add", "add_many"):
                items = [payload["item"]] if action == "add" else list(payload.get("items") or [])[:100]
                for item in items:
                    pid = int(item["player_id"])
                    conn.execute(
                        "INSERT OR REPLACE INTO watchlist_items(career_id, branch_id, player_id, item_json, added_at) VALUES (?, ?, ?, ?, ?)",
                        (career_id, branch_id, pid, json.dumps(item, ensure_ascii=False), str(item.get("added_at") or now)))
            elif action == "update":
                pid = int(payload["player_id"])
                row = conn.execute(
                    "SELECT item_json, added_at FROM watchlist_items WHERE career_id = ? AND branch_id = ? AND player_id = ?",
                    (career_id, branch_id, pid),
                ).fetchone()
                if row is not None:
                    current = json.loads(row[0])
                    patch = payload.get("patch") or {}
                    if isinstance(patch, Mapping):
                        for key in ("note", "priority", "target_position"):
                            if key in patch:
                                val = patch[key]
                                current[key] = str(val).strip()[:280] if val is not None and str(val).strip() else None
                    conn.execute(
                        "UPDATE watchlist_items SET item_json = ? WHERE career_id = ? AND branch_id = ? AND player_id = ?",
                        (json.dumps(current, ensure_ascii=False), career_id, branch_id, pid),
                    )
            else:
                raise ValueError("action must be add, add_many, update or remove")
            conn.commit()
        return {"status": "saved"}

    _SAVED_VIEWS_DDL = (
        "CREATE TABLE IF NOT EXISTS saved_views ("
        "view_id TEXT NOT NULL, career_id INTEGER NOT NULL, branch_id INTEGER NOT NULL, "
        "scope_kind TEXT NOT NULL DEFAULT 'BRANCH', name TEXT NOT NULL, payload_json TEXT NOT NULL, "
        "updated_at TEXT NOT NULL, PRIMARY KEY (view_id, career_id, branch_id))"
    )

    _UI_PREFS_DDL = (
        "CREATE TABLE IF NOT EXISTS ui_preferences ("
        "pref_key TEXT PRIMARY KEY, value_json TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )

    def saved_views_list(self, career_id: int, branch_id: int) -> dict[str, Any]:
        """Return branch-scoped and global saved filter views stored in the workspace DB."""
        with closing(self._writable_history()) as conn:
            conn.execute(self._SAVED_VIEWS_DDL)
            rows = conn.execute(
                "SELECT view_id, career_id, branch_id, scope_kind, name, payload_json, updated_at "
                "FROM saved_views "
                "WHERE (career_id = ? AND branch_id = ?) OR (career_id = 0 AND branch_id = 0) "
                "ORDER BY updated_at DESC, name",
                (career_id, branch_id),
            ).fetchall()
            conn.commit()
        views = []
        for row in rows:
            try:
                data = json.loads(row[5])
                if isinstance(data, dict):
                    data["id"] = row[0]
                    data["name"] = row[4]
                    data["scope_kind"] = row[3]
                    data["updated_at"] = row[6]
                    views.append(data)
            except (TypeError, ValueError):
                continue
        return {"status": "ok", "views": views}

    def saved_views_change(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        career_id, branch_id = int(payload["career_id"]), int(payload["branch_id"])
        action = str(payload.get("action") or "")
        now = datetime.now(timezone.utc).isoformat()
        with closing(self._writable_history()) as conn:
            conn.execute(self._SAVED_VIEWS_DDL)
            if action == "delete":
                view_id = str(payload.get("view_id") or "").strip()
                if not view_id:
                    raise ValueError("view_id is required")
                conn.execute(
                    "DELETE FROM saved_views WHERE view_id = ? AND ((career_id = ? AND branch_id = ?) OR (career_id = 0 AND branch_id = 0))",
                    (view_id, career_id, branch_id),
                )
            elif action in ("save", "save_many"):
                entries = [payload["view"]] if action == "save" else list(payload.get("views") or [])[:40]
                for entry in entries:
                    if not isinstance(entry, Mapping):
                        continue
                    name = str(entry.get("name") or "").strip()[:60]
                    if not name:
                        continue
                    scope_kind = "GLOBAL" if str(entry.get("scope_kind") or "").upper() == "GLOBAL" else "BRANCH"
                    target_c = 0 if scope_kind == "GLOBAL" else career_id
                    target_b = 0 if scope_kind == "GLOBAL" else branch_id
                    view_id = str(entry.get("id") or f"v-{int(datetime.now(timezone.utc).timestamp() * 1000)}")[:64]
                    # Replace any existing view with same case-insensitive name in same scope
                    conn.execute(
                        "DELETE FROM saved_views WHERE career_id = ? AND branch_id = ? AND lower(name) = lower(?) AND view_id != ?",
                        (target_c, target_b, name, view_id),
                    )
                    stored = dict(entry)
                    stored["id"] = view_id
                    stored["name"] = name
                    stored["scope_kind"] = scope_kind
                    conn.execute(
                        "INSERT OR REPLACE INTO saved_views(view_id, career_id, branch_id, scope_kind, name, payload_json, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (view_id, target_c, target_b, scope_kind, name, json.dumps(stored, ensure_ascii=False), now),
                    )
            else:
                raise ValueError("action must be save, save_many or delete")
            conn.commit()
        return self.saved_views_list(career_id, branch_id)

    def ui_prefs_get(self, keys: list[str] | None = None) -> dict[str, Any]:
        with closing(self._writable_history()) as conn:
            conn.execute(self._UI_PREFS_DDL)
            if keys:
                placeholders = ",".join("?" for _ in keys)
                rows = conn.execute(
                    f"SELECT pref_key, value_json FROM ui_preferences WHERE pref_key IN ({placeholders})",
                    tuple(keys),
                ).fetchall()
            else:
                rows = conn.execute("SELECT pref_key, value_json FROM ui_preferences").fetchall()
            conn.commit()
        prefs: dict[str, Any] = {}
        for row in rows:
            try:
                prefs[row[0]] = json.loads(row[1])
            except (TypeError, ValueError):
                continue
        return {"status": "ok", "prefs": prefs}

    def ui_prefs_set(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        updates = payload.get("prefs")
        if not isinstance(updates, Mapping):
            key = str(payload.get("key") or "").strip()
            if not key:
                raise ValueError("prefs dict or key is required")
            updates = {key: payload.get("value")}
        now = datetime.now(timezone.utc).isoformat()
        with closing(self._writable_history()) as conn:
            conn.execute(self._UI_PREFS_DDL)
            for key, value in list(updates.items())[:30]:
                clean_key = str(key).strip()[:120]
                if not clean_key:
                    continue
                if value is None:
                    conn.execute("DELETE FROM ui_preferences WHERE pref_key = ?", (clean_key,))
                else:
                    conn.execute(
                        "INSERT OR REPLACE INTO ui_preferences(pref_key, value_json, updated_at) VALUES (?, ?, ?)",
                        (clean_key, json.dumps(value, ensure_ascii=False), now),
                    )
            conn.commit()
        return {"status": "saved"}

    def check_newer_save(self, career_id: int | None, branch_id: int | None) -> dict[str, Any]:
        """Lightweight read-only check for a newer matching save (never writes)."""
        if career_id is None or branch_id is None:
            return {"has_newer": False, "status": "NO_SCOPE"}
        try:
            detection = self.detect_mini_update(career_id=career_id, branch_id=branch_id)
        except Exception as error:
            return {"has_newer": False, "status": "UNAVAILABLE", "message": str(error)}
        status = detection.get("status")
        candidates: list[dict[str, Any]] = []
        if status == "SINGLE_MATCH" and isinstance(detection.get("candidate"), dict):
            candidates = [detection["candidate"]]
        elif status == "AMBIGUOUS_MATCHES" and isinstance(detection.get("candidates"), list):
            candidates = [c for c in detection["candidates"] if isinstance(c, dict)]
        if not candidates:
            return {"has_newer": False, "status": status or "UP_TO_DATE"}

        # Guard against false-positive banner when two separate careers share a manager fingerprint
        # (e.g., Hull City vs Create Club Team where only one is imported in this DB): require club match
        # when both baseline and candidate expose a verified club ID.
        baseline_club_id = None
        baseline_club_name = None
        try:
            with closing(self._readonly_history()) as conn:
                snap = conn.execute(
                    "SELECT snapshot_path FROM snapshots WHERE career_id=? AND branch_id=? ORDER BY snapshot_id DESC LIMIT 1",
                    (career_id, branch_id),
                ).fetchone()
                if snap and snap[0]:
                    from .save_scanner import read_save_header
                    base_hdr = read_save_header(Path(snap[0]))
                    baseline_club_id = base_hdr.current_club_id
                    baseline_club_name = base_hdr.current_club
        except Exception:
            baseline_club_id = None
            baseline_club_name = None

        matched = []
        for c in candidates:
            if not c.get("path"):
                continue
            cand_id = c.get("current_club_id")
            cand_name = c.get("current_club")
            if baseline_club_id is not None and cand_id is not None and cand_id != baseline_club_id:
                continue
            if baseline_club_name and cand_name and str(cand_name).strip().lower() != str(baseline_club_name).strip().lower():
                continue
            matched.append(c)
        if not matched:
            return {"has_newer": False, "status": "DIFFERENT_CLUB_FILTERED"}
        first = matched[0]
        return {
            "has_newer": True,
            "status": "SINGLE_MATCH" if len(matched) == 1 else "AMBIGUOUS_MATCHES",
            "count": len(matched),
            "candidate": {
                "path": first.get("path"),
                "filename": first.get("filename"),
                "save_slot_number": first.get("save_slot_number"),
                "valid_in_game_date": first.get("valid_in_game_date"),
                "current_club": first.get("current_club"),
            },
        }

    def set_scope(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Persist a user-selected scope atomically on a career branch."""

        requested = _normalise_scope(payload.get("gender_scope") or payload.get("scope"))
        if requested not in USER_SCOPE_VALUES and requested != "UNKNOWN":
            raise ValueError("gender_scope must be MEN, WOMEN, ALL_GENDERS or UNKNOWN")
        source = "USER_SELECTED" if requested in USER_SCOPE_VALUES else "UNKNOWN"
        status = "USER_SELECTED" if requested in USER_SCOPE_VALUES else "UNKNOWN"
        competition = _normalise_scope(payload.get("competition_scope") or requested)
        if requested == "UNKNOWN":
            competition = "UNKNOWN"

        snapshot_id = int(payload["snapshot_id"]) if payload.get("snapshot_id") is not None else None
        career_id = int(payload["career_id"]) if payload.get("career_id") is not None else None
        branch_id = int(payload["branch_id"]) if payload.get("branch_id") is not None else None
        with closing(self._writable_history()) as conn:
            if (career_id is None) != (branch_id is None):
                raise ContainerError("career_id and branch_id must be provided together")
            if snapshot_id is not None and career_id is None:
                snap = conn.execute("SELECT career_id, branch_id FROM snapshots WHERE snapshot_id = ?", (snapshot_id,)).fetchone()
                if not snap:
                    raise ContainerError(f"Snapshot {snapshot_id} does not exist")
                career_id, branch_id = snap["career_id"], snap["branch_id"]
            elif snapshot_id is not None:
                snap = conn.execute("SELECT career_id, branch_id FROM snapshots WHERE snapshot_id = ?", (snapshot_id,)).fetchone()
                if not snap:
                    raise ContainerError(f"Snapshot {snapshot_id} does not exist")
                if snap["career_id"] is not None and (snap["career_id"], snap["branch_id"]) != (career_id, branch_id):
                    raise ContainerError("Snapshot is assigned to a different career branch")
            if career_id is None:
                raise ContainerError("Assign the snapshot to a career and branch before setting its scope")
            else:
                valid = conn.execute("SELECT 1 FROM branches WHERE branch_id = ? AND career_id = ?", (branch_id, career_id)).fetchone()
                if not valid:
                    raise ContainerError(f"Branch {branch_id} does not belong to career {career_id}")
            conn.execute("UPDATE careers SET gender_scope = ?, scope_source = ?, scope_status = ?, competition_scope = ? WHERE career_id = ?", (requested, source, status, competition, career_id))
            conn.execute("UPDATE branches SET gender_scope = ?, scope_source = ?, scope_status = ?, competition_scope = ? WHERE branch_id = ? AND career_id = ?", (requested, source, status, competition, branch_id, career_id))
            conn.commit()
            row = conn.execute("SELECT * FROM branches WHERE branch_id = ?", (branch_id,)).fetchone()
            return {"status": "saved", "scope": _scope_metadata(row)}


class Handler(BaseHTTPRequestHandler):
    store: Store
    # Per-process secret. The UI receives it inside index.html (same origin only) and sends it with every /api call.
    # Other web pages can neither read index.html nor attach a custom header without a preflight this server never grants.
    session_token: str = secrets.token_urlsafe(32)
    server_version = "Scoutlas"
    sys_version = ""

    def _allowed_hosts(self) -> set[str]:
        host, port = self.server.server_address[:2]
        names = {"127.0.0.1", "localhost", "[::1]"}
        if str(host) not in ("0.0.0.0", "::", ""):
            names.add(str(host).lower())
        return {f"{name}:{port}" for name in names}

    def _token_required(self) -> bool:
        # Developer-only escape hatch for the Vite dev proxy. Never honoured by the frozen build.
        return getattr(sys, "frozen", False) or os.environ.get("SCOUTLAS_INSECURE_DEV") != "1"

    def _guard(self, path: str, *, mutating: bool) -> bool:
        """Reject anything that is not our own UI talking to us. Returns False after sending the 403."""
        hosts = self._allowed_hosts()
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in hosts:
            self._send({"error": "forbidden", "message": "Unexpected Host header."}, 403)
            return False
        if (self.headers.get("Sec-Fetch-Site") or "").strip().lower() not in _ALLOWED_FETCH_SITES:
            self._send({"error": "forbidden", "message": "Cross-site requests are not accepted."}, 403)
            return False
        origin = (self.headers.get("Origin") or "").strip().lower()
        if origin and origin not in {f"http://{h}" for h in hosts}:
            self._send({"error": "forbidden", "message": "Unexpected Origin."}, 403)
            return False
        if path.startswith("/api/") and self._token_required():
            if path.startswith("/api/assets/") and not mutating:
                return True                      # <img> cannot send headers; Host/Sec-Fetch checks above still apply
            supplied = (self.headers.get(SESSION_TOKEN_HEADER) or "").encode("utf-8")
            if not hmac.compare_digest(supplied, self.session_token.encode("utf-8")):
                self._send({"error": "forbidden", "message": "Missing or invalid session token."}, 403)
                return False
        return True

    def _security_headers(self) -> None:
        for name, value in SECURITY_HEADERS:
            self.send_header(name, value)

    def _internal_error(self, error: BaseException) -> None:
        _api_log.error("api_unhandled route=%s error_type=%s", urlparse(self.path).path, type(error).__name__)
        self._send({"error": "internal_error", "message": "The request failed unexpectedly."}, 500)

    def _method_not_allowed(self) -> None:
        self._send({"error": "method_not_allowed", "message": "This method is not supported."}, 405)

    do_OPTIONS = do_PUT = do_DELETE = do_PATCH = _method_not_allowed  # noqa: N815

    def _send(self, payload: dict[str, Any], status: int = 200, headers: Mapping[str, str] | None = None, cache_control: str = "no-store", serialized_kind: str | None = None) -> None:
        response_headers = dict(headers or {})
        accepts_gzip = "gzip" in self.headers.get("Accept-Encoding", "").lower()
        if serialized_kind:
            body, content_encoding = self.store.serialized_response(serialized_kind, payload, accepts_gzip)
            if content_encoding:
                response_headers["Content-Encoding"] = content_encoding
            response_headers["Vary"] = "Accept-Encoding"
        else:
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if not serialized_kind and len(body) > 1024 * 1024 and accepts_gzip:
            compressed = gzip.compress(body, compresslevel=6)
            if len(compressed) < len(body):
                body = compressed
                response_headers["Content-Encoding"] = "gzip"
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", cache_control)
            self.send_header("Content-Length", str(len(body)))
            for name, value in response_headers.items():
                self.send_header(name, value)
            self._security_headers()
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, OSError):
            pass

    def _send_binary(self, data: bytes, content_type: str = "image/png", status: int = 200, cache_control: str = "public, max-age=31536000, immutable") -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", cache_control)
            self.send_header("Content-Length", str(len(data)))
            self._security_headers()
            self.end_headers()
            self.wfile.write(data)
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, OSError):
            pass

    def _send_not_modified(self, etag: str) -> None:
        try:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "private, max-age=0, must-revalidate")
            self.send_header("Content-Length", "0")
            self._security_headers()
            self.end_headers()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, OSError):
            pass

    def do_GET(self) -> None:  # noqa: N802
        try:
            parsed = urlparse(self.path)
            if not self._guard(parsed.path, mutating=False):
                return
            if parsed.path.startswith("/api/assets/"):
                parts = parsed.path.strip("/").split("/")
                if len(parts) == 4 and parts[1] == "assets":
                    kind = parts[2]
                    filename = parts[3]
                    if kind in ("clubs", "leagues", "players") and filename.endswith(".png"):
                        try:
                            asset_id = int(filename[:-4])
                        except ValueError:
                            self._send({"error": "invalid_asset_id"}, 400)
                            return
                        data = self.store.get_asset(kind, asset_id)
                        if data is not None:
                            self._send_binary(data, "image/png")
                            return
                        else:
                            self._send({"error": "asset_not_found"}, 404, cache_control="private, max-age=300")
                            return
            if parsed.path == "/api/watchlist":
                parameters = parse_qs(parsed.query)
                try:
                    wl_career = int(parameters.get("career_id", [""])[0])
                    wl_branch = int(parameters.get("branch_id", [""])[0])
                except ValueError:
                    self._send({"error": "invalid_request", "message": "career_id and branch_id are required integers."}, 400)
                    return
                self._send(self.store.watchlist_list(wl_career, wl_branch), 200)
                return
            if parsed.path == "/api/saved-views":
                parameters = parse_qs(parsed.query)
                try:
                    sv_career = int(parameters.get("career_id", [""])[0])
                    sv_branch = int(parameters.get("branch_id", [""])[0])
                except ValueError:
                    self._send({"error": "invalid_request", "message": "career_id and branch_id are required integers."}, 400)
                    return
                self._send(self.store.saved_views_list(sv_career, sv_branch), 200)
                return
            if parsed.path == "/api/ui-prefs":
                parameters = parse_qs(parsed.query)
                raw_keys = parameters.get("keys", [""])[0]
                keys = [k.strip() for k in raw_keys.split(",") if k.strip()] if raw_keys else None
                self._send(self.store.ui_prefs_get(keys), 200)
                return
            if parsed.path == "/api/save/latest-check":
                parameters = parse_qs(parsed.query)
                try:
                    c_val = parameters.get("career_id", [None])[0]
                    b_val = parameters.get("branch_id", [None])[0]
                    c_id = int(c_val) if c_val not in (None, "") else None
                    b_id = int(b_val) if b_val not in (None, "") else None
                except ValueError:
                    self._send({"error": "invalid_request", "message": "career_id and branch_id must be integers."}, 400)
                    return
                self._send(self.store.check_newer_save(c_id, b_id), 200)
                return
            if parsed.path == "/api/bootstrap":
                parameters = parse_qs(parsed.query)
                try:
                    career_value = parameters.get("career_id", [None])[0]
                    branch_value = parameters.get("branch_id", [None])[0]
                    career_id = int(career_value) if career_value not in (None, "") else None
                    branch_id = int(branch_value) if branch_value not in (None, "") else None
                except ValueError:
                    self._send({"error": "invalid_request", "message": "career_id and branch_id must be integers."}, 400)
                    return
                payload = self.store.bootstrap(career_id=career_id, branch_id=branch_id)
                etag = self.store.bootstrap_etag(payload)
                if self.headers.get("If-None-Match", "").strip() == etag:
                    self._send_not_modified(etag)
                else:
                    self._send(payload, headers={"ETag": etag}, cache_control="private, max-age=0, must-revalidate", serialized_kind="bootstrap")
            elif parsed.path == "/api/runtime":
                self._send({
                    "status": "ready",
                    "profile": self.store.profile,
                    "reference_scope": self.store.profile == "FC27_REFERENCE",
                    "bootstrap_contract_version": BOOTSTRAP_CONTRACT_VERSION,
                    "player_catalog_version": PLAYER_CATALOG_VERSION,
                    "player_catalog_fingerprint": PLAYER_CATALOG_FINGERPRINT,
                    "player_catalog_endpoint": "/api/player-catalog",
                    "workspace": self.store.workspace_info(),
                }, cache_control="no-store")
            elif parsed.path == "/api/player-catalog":
                payload = self.store.player_catalog()
                etag = self.store.catalog_etag(payload)
                if self.headers.get("If-None-Match", "").strip() == etag:
                    self._send_not_modified(etag)
                else:
                    self._send(payload, headers={"ETag": etag}, cache_control="private, max-age=0, must-revalidate", serialized_kind="catalog")
            elif parsed.path == "/api/rating-history":
                parameters = parse_qs(parsed.query, keep_blank_values=True)
                try:
                    ids = [int(x) for x in parameters.get("ids", [""])[0].split(",") if x.strip()]
                    career_id = int(parameters["career_id"][0])
                    branch_id = int(parameters["branch_id"][0])
                except (KeyError, ValueError, IndexError):
                    self._send({"error": "invalid_request", "message": "ids, career_id and branch_id are required integers."}, 400)
                    return
                self._send(self.store.player_rating_history(ids, career_id, branch_id))
            elif parsed.path == "/api/my-team/match-usage":
                parameters = parse_qs(parsed.query, keep_blank_values=True)
                try:
                    c_val = parameters.get("career_id", [None])[0]
                    b_val = parameters.get("branch_id", [None])[0]
                    s_val = parameters.get("snapshot_id", [None])[0]
                    c_id = int(c_val) if c_val not in (None, "") else None
                    b_id = int(b_val) if b_val not in (None, "") else None
                    s_id = int(s_val) if s_val not in (None, "") else None
                except ValueError:
                    self._send({"error": "invalid_request", "message": "career_id, branch_id and snapshot_id must be integers."}, 400)
                    return
                self._send(self.store.my_team_match_usage(career_id=c_id, branch_id=b_id, snapshot_id=s_id))
            elif parsed.path.startswith("/api/player/"):
                parts = parsed.path.strip("/").split("/")
                try:
                    player_id = int(parts[2])
                except (IndexError, ValueError):
                    self._send({"error": "invalid_request", "message": "player_id must be an integer."}, 400)
                    return
                parameters = parse_qs(parsed.query, keep_blank_values=True)
                occurrence_key = parameters.get("occurrence_key", [None])[0]
                try:
                    context = {
                        key: int(parameters[key][0]) if key in parameters else None
                        for key in ("career_id", "branch_id", "snapshot_id")
                    }
                except ValueError:
                    self._send({"error": "invalid_request", "message": "Player context IDs must be integers."}, 400)
                    return
                if any(value is not None for value in context.values()) and any(value is None for value in context.values()):
                    self._send({"error": "invalid_request", "message": "career_id, branch_id and snapshot_id must be provided together."}, 400)
                    return
                self._send(self.store.player_profile(player_id, occurrence_key, **context))
            elif parsed.path == "/api/diff":
                parameters = parse_qs(parsed.query)
                try:
                    baseline_id = int(parameters.get("baseline", [""])[0])
                    target_id = int(parameters.get("target", [""])[0])
                except ValueError:
                    self._send({"error": "invalid_request", "message": "baseline and target must be snapshot IDs."}, 400)
                    return
                self._send(self.store.diff_snapshots(baseline_id, target_id))
            elif parsed.path.startswith("/api/snapshot/") and parsed.path.endswith("/diff"):
                parts = parsed.path.strip("/").split("/")
                try:
                    snapshot_id = int(parts[2])
                except (IndexError, ValueError):
                    self._send({"error": "invalid_request", "message": "snapshot_id must be an integer."}, 400)
                    return
                parameters = parse_qs(parsed.query)
                try:
                    player_value = parameters.get("player_id", [None])[0]
                    player_id = int(player_value) if player_value not in (None, "") else None
                    baseline_value = parameters.get("baseline", [None])[0]
                    baseline_snapshot_id = int(baseline_value) if baseline_value not in (None, "") else None
                    offset = int(parameters.get("offset", ["0"])[0])
                    limit = int(parameters.get("limit", ["200"])[0])
                    kind = parameters.get("kind", ["ALL"])[0]
                except ValueError:
                    self._send({"error": "invalid_request", "message": "player_id, offset and limit must be integers."}, 400)
                    return
                self._send(self.store.snapshot_diff_page(
                    snapshot_id,
                    baseline_snapshot_id=baseline_snapshot_id,
                    player_id=player_id,
                    offset=offset,
                    limit=limit,
                    kind=kind,
                ))
            elif parsed.path == "/api/health":
                self._send(self.store.bootstrap()["meta"])
            elif parsed.path == "/api/search":
                parameters = parse_qs(parsed.query)
                query = parameters.get("q", [""])[0]
                if len(query) > 200:
                    self._send({"error": "invalid_query", "message": "Search query is too long."}, 400)
                    return
                requested_limit = int(parameters.get("limit", ["20"])[0])
                limit = min(max(requested_limit, 1), 25_000)
                self._send(self.store.search(query, limit))
            elif parsed.path == "/api/careers":
                self._send(self.store.list_careers())
            elif parsed.path == "/api/save/list":
                self._send(self.store.list_save_files())
            elif parsed.path == "/api/save/detect":
                parameters = parse_qs(parsed.query)
                c_val = parameters.get("career_id", [None])[0]
                b_val = parameters.get("branch_id", [None])[0]
                c_id = int(c_val) if c_val not in (None, "") else None
                b_id = int(b_val) if b_val not in (None, "") else None
                self._send(self.store.detect_update_save(career_id=c_id, branch_id=b_id))
            elif parsed.path == "/api/save/mini-detect":
                parameters = parse_qs(parsed.query)
                c_val = parameters.get("career_id", [None])[0]
                b_val = parameters.get("branch_id", [None])[0]
                c_id = int(c_val) if c_val not in (None, "") else None
                b_id = int(b_val) if b_val not in (None, "") else None
                self._send(self.store.detect_mini_update(career_id=c_id, branch_id=b_id))
            elif parsed.path == "/api/save/directory":
                self._send(self.store.get_save_directory())
            elif parsed.path == "/api/import/status":
                parameters = parse_qs(parsed.query)
                job_id = parameters.get("job_id", [""])[0].strip()
                if not job_id:
                    self._send({"error": "invalid_request", "message": "Import job id is required."}, 400)
                    return
                self._send(self.store.import_job_status(job_id))
            elif parsed.path == "/api/names":
                self._send(self.store.name_source())
            elif parsed.path == "/api/regen-baseline":
                self._send(self.store.regen_baseline())
            elif parsed.path == "/api/storage":
                self._send(self.store.storage_info())
            elif parsed.path == "/api/workspace":
                self._send(self.store.workspace_info())
            elif parsed.path.startswith("/api/"):
                # Never let an unknown API route fall through to the SPA
                # fallback.  A missing contract must be visible as an API
                # error, not as a misleading HTML document.
                self._send({"error": "not_found", "message": "Unknown Scoutlas API route."}, 404)
            else:
                self._serve_static(parsed.path)
        except FileNotFoundError as error:
            self._send({"error": "history_unavailable", "message": str(error)}, 404)
        except ContainerError as error:
            self._send({"error": "comparison_not_allowed", "message": str(error)}, 422)
        except (OSError, sqlite3.Error, ValueError) as error:
            self._send({"error": "api_error", "message": str(error)}, 500)
        except Exception as error:  # noqa: BLE001 - last resort: always answer the client
            self._internal_error(error)

    def do_POST(self) -> None:  # noqa: N802
        try:
            parsed_path = urlparse(self.path).path
            if not self._guard(parsed_path, mutating=True):
                return
            if parsed_path == "/api/select-file":
                self._send(self._select_file())
                return
            if parsed_path == "/api/names/choose-game" and not getattr(self.store, "read_only", False):
                picked = self._select_file("Choose FC27.exe in your EA SPORTS FC 27 folder", "EA SPORTS FC 27\0FC27*.exe\0\0")
                if picked["status"] == "selected":
                    picked = {"status": "selected", "names": self.store.set_game_folder(str(Path(picked["path"]).parent))}
                self._send(picked)
                return
            if parsed_path == "/api/shutdown":
                # The packaged runtime binds to loopback. Keep this endpoint
                # local even if a developer intentionally exposes another
                # host for diagnostics.
                if self.client_address[0] not in {"127.0.0.1", "::1"}:
                    self._send({"error": "forbidden", "message": "Shutdown is local-only."}, 403)
                    return
                self._send({"status": "shutting_down"})
                # ``serve_forever`` must be stopped from a worker thread; a
                # direct call here would wait on itself in the HTTP handler.
                threading.Thread(
                    target=self.server.shutdown,
                    name="scoutlas-shutdown",
                    daemon=True,
                ).start()
                return
            if getattr(self.store, 'read_only', False):
                self._send({'error': 'read_only_session', 'message': 'This session does not save changes.'}, 403)
                return
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 64 * 1024:
                self._send({"error": "invalid_request", "message": "Request body is missing or too large."}, 400)
                return
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                self._send({"error": "invalid_request", "message": "A JSON object is required."}, 400)
                return
            if "path" in payload:
                _reject_remote_path(payload.get("path"))
                _reject_oversized_save(payload.get("path"))
                _reject_fc26_save(payload.get("path"))

            if parsed_path == "/api/import":
                if payload.get("career_id") is None or payload.get("branch_id") is None:
                    self._send({"error": "assignment_required", "message": "Choose a career and branch before importing the save."}, 422)
                    return
                source = Path(str(payload.get("path", ""))).expanduser()
                if not source.is_file():
                    self._send({"error": "source_not_found", "message": "Selected save file was not found."}, 400)
                    return
                result = self.store.import_save(
                    source,
                    str(payload.get("career_date")) if payload.get("career_date") else None,
                    bool(payload.get("resolve_game_data", True)),
                    career_id=int(payload["career_id"]) if payload.get("career_id") is not None else None,
                    branch_id=int(payload["branch_id"]) if payload.get("branch_id") is not None else None,
                )
                self._send(
                    result,
                    200 if result.get("status") in {
                        "SNAPSHOT_CREATED", "SNAPSHOT_CREATED_WITH_WARNINGS"
                    } else 422,
                )
            elif parsed_path == "/api/import/start":
                if payload.get("career_id") is None or payload.get("branch_id") is None:
                    self._send({"error": "assignment_required", "message": "Choose a career and branch before importing the save."}, 422)
                    return
                source = Path(str(payload.get("path", ""))).expanduser()
                if not source.is_file():
                    self._send({"error": "source_not_found", "message": "Selected save file was not found."}, 400)
                    return
                result = self.store.start_import_job(
                    source,
                    career_date=str(payload.get("career_date")) if payload.get("career_date") else None,
                    resolve_game_data=bool(payload.get("resolve_game_data", True)),
                    career_id=int(payload["career_id"]),
                    branch_id=int(payload["branch_id"]),
                    without_names=payload.get("without_names") is True,
                )
                self._send(result, 202 if result.get("status") in {"ACCEPTED", "EXISTING_JOB"} else 422)
            elif parsed_path == "/api/save/inspect":
                save_path = str(payload.get("path", "")).strip()
                if not save_path:
                    self._send({"error": "invalid_request", "message": "Save path is required."}, 400)
                    return
                self._send(self.store.inspect_save(save_path), 200)
            elif parsed_path == "/api/save/mini-preview":
                c_val = payload.get("career_id")
                b_val = payload.get("branch_id")
                save_path = str(payload.get("path", "")).strip()
                if c_val is None or b_val is None or not save_path:
                    self._send({"error": "invalid_request", "message": "career_id, branch_id and save path are required."}, 400)
                    return
                self._send(self.store.mini_update_preview(
                    career_id=int(c_val), branch_id=int(b_val), save_path=save_path,
                    offset=int(payload.get("offset", 0)), limit=int(payload.get("limit", 100)),
                ), 200)
            elif parsed_path == "/api/save/mini-apply":
                c_val = payload.get("career_id")
                b_val = payload.get("branch_id")
                save_path = str(payload.get("path", "")).strip()
                if c_val is None or b_val is None or not save_path:
                    self._send({"error": "invalid_request", "message": "career_id, branch_id and save path are required."}, 400)
                    return
                result = self.store.mini_update_apply(
                    career_id=int(c_val),
                    branch_id=int(b_val),
                    save_path=save_path,
                    confirmation=str(payload.get("confirmation", "")).strip(),
                    expected_sha256=str(payload.get("expected_sha256", "")).strip() or None,
                    expected_patch_fingerprint=str(payload.get("expected_patch_fingerprint", "")).strip() or None,
                )
                status_code = 200 if result.get("action") in {"patch_applied", "unchanged_update", "no_relevant_changes"} else 422
                self._send(result, status_code)
            elif parsed_path == "/api/careers":
                label = str(payload.get("label", "")).strip()
                if not label:
                    self._send({"error": "invalid_request", "message": "Career label is required."}, 400)
                    return
                self._send(self.store.create_career(label), 201)
            elif parsed_path == "/api/careers/delete":
                if payload.get("career_id") is None or payload.get("branch_id") is None or str(payload.get("confirmation", "")) != "DELETE":
                    self._send({"error": "confirmation_required", "message": "Explicit delete confirmation is required."}, 400)
                    return
                self._send(self.store.delete_career(int(payload["career_id"]), int(payload["branch_id"])), 200)
            elif parsed_path == "/api/storage/cleanup":
                if str(payload.get("confirmation", "")) != "CLEAN":
                    self._send({"error": "confirmation_required", "message": "Explicit cleanup confirmation is required."}, 400)
                    return
                self._send(self.store.storage_cleanup(), 200)
            elif parsed_path == "/api/branches":
                career_id_val = payload.get("career_id")
                label = str(payload.get("label", "")).strip()
                if career_id_val is None or not label:
                    self._send({"error": "invalid_request", "message": "career_id and label are required."}, 400)
                    return
                self._send(self.store.create_branch(int(career_id_val), label), 201)
            elif parsed_path == "/api/scope":
                self._send(self.store.set_scope(payload), 200)
            elif parsed_path == "/api/watchlist":
                if payload.get("career_id") is None or payload.get("branch_id") is None:
                    self._send({"error": "invalid_request", "message": "career_id and branch_id are required."}, 400)
                    return
                self._send(self.store.watchlist_change(payload), 200)
            elif parsed_path == "/api/saved-views":
                if payload.get("career_id") is None or payload.get("branch_id") is None:
                    self._send({"error": "invalid_request", "message": "career_id and branch_id are required."}, 400)
                    return
                self._send(self.store.saved_views_change(payload), 200)
            elif parsed_path == "/api/ui-prefs":
                self._send(self.store.ui_prefs_set(payload), 200)
            elif parsed_path == "/api/workspace/activate":
                if payload.get("career_id") is None or payload.get("branch_id") is None:
                    self._send({"error": "invalid_request", "message": "career_id and branch_id are required."}, 400)
                    return
                self._send(self.store.activate_workspace(
                    int(payload["career_id"]), int(payload["branch_id"])
                ), 200)
            elif parsed_path == "/api/workspace/restore":
                database_id = str(payload.get("database_id", "")).strip()
                confirmation = str(payload.get("confirmation", "")).strip()
                if not database_id or confirmation != RESTORE_CONFIRMATION:
                    self._send({"error": "confirmation_required", "message": "Explicit database restore confirmation is required."}, 400)
                    return
                self._send(self.store.restore_workspace(database_id, confirmation), 200)
            elif parsed_path == "/api/save/update":
                c_val = payload.get("career_id")
                b_val = payload.get("branch_id")
                c_id = int(c_val) if c_val is not None else None
                b_id = int(b_val) if b_val is not None else None
                save_path = str(payload["path"]).strip() if payload.get("path") else None
                result = self.store.update_save(career_id=c_id, branch_id=b_id, save_path=save_path)
                self._send(result, 200 if result.get("status") in ("ready", "snapshot_created", "unchanged_snapshot") else 422)
            elif parsed_path == "/api/save/directory":
                path = str(payload.get("path", "")).strip()
                if not path:
                    self._send({"error": "invalid_request", "message": "Save directory path is required."}, 400)
                    return
                self._send(self.store.set_save_directory(path), 200)
            else:
                self._send({"error": "not_found", "message": "Unknown Scoutlas API route."}, 404)
        except (OSError, ValueError, json.JSONDecodeError, ContainerError) as error:
            self._send({"error": "request_failed", "message": storage.error_text(error)}, 422)
        except sqlite3.Error as error:
            if not storage.is_disk_full(error):
                self._internal_error(error)
                return
            self._send({"error": "disk_full", "message": storage.DISK_FULL_MESSAGE}, 507)
        except Exception as error:  # noqa: BLE001 - last resort: always answer the client
            self._internal_error(error)

    def _select_file(self, title: str = "Select an FC 27 career save",
                     file_filter: str = "Career Save Files\0*\0All Files (*.*)\0*.*\0\0") -> dict[str, Any]:
        path = ""
        try:
            import sys
            if sys.platform == "win32":
                try:
                    import ctypes
                    from ctypes import wintypes

                    class OPENFILENAMEW(ctypes.Structure):
                        _fields_ = [
                            ("lStructSize", wintypes.DWORD),
                            ("hwndOwner", wintypes.HWND),
                            ("hInstance", wintypes.HINSTANCE),
                            ("lpstrFilter", wintypes.LPCWSTR),
                            ("lpstrCustomFilter", wintypes.LPWSTR),
                            ("nMaxCustFilter", wintypes.DWORD),
                            ("nFilterIndex", wintypes.DWORD),
                            ("lpstrFile", wintypes.LPWSTR),
                            ("nMaxFile", wintypes.DWORD),
                            ("lpstrFileTitle", wintypes.LPWSTR),
                            ("nMaxFileTitle", wintypes.DWORD),
                            ("lpstrInitialDir", wintypes.LPCWSTR),
                            ("lpstrTitle", wintypes.LPCWSTR),
                            ("Flags", wintypes.DWORD),
                            ("nFileOffset", wintypes.WORD),
                            ("nFileExtension", wintypes.WORD),
                            ("lpstrDefExt", wintypes.LPCWSTR),
                            ("lCustData", wintypes.LPARAM),
                            ("lpfnHook", wintypes.LPVOID),
                            ("lpTemplateName", wintypes.LPCWSTR),
                            ("pvReserved", wintypes.LPVOID),
                            ("dwReserved", wintypes.DWORD),
                            ("FlagsEx", wintypes.DWORD),
                        ]

                    ctypes.windll.ole32.CoInitialize(None)
                    try:
                        ofn = OPENFILENAMEW()
                        ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
                        ofn.hwndOwner = ctypes.windll.user32.GetForegroundWindow()
                        ofn.lpstrFilter = file_filter
                        ofn.nFilterIndex = 1
                        buf = ctypes.create_unicode_buffer(2048)
                        ofn.lpstrFile = ctypes.cast(buf, wintypes.LPWSTR)
                        ofn.nMaxFile = 2048
                        ofn.lpstrTitle = title
                        ofn.Flags = 0x00001000 | 0x00000800 | 0x00080000 | 0x00000008
                        if ctypes.windll.comdlg32.GetOpenFileNameW(ctypes.byref(ofn)):
                            path = buf.value
                        else:
                            # 0 means user cancelled OR an error occurred
                            commdlg_err = ctypes.windll.comdlg32.CommDlgExtendedError()
                            if commdlg_err == 0:
                                return {"status": "cancelled", "path": None}
                    finally:
                        ctypes.windll.ole32.CoUninitialize()
                except Exception:
                    path = ""

                if not path:
                    import subprocess
                    ps_cmd = (
                        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
                        "Add-Type -AssemblyName System.Windows.Forms; "
                        "$f = New-Object System.Windows.Forms.OpenFileDialog; "
                        "$f.Title = '" + title.replace("'", "''") + "'; "
                        "$f.Filter = 'All files (*.*)|*.*'; "
                        "$top = New-Object System.Windows.Forms.Form; "
                        "$top.TopMost = $true; "
                        "$top.Visible = $false; "
                        "if ($f.ShowDialog($top) -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $f.FileName }"
                    )
                    powershell = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
                    result = subprocess.run(
                        [powershell, "-NoProfile", "-NonInteractive", "-STA", "-Command", ps_cmd],
                        capture_output=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=180,
                    )
                    path = result.stdout.strip()
            else:
                import tkinter as tk
                from tkinter import filedialog
                root = tk.Tk()
                root.withdraw()
                root.attributes("-topmost", True)
                path = filedialog.askopenfilename(
                    title="Select Career Save",
                    filetypes=(("Career save files", "*"), ("All files", "*.*")),
                )
                root.destroy()
        except Exception as error:
            return {"status": "dialog_unavailable", "message": str(error)}
        return {"status": "selected" if path else "cancelled", "path": path or None}

    def _serve_static(self, request_path: str) -> None:
        if self.store.static_dir is None:
            self._send({"error": "not_found"}, 404)
            return
        relative = request_path.lstrip("/") or "index.html"
        candidate = (self.store.static_dir / relative).resolve()
        if self.store.static_dir not in candidate.parents and candidate != self.store.static_dir:
            self._send({"error": "not_found"}, 404)
            return
        if not candidate.is_file():
            candidate = self.store.static_dir / "index.html"
        if not candidate.is_file():
            self._send({"error": "static_ui_missing"}, 404)
            return
        body = candidate.read_bytes()
        is_index = candidate.name == "index.html"
        if is_index:
            marker = f'<meta name="scoutlas-session" content="{self.session_token}">'.encode("ascii")
            body = body.replace(b"<head>", b"<head>" + marker, 1) if b"<head>" in body else marker + body
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(str(candidate))[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        if is_index:
            self.send_header("Cache-Control", "no-store")
        self._security_headers()
        self.end_headers()
        self.wfile.write(body)

    def handle_one_request(self) -> None:
        try:
            super().handle_one_request()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, OSError):
            self.close_connection = True

    def log_message(self, format: str, *args: Any) -> None:
        return


class ScoutlasServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        import sys
        exc_type, _, _ = sys.exc_info()
        if exc_type in (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, TimeoutError):
            return
        super().handle_error(request, client_address)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Serve the read-only Scoutlas SQLite history to the UI")
    parser.add_argument("--history-db", type=Path, default=None)
    parser.add_argument("--workspace", type=Path, default=None)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--static-dir", type=Path, help="Optional Vite dist directory to serve from the same port")
    args = parser.parse_args(argv)
    workspace = (args.workspace or default_workspace()).expanduser().resolve()
    history_db = (args.history_db or (workspace / "db" / "history.sqlite")).expanduser().resolve()
    legacy_databases: list[Path] = []
    development_db = (Path.cwd() / ".scoutlas" / "db" / "history.sqlite").resolve()
    if workspace == default_workspace() and development_db != history_db:
        legacy_databases.append(development_db)
    Handler.store = Store(
        history_db, workspace, args.static_dir, legacy_databases=legacy_databases
    )
    Handler.store.warm_names()
    server = ScoutlasServer((args.host, args.port), Handler)
    print(f"Scoutlas API: http://{args.host}:{args.port}/api/bootstrap")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
