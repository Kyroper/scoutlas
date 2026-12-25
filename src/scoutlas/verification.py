from __future__ import annotations

import json
import os
import tempfile
from datetime import date
from pathlib import Path
from typing import Any, Callable

from .errors import ContainerError


VERIFIED_FIELDS: dict[str, str] = {
    "player_id": "CZUM.ykFq",
    "overall_rating": "CZUM.UERs + 1",
    "potential": "CZUM.mpuH + 1",
    "acceleration": "CZUM.SPge + 1",
    "sprint_speed": "CZUM.NrcP + 1",
    "strength": "CZUM.nmgT + 1",
    "stamina": "CZUM.XjDq + 1",
    "jumping": "CZUM.URGo + 1",
    "height_cm": "CZUM.ypBQ + 130",
    "weight_kg": "CZUM.sNZW + 30",
    "preferred_position_1": "CZUM.wZQU",
    "preferred_position_1_label": "position enum map",
    "preferred_position_2_label": "position enum map",
    "preferred_position_3_label": "position enum map",
    "preferred_position_4_label": "position enum map",
    "preferred_foot": "CZUM.MDvm enum",
    "birthdate_lilian_day": "CZUM.WVIU",
    "contract_year": "CZUM.qvmK",
    "first_name_id": "CZUM.tHlO",
    "last_name_id": "CZUM.QCfa",
    "common_name_id": "CZUM.Vqpv",
    "playstyle_count": "CZUM.juxV popcount",
    "has_playstyle_plus": "CZUM.OjQY mask != 0",
}
VERIFIED_FIELDS.update({
    "skill_moves": "CZUM.BAPc + 1", "weak_foot": "CZUM.aOBn + 1", "preferred_foot": "CZUM.MDvm enum",
    "weight_kg": "CZUM.sNZW + 30", "height_cm": "CZUM.ypBQ + 130", "contract_year": "CZUM.qvmK",
    "join_date_lilian_day": "CZUM.vTpl", "nationality_id": "CZUM.enmm",
    "preferred_position_2": "CZUM.NgVS - 1", "preferred_position_3": "CZUM.OblE - 1", "preferred_position_4": "CZUM.YnYz - 1",
    "preferred_position_1_label": "schemas/fc26_fields.json position_map",
    "preferred_position_2_label": "schemas/fc26_fields.json position_map",
    "preferred_position_3_label": "schemas/fc26_fields.json position_map",
    "preferred_position_4_label": "schemas/fc26_fields.json position_map",
    "acceleration": "CZUM.SPge + 1", "agility": "CZUM.RRQB + 1", "balance": "CZUM.onkY + 1",
    "jumping": "CZUM.URGo + 1", "strength": "CZUM.nmgT + 1", "stamina": "CZUM.XjDq + 1",
    "aggression": "CZUM.iTce + 1", "interceptions": "CZUM.wWzG + 1", "attacking_position": "CZUM.XsFD + 1",
    "reactions": "CZUM.YCnI + 1", "vision": "CZUM.ZoOK + 1", "composure": "CZUM.jlQJ + 1",
    "ball_control": "CZUM.MgwU + 1", "crossing": "CZUM.wGOH + 1", "curve": "CZUM.YFaA + 1",
    "defensive_awareness": "CZUM.SJKz + 1", "dribbling": "CZUM.nEbM + 1", "finishing": "CZUM.xJZL + 1",
    "free_kick_accuracy": "CZUM.VgKc + 1", "heading_accuracy": "CZUM.aReg + 1", "long_passing": "CZUM.kerE + 1",
    "long_shots": "CZUM.CsBG + 1", "penalties": "CZUM.AGsE + 1", "short_passing": "CZUM.vObb + 1",
    "shot_power": "CZUM.ohpV + 1", "sliding_tackle": "CZUM.PhuM + 1", "standing_tackle": "CZUM.CsyD + 1",
    "volleys": "CZUM.Dydz + 1", "gk_diving": "CZUM.xrSG + 1", "gk_reflexes": "CZUM.eYFI + 1",
    "gk_kicking": "CZUM.kqda + 1", "gk_handling": "CZUM.GBGj + 1", "gk_positioning": "CZUM.yfhq + 1",
})

