"""FC27 reader for Mini Update: two-tier projection from one hash-bound save copy.

Tier 1 (everyone): the six-field mini projection (team, league, loan, contract year ...).
Tier 2 (managed club only): the complete semantic player rows of the career owner's
senior squad and youth pool, so those players can be refreshed in full.

The original save is copied and hash-checked before and after parsing, exactly like
the FC26 path. Nothing is persisted here.
"""
from __future__ import annotations

import copy
import dataclasses
import hashlib
import threading
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from .container import snapshot_file
from .fc27_save import (LEGACY_YOUTH_POOL_TEAM_ID, build_fc27_save_report,
                        decode_fc27_save, fc27_managed_club_proof)
from .mini_projection import FieldState, project_players, state
from .mini_ratings import ratings_from_players
from .storage import read_shared
from .save_scanner import read_save_header

LOAN_SOURCE = "SAVE_DERIVED|BNRY loan record [w0, 1, 33488896, player_id, parent_team]"


@dataclass
class Fc27MiniSource:
    sha256: str
    header: Any
    players: dict[int, dict[str, FieldState]]
    diagnostics: list[dict]
    career_date: str | None
    managed_club_id: int | None
    managed_full: list[dict[str, Any]] = field(default_factory=list)
    managed_proof: dict[str, Any] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    ratings: dict[int, tuple] = field(default_factory=dict)   # player_id -> (OVR, POT) for every decoded player


# Preview and apply parse the very same save one after the other (each parse decodes ~22k players, ~15 s). The result is a
# pure function of the save's bytes, so the last one is kept and handed out as an independent copy.
_PARSE_CACHE: dict[str, "Fc27MiniSource"] = {}
_PARSE_LOCK = threading.Lock()


def _fresh_copy(parsed: "Fc27MiniSource") -> "Fc27MiniSource":
    return dataclasses.replace(
        parsed,
        header=copy.copy(parsed.header),
        players={pid: dict(fields) for pid, fields in parsed.players.items()},   # FieldState is frozen
        diagnostics=copy.deepcopy(parsed.diagnostics),
        managed_full=copy.deepcopy(parsed.managed_full),
        managed_proof=copy.deepcopy(parsed.managed_proof),
        counts=dict(parsed.counts), ratings=dict(parsed.ratings))


def clear_caches() -> None:
    with _PARSE_LOCK:
        _PARSE_CACHE.clear()


def _is_international(link: dict[str, Any]) -> bool:
    return str(link.get("league_name") or "").startswith("International")


def club_links_only(players):
    """National-team call-ups are not club membership: drop them before the mini projection.

    Measured on a real 19-day gap: 1,466 of 1,470 "team changes" were international links
    appearing or disappearing. A player whose only link is international keeps it.
    """
    result = []
    for player in players:
        links = player.get("links") or []
        club = [link for link in links if not _is_international(link)]
        if club and len(club) != len(links):
            player = {**player, "links": club}
        result.append(player)
    return result


def _loan_proofs(players: list[dict[str, Any]]) -> dict[int, FieldState]:
    proofs = {}
    for player in players:
        evidence = (player.get("field_evidence") or {}).get("loan_status")
        if isinstance(evidence, dict) and evidence.get("value") == "ON_LOAN" and evidence.get("status") == "VERIFIED":
            proofs[player["player_id"]] = state("ON_LOAN", "VERIFIED", [LOAN_SOURCE])
    return proofs


def _is_managed(player: dict[str, Any], club: int | None) -> bool:
    if club is None:
        return False
    for link in player.get("links", []):
        if link.get("team_id") in (club, LEGACY_YOUTH_POOL_TEAM_ID):
            return True
    return False


def forget_parsed() -> None:
    """Drop the last parsed save, for example after player names became available."""
    with _PARSE_LOCK:
        _PARSE_CACHE.clear()


def parse_fc27_mini(source_path: Path) -> Fc27MiniSource:
    source = Path(source_path).expanduser().resolve(strict=True)
    with TemporaryDirectory(prefix="scoutlas-fc27-mini-") as directory:
        snapshot = snapshot_file(source, Path(directory), durable=False)
        copied = Path(snapshot.snapshot_path)
        header = read_save_header(copied)
        if header.error:
            raise ValueError(f"SOURCE_HEADER_UNREADABLE:{header.error}")
        if header.game_version != "fc27":
            raise ValueError("NOT_AN_FC27_SAVE")
        with _PARSE_LOCK:
            cached = _PARSE_CACHE.get(snapshot.source_sha256)
        if cached is not None:
            if hashlib.sha256(read_shared(source)).hexdigest() != snapshot.source_sha256:
                raise ValueError("SOURCE_CHANGED_DURING_PROJECTION")
            return _fresh_copy(cached)
        report = build_fc27_save_report(snapshot)
        players = report["players"]
        club = report.get("managed_club_id")
        projected, duplicates = project_players(club_links_only(players), verified_save_links=True,
                                                loan_proofs=_loan_proofs(players))
        # The proof reads only player ids and team links, which the report already carries: no second full decode.
        proof = fc27_managed_club_proof(b"", {"managed_club_raw_id": club, "players": players}) if club is not None else {}
        if hashlib.sha256(read_shared(source)).hexdigest() != snapshot.source_sha256:
            raise ValueError("SOURCE_CHANGED_DURING_PROJECTION")
        managed = [p for p in players if _is_managed(p, club)]
        result = Fc27MiniSource(
            sha256=snapshot.source_sha256, header=header, players=projected, diagnostics=duplicates,
            career_date=report.get("career_date"), managed_club_id=club,
            managed_full=managed, managed_proof=proof,
            counts={"players": len(players), "projected": len(projected), "managed_full": len(managed)},
            ratings=ratings_from_players(players))
        if club is not None:
            from .managed_club import remember_fc27_proof
            remember_fc27_proof(snapshot.source_sha256, proof)
        with _PARSE_LOCK:
            _PARSE_CACHE.clear()
            _PARSE_CACHE[snapshot.source_sha256] = result
        return _fresh_copy(result)