UNKNOWN_FIELDS = {
    "name": "local FC26 global name pool not loaded",
    "team_name": "local FC26 global team pool not loaded",
    "league": "local FC26 global league pool not loaded or bridge unmapped",
    "gender": "no independently verified gender field in save",
    "free_agent": "no independently verified free agent status field in save",
    "age": "career date was not supplied",
    "physical_card": "face stat is computed by the game, not stored",
    "speed_card": "face stat is computed by the game, not stored",
    "market_value": "market value is not stored in the save",
    "playstyles": "static save field mapping is not independently verified",
    "playstyles_plus": "static save field mapping is not independently verified",
}


def _status_value(value: Any, status: str, source: str, provenance: str = "SAVE") -> dict[str, Any]:
    return {"value": value, "status": status, "source": source, "provenance": provenance}


def _age(birthdate: str | None, career_date: date | None) -> int | None:
    if not birthdate or career_date is None:
        return None
    try:
        born = date.fromisoformat(birthdate)
    except ValueError:
        return None
    years = career_date.year - born.year
    if (career_date.month, career_date.day) < (born.month, born.day):
        years -= 1
    return years if years >= 0 else None


def _player_values(player: dict[str, Any], career_date: date | None) -> dict[str, dict[str, Any]]:
    fields = player.get("fields", {})
    values: dict[str, dict[str, Any]] = {}
    for name, source in VERIFIED_FIELDS.items():
        if name in fields:
            evidence = player.get("field_evidence", {}).get(name)
            if isinstance(evidence, dict):
                values[name] = dict(evidence)
            else:
                values[name] = _status_value(fields[name], "VERIFIED", source)

    birthdate = fields.get("birthdate")
    values["birthdate"] = _status_value(
        birthdate,
        "COMPUTED" if birthdate else "UNKNOWN",
        "WVIU Lilian day converted to ISO date" if birthdate else "birthdate conversion was unavailable",
        "SAVE_DERIVED",
    )
    join_date = fields.get("join_date")
    values["join_date"] = _status_value(
        join_date,
        "COMPUTED" if join_date else "UNKNOWN",
        "CZUM.vTpl Lilian day converted to ISO date" if join_date else "join date conversion was unavailable",
        "SAVE_DERIVED",
    )
    contract = player.get("club_contract")
    if isinstance(contract, dict):
        values["weekly_wage"] = _status_value(
            contract.get("weekly_wage"),
            contract.get("wage_status", "VERIFIED"),
            contract.get("wage_source", "DvsP.cmGX"),
            contract.get("wage_provenance", "SAVE"),
        )
    else:
        values["weekly_wage"] = _status_value(
            None, "UNKNOWN", "DvsP.cmGX (no user-club contract row)", "SAVE"
        )
    if career_date is None:
        values["age"] = _status_value(None, "UNKNOWN", UNKNOWN_FIELDS["age"])
    else:
        computed_age = _age(birthdate, career_date)
        values["age"] = _status_value(
            computed_age,
            "COMPUTED" if computed_age is not None else "UNKNOWN",
            "birthdate + confirmed career date" if computed_age is not None else "birthdate could not produce a safe age",
            "SAVE_DERIVED",
        )

    display_name = player.get("display_name")
    values["name"] = _status_value(
        display_name,
        "VERIFIED" if display_name and player.get("name_status") == "VERIFIED" else "UNKNOWN",
        "installed FC26 BGwe global name pool" if display_name else f"{UNKNOWN_FIELDS['name']}; IDs={player.get('name_ids', {})}",
    )
    team_ids = [link.get("team_id") for link in player.get("links", [])]
    values["team_ids"] = _status_value(team_ids, "VERIFIED", "RrqT.mCXg")
    team_names = [link.get("team_name") for link in player.get("links", [])]
    team_names = [name for name in team_names if name]
    values["team_name"] = _status_value(
        team_names,
        "VERIFIED" if team_names and len(team_names) == len(player.get("links", [])) else "UNKNOWN",
        "installed FC26 lyxL team pool" if team_names else UNKNOWN_FIELDS["team_name"],
        "GAME_REFERENCE",
    )
    league_names = [link.get("league_name") for link in player.get("links", []) if link.get("league_name")]
    values["league"] = _status_value(
        league_names,
        "VERIFIED" if league_names and len(league_names) == len(player.get("links", [])) else "UNKNOWN",
        "RrqT.mCXg -> qdZF.aQrQ -> onMQ.HEQX" if league_names else UNKNOWN_FIELDS["league"],
        "GAME_REFERENCE",
    )
    genders = [link.get("gender") for link in player.get("links", []) if link.get("gender")]
    if genders and len(genders) == len(player.get("links", [])):
        values["gender"] = _status_value(
            genders[0],
            "COMPUTED",
            "RrqT.mCXg -> qdZF.aQrQ -> onMQ.aQrQ -> onMQ.HEQX/SDHe (league-key derived classification)",
            "GAME_REFERENCE_DERIVED",
        )
    else:
        values["gender"] = _status_value(
            None,
            "UNKNOWN",
            UNKNOWN_FIELDS["gender"],
            "SAVE",
        )
    values["free_agent"] = _status_value(
        None,
        "UNKNOWN",
        UNKNOWN_FIELDS["free_agent"],
        "SAVE",
    )
    nat_name = fields.get("nationality") or fields.get("nationality_name")
    nat_iso = fields.get("nationality_iso")
    if nat_name:
        values["nationality"] = _status_value(
            nat_name,
            "VERIFIED",
            "CZUM.enmm -> Crbb.LEtt -> Crbb.zMVU",
            "GAME_REFERENCE",
        )
        values["nationality_name"] = _status_value(
            nat_name,
            "VERIFIED",
            "CZUM.enmm -> Crbb.LEtt -> Crbb.zMVU",
            "GAME_REFERENCE",
        )
    else:
        values["nationality"] = _status_value(
            None,
            "UNKNOWN",
            "local FC26 Crbb nationality pool not loaded or nation ID unmapped",
            "GAME_REFERENCE",
        )
        values["nationality_name"] = _status_value(
            None,
            "UNKNOWN",
            "local FC26 Crbb nationality pool not loaded or nation ID unmapped",
            "GAME_REFERENCE",
        )
    if nat_iso:
        values["nationality_iso"] = _status_value(
            nat_iso,
            "VERIFIED",
            "CZUM.enmm -> Crbb.LEtt -> Crbb.UItq",
            "GAME_REFERENCE",
        )
    else:
        values["nationality_iso"] = _status_value(
            None,
            "UNKNOWN",
            "local FC26 Crbb nationality pool not loaded or nation ID unmapped",
            "GAME_REFERENCE",
        )
    values["physical_card"] = _status_value(None, "UNKNOWN", UNKNOWN_FIELDS["physical_card"])
    values["speed_card"] = _status_value(None, "UNKNOWN", UNKNOWN_FIELDS["speed_card"])
    values["market_value"] = _status_value(None, "UNKNOWN", UNKNOWN_FIELDS["market_value"])
    values["playstyles"] = _status_value(None, "UNKNOWN", UNKNOWN_FIELDS["playstyles"])
    values["playstyles_plus"] = _status_value(None, "UNKNOWN", UNKNOWN_FIELDS["playstyles_plus"])
    return values


def _add_sample(
    selected: list[tuple[int, dict[str, Any]]],
    seen: set[tuple[int, int]],
    players: list[dict[str, Any]],
    predicate: Callable[[dict[str, Any]], bool],
    sort_key: Callable[[dict[str, Any]], Any],
    reason: str,
    limit: int,
) -> None:
    candidates = [
        (index, player)
        for index, player in enumerate(players)
        if predicate(player) and (player.get("player_id"), index) not in seen
    ]
    for index, player in sorted(candidates, key=lambda item: sort_key(item[1]), reverse=True):
        key = (player.get("player_id"), index)
        if key in seen:
            continue
        selected.append((index, player | {"sample_reason": reason}))
        seen.add(key)
        if len(selected) >= limit:
            return


def build_verification_report(
    semantic: dict[str, Any],
    *,
    career_date: date | None = None,
    sample_size: int = 16,
) -> dict[str, Any]:
    if semantic.get("status") != "semantic_supported":
        raise ContainerError("Verification requires a semantic-supported report")
    if not 10 <= sample_size <= 20:
        raise ValueError("Verification sample size must be between 10 and 20")

    players = list(semantic.get("players", []))
    selected: list[tuple[int, dict[str, Any]]] = []
    seen: set[tuple[int, int]] = set()
    always = lambda player: True
    number = lambda player, key: player.get("fields", {}).get(key, -1)
    _add_sample(
        selected,
        seen,
        players,
        lambda p: number(p, "potential") >= 85 and number(p, "overall_rating") <= 75,
        lambda p: (number(p, "potential"), number(p, "overall_rating")),
        "high potential / lower OVR",
        sample_size,
    )
    _add_sample(
        selected,
        seen,
        players,
        lambda p: number(p, "sprint_speed") >= 85,
        lambda p: (number(p, "sprint_speed"), number(p, "potential")),
        "high sprint speed",
        sample_size,
    )
    _add_sample(
        selected,
        seen,
        players,
        always,
        lambda p: (number(p, "overall_rating"), number(p, "potential")),
        "high overall",
        sample_size,
    )
    _add_sample(
        selected,
        seen,
        players,
        always,
        lambda p: p.get("fields", {}).get("birthdate", ""),
        "youngest birthdate in snapshot",
        sample_size,
    )
    _add_sample(
        selected,
        seen,
        players,
        always,
        lambda p: (number(p, "potential"), number(p, "sprint_speed")),
        "coverage fallback",
        sample_size,
    )

    sample = []
    for index, player in selected[:sample_size]:
        sample.append(
            {
                "sample_index": len(sample) + 1,
                "record_index": index,
                "sample_reason": player["sample_reason"],
                "player_id": player.get("player_id"),
                "values": _player_values(player, career_date),
            }
        )

    catalog = {
        name: {"status": "VERIFIED", "source": source} for name, source in VERIFIED_FIELDS.items()
    }
    catalog.update(
        {
            "birthdate": {"status": "COMPUTED", "source": "WVIU Lilian day converted to ISO date"},
            "age": {
                "status": "COMPUTED" if career_date else "UNKNOWN",
                "source": "birthdate + confirmed career date" if career_date else UNKNOWN_FIELDS["age"],
            },
            "team_ids": {"status": "VERIFIED", "source": "RrqT.mCXg"},
            "league": {
                "status": "VERIFIED" if semantic.get("league_resolution") == "verified_installed_game_data" else "UNKNOWN",
                "source": "RrqT.mCXg -> qdZF.aQrQ -> onMQ.aQrQ -> onMQ.HEQX" if semantic.get("league_resolution") == "verified_installed_game_data" else UNKNOWN_FIELDS["league"],
            },
            "gender": {
                "status": "COMPUTED" if semantic.get("league_resolution") == "verified_installed_game_data" else "UNKNOWN",
                "source": "RrqT.mCXg -> qdZF.aQrQ -> onMQ.aQrQ -> onMQ.HEQX/SDHe (league-key derived classification)" if semantic.get("league_resolution") == "verified_installed_game_data" else UNKNOWN_FIELDS["gender"],
            },
            "free_agent": {"status": "UNKNOWN", "source": UNKNOWN_FIELDS["free_agent"]},
        }
    )
    # `age` has an explicit, snapshot-specific status above.  Do not overwrite
    # COMPUTED age with the generic no-career-date fallback.
    catalog.update({
        name: {"status": "UNKNOWN", "source": source}
        for name, source in UNKNOWN_FIELDS.items()
        if name not in catalog
    })
    return {
        "status": "verification_report",
        "schema_id": semantic.get("schema_id"),
        "source_sha256": semantic.get("source_sha256"),
        "source_path": semantic.get("source_path"),
        "snapshot_path": semantic.get("snapshot_path"),
        "career_date": career_date.isoformat() if career_date else None,
        "sample_size": len(sample),
        "confidence_definitions": {
            "VERIFIED": "field code/transform and structural decoding are supported; compare against the game UI",
            "COMPUTED": "deterministic derivation from verified values and explicit input",
            "HEURISTIC": "candidate inference; not used as a trusted fact",
            "UNKNOWN": "not stored, unresolved, or not independently validated",
        },
        "field_catalog": catalog,
        "players": sample,
        "warnings": [
            "Names and team labels are IDs until the static installed-game name pool is imported.",
            "Market value and PlayStyle name mappings are intentionally not guessed; numeric PlayStyle evidence is limited to verified save-derived fields.",
        ],
    }


def verification_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Scoutlas doğrulama raporu",
        "",
        f"- Kaynak SHA-256: `{report['source_sha256']}`",
        f"- Kariyer tarihi: `{report['career_date'] or 'verilmedi; yaş UNKNOWN'}`",
        f"- Örnek sayısı: `{report['sample_size']}`",
        "",
        "Değerler parser eşlemesinin güven durumunu gösterir; VERIFIED alanlar ayrıca oyundaki karşılığıyla kontrol edilmelidir.",
        "",
        "| # | Player ID | OVR | POT | Yaş | Pozisyon | Hız | Fizik | Takım ID | Değer | PlayStyle count | PlayStyle+ |",
        "|---:|---:|---:|---:|---:|---|---:|---|---|---|---:|---|",
    ]
    for player in report["players"]:
        values = player["values"]

        def cell(name: str) -> str:
            item = values.get(name, {"value": None, "status": "UNKNOWN"})
            value = item.get("value")
            return f"{value if value is not None else 'UNKNOWN'} [{item['status']}]"

        position = values.get("preferred_position_1_label", {"value": None, "status": "UNKNOWN"})
        team_ids = values.get("team_ids", {"value": None, "status": "UNKNOWN"})
        physical = ", ".join(
            f"{name}={cell(name)}" for name in ("strength", "stamina", "jumping")
        )
        lines.append(
            f"| {player['sample_index']} | {player['player_id']} | {cell('overall_rating')} | "
            f"{cell('potential')} | {cell('age')} | {position.get('value') or 'UNKNOWN'} [{position.get('status', 'UNKNOWN')}] | "
            f"{cell('sprint_speed')} | {physical} | {team_ids.get('value') or 'UNKNOWN'} [{team_ids.get('status', 'UNKNOWN')}] | "
            f"{cell('market_value')} | {cell('playstyle_count')} | {cell('has_playstyle_plus')} |"
        )
    lines.extend(["", "## Uyarılar", ""])
    lines.extend(f"- {warning}" for warning in report["warnings"])
    return "\n".join(lines) + "\n"


def write_verification_report(report: dict[str, Any], destination: Path) -> tuple[Path, Path]:
    destination = destination.expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    markdown_path = destination.with_suffix(".md")
    for path, payload in (
        (destination, (json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf-8")),
        (markdown_path, verification_markdown(report).encode("utf-8")),
    ):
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
    return destination, markdown_path
