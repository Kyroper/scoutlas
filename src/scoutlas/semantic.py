from __future__ import annotations

import json
import struct
from collections import Counter
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

from .container import (
    DatabaseInfo,
    FieldInfo,
    SnapshotInfo,
    StructuralReport,
    TableInfo,
    detect_save_version,
)
from .errors import ContainerError
from .resources import resource_path

LILIAN_EPOCH = date(1582, 10, 14)
PLAYSTYLE_FIELDS = {
    "playstyle_count": {
        "source": "CZUM.juxV popcount",
        "provenance": "SAVE_DERIVED",
    },
    "has_playstyle_plus": {
        "source": "CZUM.OjQY mask != 0",
        "provenance": "SAVE_DERIVED",
    },
    "playstyles": {
        "source": "CZUM.juxV bit slots",
        "provenance": "SAVE_DERIVED",
    },
    "playstyles_plus": {
        "source": "CZUM.OjQY bit slots",
        "provenance": "SAVE_DERIVED",
    },
}


# GK PlayStyles (FC27, verified 2026-09-29, see schemas/fc27_fields.json notes): CZUM.inAr bits 0-5 = standard GK styles,
# CZUM.PqtG bits 0-5 = GK PlayStyle+ (same bit order). Only primary position code 0 (GK) carries them; outfield players never do.
# inAr bits >= 8 are career traits (One Club Player, Injury Prone ...) and are deliberately not read as PlayStyles.
GK_POSITION_CODE = 0
GK_MASK_BITS = 8
GK_SOURCES = {"standard": "CZUM.inAr bits 0-7 (GK only)", "plus": "CZUM.PqtG bits 0-7 (GK only)"}


def gk_playstyle_lists(position_code: Any, trait_mask: Any, plus_mask: Any, gk_map: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (standard, plus) GK PlayStyle entries. Empty for non-GK players or when the manifest has no GK map."""
    if not isinstance(position_code, int) or position_code != GK_POSITION_CODE or not isinstance(gk_map, dict) or not gk_map:
        return [], []

    def entries(mask: Any, kind: str) -> list[dict[str, Any]]:
        if not isinstance(mask, int) or mask < 0:
            return []
        result = []
        for bit in range(GK_MASK_BITS):
            if not (mask >> bit) & 1:
                continue
            spec = gk_map.get(str(bit)) or {}
            result.append({
                "slot": 100 + bit,
                "kind": kind,
                "name": spec.get("name"),
                "category": spec.get("category", "Goalkeeping"),
                "label_tr": spec.get("label_tr"),
                "status": "VERIFIED" if spec.get("name") else "UNKNOWN",
                "provenance": "SAVE_DERIVED",
            })
        return result

    return entries(trait_mask, "standard"), entries(plus_mask, "plus")


def _extend_gk_evidence(field_evidence: dict[str, dict[str, Any]], key: str, value: Any, added: list[dict[str, Any]], source: str) -> None:
    evidence = field_evidence.get(key)
    if not isinstance(evidence, dict):
        return
    evidence["value"] = value
    evidence["source"] = f"{evidence.get('source')} + {source}"
    if any(item.get("status") != "VERIFIED" for item in added):
        evidence["status"] = "UNKNOWN"


def merge_gk_playstyles(fields: dict[str, Any], field_evidence: dict[str, dict[str, Any]], standard: list[dict[str, Any]], plus: list[dict[str, Any]]) -> None:
    """Append GK entries to the outfield lists. If the base outfield masks are UNKNOWN the result stays UNKNOWN."""
    if standard and isinstance(fields.get("playstyle_count"), int) and isinstance(fields.get("playstyles"), list):
        fields["playstyles"] = fields["playstyles"] + standard
        fields["playstyle_count"] = fields["playstyle_count"] + len(standard)
        _extend_gk_evidence(field_evidence, "playstyle_count", fields["playstyle_count"], standard, GK_SOURCES["standard"])
        _extend_gk_evidence(field_evidence, "playstyles", fields["playstyles"], standard, GK_SOURCES["standard"])
    if plus and isinstance(fields.get("playstyles_plus"), list) and fields.get("has_playstyle_plus") is not None:
        fields["playstyles_plus"] = fields["playstyles_plus"] + plus
        fields["has_playstyle_plus"] = True
        _extend_gk_evidence(field_evidence, "has_playstyle_plus", True, plus, GK_SOURCES["plus"])
        _extend_gk_evidence(field_evidence, "playstyles_plus", fields["playstyles_plus"], plus, GK_SOURCES["plus"])


def _field_manifest_path(schema_id: str | None = None) -> Path:
    if schema_id and "fc27" in schema_id:
        return resource_path("schemas", "fc27_fields.json")
    return resource_path("schemas", "fc26_fields.json")


@lru_cache(maxsize=2)
def _load_manifest(schema_id: str | None = None) -> dict[str, Any]:
    path = _field_manifest_path(schema_id)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ContainerError(f"Semantic field manifest is unavailable: {error}") from error
    if not isinstance(payload, dict) or not isinstance(payload.get("players"), dict):
        raise ContainerError("Semantic field manifest is invalid")
    return payload


_BY_NAME_CACHE: dict[int, tuple[dict[str, Any], dict[str, Any]]] = {}


def _manifest_by_name(manifest: dict[str, Any]) -> dict[str, Any]:
    """Name -> evidence source text, built once per loaded manifest instead of once per player row."""
    cached = _BY_NAME_CACHE.get(id(manifest))
    if cached is None or cached[0] is not manifest:
        cached = (manifest, {
            spec.get("name", code): f"CZUM.{code}" + (f" ({spec['transform']})" if spec.get("transform") else "")
            for code, spec in manifest["players"].items()
        })
        _BY_NAME_CACHE.clear()
        _BY_NAME_CACHE[id(manifest)] = cached
    return cached[1]


def field_evidence_for_fields(fields: dict[str, Any], statuses: dict[str, str] | None = None) -> dict[str, dict[str, Any]]:
    """Build the canonical evidence contract for persisted/legacy semantic rows."""

    manifest = _load_manifest()
    statuses = statuses or {}
    evidence: dict[str, dict[str, Any]] = {}
    by_name = _manifest_by_name(manifest)
    for name, value in fields.items():
        source = by_name.get(name)
        if source:
            evidence[name] = {
                "value": value,
                "status": statuses.get(name, "VERIFIED" if value is not None else "UNKNOWN"),
                "source": source,
                "provenance": "SAVE",
            }
        elif name in {"birthdate", "join_date"}:
            raw_name = "birthdate_lilian_day" if name == "birthdate" else "join_date_lilian_day"
            raw_code = "WVIU" if name == "birthdate" else "vTpl"
            evidence[name] = {
                "value": value,
                "status": statuses.get(name, "COMPUTED" if value is not None else "UNKNOWN"),
                "source": f"CZUM.{raw_code} (Lilian day to ISO date)",
                "provenance": "SAVE_DERIVED",
            }
        elif name in PLAYSTYLE_FIELDS:
            spec = PLAYSTYLE_FIELDS[name]
            default_status = "UNKNOWN" if name in {"playstyles", "playstyles_plus"} else ("VERIFIED" if value is not None else "UNKNOWN")
            evidence[name] = {
                "value": value,
                "status": statuses.get(name, default_status),
                "source": spec["source"],
                "provenance": spec["provenance"],
            }
        elif name.endswith("_label") and name.startswith("preferred_position_"):
            evidence[name] = {
                "value": value,
                "status": statuses.get(name, "VERIFIED" if value is not None else "UNKNOWN"),
                "source": "schemas/fc26_fields.json position_map",
                "provenance": "SAVE_DERIVED",
            }
    if "join_date" not in evidence and isinstance(fields.get("join_date_lilian_day"), int):
        try:
            join_date = (LILIAN_EPOCH + timedelta(days=fields["join_date_lilian_day"])).isoformat()
        except OverflowError:
            join_date = None
        evidence["join_date"] = {
            "value": join_date,
            "status": statuses.get("join_date", "COMPUTED" if join_date is not None else "UNKNOWN"),
            "source": "CZUM.vTpl (Lilian day to ISO date)",
            "provenance": "SAVE_DERIVED",
        }
    return evidence


def _read_bits_legacy(record: bytes, bit_offset: int, bit_depth: int) -> int:
    """Reference bit reader kept for regression verification."""
    if bit_offset < 0 or bit_depth < 0 or bit_offset + bit_depth > len(record) * 8:
        raise ContainerError("Field bit range exceeds record bounds")
    value = 0
    for bit in range(bit_depth):
        value |= ((record[(bit_offset + bit) // 8] >> ((bit_offset + bit) % 8)) & 1) << bit
    return value


def _read_bits(record: bytes, bit_offset: int, bit_depth: int) -> int:
    if bit_offset < 0 or bit_depth < 0 or bit_offset + bit_depth > len(record) * 8:
        raise ContainerError("Field bit range exceeds record bounds")
    if bit_depth == 0:
        return 0
    start_byte = bit_offset >> 3
    end_byte = (bit_offset + bit_depth + 7) >> 3
    raw_int = int.from_bytes(record[start_byte:end_byte], "little")
    return (raw_int >> (bit_offset & 7)) & ((1 << bit_depth) - 1)


def _decode_field(record: bytes, field: FieldInfo) -> int | float | str:
    if field.field_type == 0:
        start = field.bit_offset // 8
        length = field.bit_depth // 8
        raw = record[start : start + length]
        return raw.split(b"\x00", 1)[0].decode("utf-8", errors="replace")
    if field.field_type == 1 and field.bit_offset % 8 == 0 and field.bit_depth == 32:
        return struct.unpack_from("<f", record, field.bit_offset // 8)[0]
    return _read_bits(record, field.bit_offset, field.bit_depth)


def _record_start(table: TableInfo) -> int:
    return table.header_offset + 36 + table.field_count * 16


def _table_records(data: bytes, table: TableInfo, field_names: Iterable[str] | None = None) -> Iterable[dict[str, int | float | str]]:
    fields = table.fields
    if field_names is not None:
        selected = set(field_names)
        fields = tuple(field for field in fields if field.shortname in selected)
        if {field.shortname for field in fields} != selected:
            raise ContainerError(f'Table {table.shortname} is missing requested fields')
    start = _record_start(table)
    for index in range(table.valid_records):
        record = data[start + index * table.record_size : start + (index + 1) * table.record_size]
        if len(record) != table.record_size:
            raise ContainerError(f"Table {table.shortname} record {index} is truncated")
        yield {field.shortname: _decode_field(record, field) for field in fields}


def _tables_by_name(databases: tuple[DatabaseInfo, ...]) -> dict[str, TableInfo]:
    result: dict[str, TableInfo] = {}
    for database in databases:
        for table in database.tables:
            previous = result.get(table.shortname)
            if previous is None or table.valid_records > previous.valid_records:
                result[table.shortname] = table
    return result


def _transform(value: Any, spec: dict[str, Any]) -> Any:
    transform = spec.get("transform")
    if not isinstance(value, int) or not transform:
        return value
    if transform == "plus_one":
        return value + 1
    if transform == "plus_thirty":
        return value + 30
    if transform == "plus_one_hundred_thirty":
        return value + 130
    if transform == "minus_one":
        return value - 1 if value else None
    return value


def _mapped_player(row: dict[str, Any], manifest: dict[str, Any], include_raw: bool) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    raw: dict[str, Any] = {}
    field_evidence: dict[str, dict[str, Any]] = {}
    for code, spec in manifest["players"].items():
        if code not in row:
            continue
        value = row[code]
        raw[code] = value
        name = spec.get("name", code)
        mapped = _transform(value, spec)
        if isinstance(spec.get("map"), dict):
            mapped = spec["map"].get(str(value), mapped)
        if spec.get("public", True):
            fields[name] = mapped
        transform = spec.get("transform")
        source = f"CZUM.{code}"
        if transform:
            source = f"{source} ({transform})"
        if spec.get("public", True):
            field_evidence[name] = {
                "value": mapped,
                "status": "VERIFIED",
                "source": source,
                "provenance": "SAVE",
            }

    playstyle_map = manifest.get("playstyle_map", {})
    playstyle_mask = row.get("juxV")
    if isinstance(playstyle_mask, int) and playstyle_mask >= 0:
        playstyle_count = playstyle_mask.bit_count()
        if playstyle_count <= 7:
            fields["playstyle_count"] = playstyle_count
            field_evidence["playstyle_count"] = {
                "value": playstyle_count,
                "status": "VERIFIED",
                "source": PLAYSTYLE_FIELDS["playstyle_count"]["source"],
                "provenance": PLAYSTYLE_FIELDS["playstyle_count"]["provenance"],
            }
            standard_slots = [b for b in range(30) if (playstyle_mask >> b) & 1]
            fields["playstyles"] = [
                {
                    "slot": b,
                    "kind": "standard",
                    "name": playstyle_map.get(str(b), {}).get("name"),
                    "category": playstyle_map.get(str(b), {}).get("category"),
                    "label_tr": playstyle_map.get(str(b), {}).get("label_tr"),
                    "status": "VERIFIED" if str(b) in playstyle_map else "UNKNOWN",
                    "provenance": "SAVE_DERIVED",
                }
                for b in standard_slots
            ]
            field_evidence["playstyles"] = {
                "value": fields["playstyles"],
                "status": "VERIFIED" if all(str(b) in playstyle_map for b in standard_slots) else "UNKNOWN",
                "source": PLAYSTYLE_FIELDS["playstyles"]["source"],
                "provenance": PLAYSTYLE_FIELDS["playstyles"]["provenance"],
            }
        else:
            fields["playstyle_count"] = None
            fields["playstyles"] = None
            field_evidence["playstyle_count"] = {
                "value": None,
                "status": "UNKNOWN",
                "source": PLAYSTYLE_FIELDS["playstyle_count"]["source"],
                "provenance": PLAYSTYLE_FIELDS["playstyle_count"]["provenance"],
                "anomaly": "popcount_gt_7",
            }
            field_evidence["playstyles"] = {
                "value": None,
                "status": "UNKNOWN",
                "source": PLAYSTYLE_FIELDS["playstyles"]["source"],
                "provenance": PLAYSTYLE_FIELDS["playstyles"]["provenance"],
            }
    else:
        fields["playstyle_count"] = None
        fields["playstyles"] = None
        field_evidence["playstyle_count"] = {
            "value": None,
            "status": "UNKNOWN",
            "source": PLAYSTYLE_FIELDS["playstyle_count"]["source"],
            "provenance": PLAYSTYLE_FIELDS["playstyle_count"]["provenance"],
        }
        field_evidence["playstyles"] = {
            "value": None,
            "status": "UNKNOWN",
            "source": PLAYSTYLE_FIELDS["playstyles"]["source"],
            "provenance": PLAYSTYLE_FIELDS["playstyles"]["provenance"],
        }

    playstyle_plus_mask = row.get("OjQY")
    if isinstance(playstyle_plus_mask, int) and playstyle_plus_mask >= 0:
        has_plus = playstyle_plus_mask != 0
        fields["has_playstyle_plus"] = has_plus
        plus_slots = [b for b in range(30) if (playstyle_plus_mask >> b) & 1]
        fields["playstyles_plus"] = [
            {
                "slot": b,
                "kind": "plus",
                "name": playstyle_map.get(str(b), {}).get("plus_name", playstyle_map.get(str(b), {}).get("name")),
                "category": playstyle_map.get(str(b), {}).get("category"),
                "label_tr": playstyle_map.get(str(b), {}).get("plus_label_tr", playstyle_map.get(str(b), {}).get("label_tr")),
                "status": "VERIFIED" if str(b) in playstyle_map else "UNKNOWN",
                "provenance": "SAVE_DERIVED",
            }
            for b in plus_slots
        ]
        field_evidence["has_playstyle_plus"] = {
            "value": has_plus,
            "status": "VERIFIED",
            "source": PLAYSTYLE_FIELDS["has_playstyle_plus"]["source"],
            "provenance": PLAYSTYLE_FIELDS["has_playstyle_plus"]["provenance"],
        }
        field_evidence["playstyles_plus"] = {
            "value": fields["playstyles_plus"],
            "status": "VERIFIED" if all(str(b) in playstyle_map for b in plus_slots) else "UNKNOWN",
            "source": PLAYSTYLE_FIELDS["playstyles_plus"]["source"],
            "provenance": PLAYSTYLE_FIELDS["playstyles_plus"]["provenance"],
        }
    else:
        fields["has_playstyle_plus"] = None
        fields["playstyles_plus"] = None
        field_evidence["has_playstyle_plus"] = {
            "value": None,
            "status": "UNKNOWN",
            "source": PLAYSTYLE_FIELDS["has_playstyle_plus"]["source"],
            "provenance": PLAYSTYLE_FIELDS["has_playstyle_plus"]["provenance"],
        }
        field_evidence["playstyles_plus"] = {
            "value": None,
            "status": "UNKNOWN",
            "source": PLAYSTYLE_FIELDS["playstyles_plus"]["source"],
            "provenance": PLAYSTYLE_FIELDS["playstyles_plus"]["provenance"],
        }

    gk_standard, gk_plus = gk_playstyle_lists(row.get("wZQU"), row.get("inAr"), row.get("PqtG"), manifest.get("gk_playstyle_map"))
    merge_gk_playstyles(fields, field_evidence, gk_standard, gk_plus)

    if "birthdate_lilian_day" in fields and isinstance(fields["birthdate_lilian_day"], int):
        try:
            fields["birthdate"] = (LILIAN_EPOCH + timedelta(days=fields["birthdate_lilian_day"])).isoformat()
            field_evidence["birthdate"] = {
                "value": fields["birthdate"], "status": "COMPUTED",
                "source": "CZUM.WVIU (Lilian day to ISO date)", "provenance": "SAVE_DERIVED",
            }
        except OverflowError:
            fields["birthdate"] = None
            field_evidence["birthdate"] = {
                "value": None, "status": "UNKNOWN",
                "source": "CZUM.WVIU (invalid Lilian day)", "provenance": "SAVE_DERIVED",
            }
    if "join_date_lilian_day" in fields and isinstance(fields["join_date_lilian_day"], int):
        try:
            fields["join_date"] = (LILIAN_EPOCH + timedelta(days=fields["join_date_lilian_day"])).isoformat()
            field_evidence["join_date"] = {
                "value": fields["join_date"], "status": "COMPUTED",
                "source": "CZUM.vTpl (Lilian day to ISO date)", "provenance": "SAVE_DERIVED",
            }
        except OverflowError:
            fields["join_date"] = None
            field_evidence["join_date"] = {
                "value": None, "status": "UNKNOWN",
                "source": "CZUM.vTpl (invalid Lilian day)", "provenance": "SAVE_DERIVED",
            }
    positions = manifest.get("position_map", {})
    for key in ("preferred_position_1", "preferred_position_2", "preferred_position_3", "preferred_position_4"):
        value = fields.get(key)
        label = positions.get(str(value)) if value is not None else None
        fields[f"{key}_label"] = label
        field_evidence[f"{key}_label"] = {
            "value": label,
            "status": "VERIFIED" if label is not None else "UNKNOWN",
            "source": "schemas/fc26_fields.json position_map",
            "provenance": "SAVE_DERIVED",
        }

    player_id = fields.get("player_id")
    result = {
        "player_id": player_id,
        "fields": fields,
        "field_status": {name: evidence["status"] for name, evidence in field_evidence.items()},
        "field_evidence": field_evidence,
        "name_status": "unresolved_global_name_ids",
        "name_ids": {
            key: fields.get(key)
            for key in ("first_name_id", "last_name_id", "common_name_id")
            if fields.get(key) is not None
        },
    }
    if include_raw:
        result["raw_fields"] = raw
    return result


def _link_players(rows: Iterable[dict[str, Any]], manifest: dict[str, Any]) -> dict[int, dict[str, Any]]:
    links: dict[int, dict[str, Any]] = {}
    for row in rows:
        player_id = row.get("ykFq")
        if not isinstance(player_id, int):
            continue
        item = links.setdefault(player_id, {"links": []})
        team_id = row.get("mCXg")
        position_code = row.get("vjla")
        link = {
            "team_id": team_id,
            "jersey_number": row.get("JFiY") + 1 if isinstance(row.get("JFiY"), int) else row.get("JFiY"),
            "position_code": position_code,
            "position": manifest.get("position_map", {}).get(str(position_code)),
        }
        if link not in item["links"]:
            item["links"].append(link)
    return links


def _club_contracts(rows: Iterable[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """Decode only the active user-club contract records.

    DvsP is intentionally kept separate from the world-player CZUM record:
    absence of a row means that this save does not track a user-club wage for
    that player, not a zero wage.
    """

    contracts: dict[int, dict[str, Any]] = {}
    for row in rows:
        player_id = row.get("ykFq")
        wage = row.get("cmGX")
        club_id = row.get("mCXg")
        if not isinstance(player_id, int) or not isinstance(wage, int) or wage < 0:
            continue
        contracts[player_id] = {
            "weekly_wage": wage,
            "wage_scope": "USER_CLUB_CONTRACT",
            "wage_status": "VERIFIED",
            "wage_source": "DvsP.cmGX",
            "wage_provenance": "SAVE",
            "contract_club_id": club_id if isinstance(club_id, int) else None,
            # DvsP proves the contract-club relation only.  Do not infer the
            # currently played or parent club (loan semantics) from it.
            "played_club_id": None,
            "parent_club_id": None,
        }
    return contracts


def _loan_statuses(rows: Iterable[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """Decode ZrAO (loan) records into a player_id → loan info dict.

    ZrAO fields (8-byte record, 4 fields):
      ykFq (19-bit) — player_id                   [VERIFIED]
      GlCc (18-bit) — parent_club_id               [VERIFIED]
      uQxT (1-bit)  — loan type flag                [VERIFIED raw]
      gEHq (20-bit) — loan end date (Lilian day)   [VERIFIED]
    """
    loans: dict[int, dict[str, Any]] = {}
    for row in rows:
        player_id = row.get("ykFq")
        parent_club_id = row.get("GlCc")
        loan_type_raw = row.get("uQxT")
        loan_end_raw = row.get("gEHq")
        if not isinstance(player_id, int):
            continue
        loan_end_date = None
        if isinstance(loan_end_raw, int) and loan_end_raw > 0:
            try:
                loan_end_date = (LILIAN_EPOCH + timedelta(days=loan_end_raw)).isoformat()
            except (OverflowError, ValueError):
                loan_end_date = None
        loans[player_id] = {
            "loan_status": "UNKNOWN",
            "loan_source": "ZrAO.ykFq",
            "loan_provenance": "SAVE",
            "loan_status_reason": "ZrAO presence requires career_date comparison to determine active vs expired loan.",
            "parent_club_id": parent_club_id if isinstance(parent_club_id, int) else None,
            "parent_club_id_status": "VERIFIED",
            "parent_club_id_source": "ZrAO.GlCc",
            "loan_end_raw": loan_end_raw if isinstance(loan_end_raw, int) else None,
            "loan_end_raw_status": "VERIFIED" if loan_end_date else "HEURISTIC",
            "loan_end_raw_source": "ZrAO.gEHq (Lilian day to ISO date)",
            "loan_end_date": loan_end_date,
            "loan_type_raw": loan_type_raw if isinstance(loan_type_raw, int) else None,
        }
    return loans


def extract_semantic(
    snapshot: SnapshotInfo,
    structural: StructuralReport,
    *,
    include_raw: bool = False,
) -> dict[str, Any]:
    """Decode verified, high-value fields without relying on fixed file offsets."""

    data = Path(snapshot.snapshot_path).read_bytes()
    if detect_save_version(data) == "fc27" or structural.compatibility.startswith("fc27-"):
        raise ContainerError(
            "FC27 career player records are not semantically decodable yet: "
            "record framing and field offsets are unverified. No player records were decoded."
        )

    if structural.status != "structure_supported":
        raise ContainerError(f"Semantic decoding is unavailable for status {structural.status}")
    manifest = _load_manifest(structural.schema_id)
    if manifest.get("schema_id") != structural.schema_id:
        raise ContainerError("Semantic field manifest does not match the structural schema")

    tables = _tables_by_name(structural.databases)
    player_table = tables.get("CZUM")
    link_table = tables.get("RrqT")
    if player_table is None:
        raise ContainerError("Player table CZUM is missing")

    links = _link_players(_table_records(data, link_table), manifest) if link_table and link_table.valid_records > 0 else {}
    contract_table = tables.get("DvsP")
    contracts = _club_contracts(_table_records(data, contract_table)) if contract_table else {}
    loan_table = tables.get("ZrAO")
    loans = _loan_statuses(_table_records(data, loan_table)) if loan_table else {}
    players: list[dict[str, Any]] = []
    for row in _table_records(data, player_table):
        player = _mapped_player(row, manifest, include_raw)
        player_id = player.get("player_id")
        if isinstance(player_id, int) and player_id in links:
            player.update(links[player_id])
        else:
            player["links"] = []
        contract = contracts.get(player_id) if isinstance(player_id, int) else None
        if contract is not None:
            contract = {
                **contract,
                "linked_team_ids": [
                    link.get("team_id") for link in player.get("links", [])
                    if isinstance(link.get("team_id"), int)
                ],
            }
        player["club_contract"] = contract
        if contract is not None:
            player["field_evidence"]["weekly_wage"] = {
                "value": contract["weekly_wage"],
                "status": contract["wage_status"],
                "source": contract["wage_source"],
                "provenance": contract["wage_provenance"],
                "details": contract,
            }
            player["field_evidence"]["club_contract"] = {
                "value": contract,
                "status": contract["wage_status"],
                "source": contract["wage_source"],
                "provenance": contract["wage_provenance"],
            }
        # ZrAO supplies a loan-shaped record with parent_club_id and loan_end_date.
        # Career date determines whether the loan is active or expired.
        loan = loans.get(player_id) if isinstance(player_id, int) else None
        if loan is not None:
            player["is_on_loan"] = None
            player["field_evidence"]["loan_status"] = {
                "value": None,
                "status": "UNKNOWN",
                "source": loan["loan_source"],
                "provenance": loan["loan_provenance"],
                "reason": loan["loan_status_reason"],
            }
            player["field_evidence"]["parent_club_id"] = {
                "value": loan["parent_club_id"],
                "status": loan["parent_club_id_status"],
                "source": loan["parent_club_id_source"],
                "provenance": loan["loan_provenance"],
            }
            player["loan_end_raw"] = loan["loan_end_raw"]
            player["loan_end_raw_status"] = loan["loan_end_raw_status"]
            player["loan_end_date"] = loan["loan_end_date"]
            if loan["loan_end_date"]:
                player["field_evidence"]["loan_end_date"] = {
                    "value": loan["loan_end_date"],
                    "status": "VERIFIED",
                    "source": "ZrAO.gEHq (Lilian day to ISO date)",
                    "provenance": "SAVE_DERIVED",
                }
            player["parent_club_id_from_loan"] = loan["parent_club_id"]
        else:
            player["is_on_loan"] = None
            player["field_evidence"]["loan_status"] = {
                "value": None,
                "status": "UNKNOWN",
                "source": "ZrAO absence does not independently prove a cleared or owned status",
                "provenance": "SAVE",
            }
            player["loan_end_raw"] = None
            player["loan_end_raw_status"] = "UNKNOWN"
            player["loan_end_date"] = None
            player["parent_club_id_from_loan"] = None
        players.append(player)

    duplicate_ids = sum(count > 1 for count in Counter(player.get("player_id") for player in players).values())
    mprv_table = tables.get("mPrV")
    biwl_table = tables.get("biWl")
    mprv_recs = list(_table_records(data, mprv_table)) if mprv_table else []
    biwl_recs = list(_table_records(data, biwl_table)) if biwl_table else []
    mprv = mprv_recs[0] if mprv_recs else {}
    biwl = biwl_recs[0] if biwl_recs else {}
    raw_first = mprv.get("HdeP")
    raw_last = mprv.get("rREd")
    first_name = str(raw_first).strip() if raw_first else None
    last_name = str(raw_last).strip() if raw_last else None
    full_name = f"{first_name or ''} {last_name or ''}".strip() or None
    manager_profile = {
        "manager_id": int(mprv["NTyS"]) if mprv.get("NTyS") is not None else None,
        "manager_head_id": int(mprv["XGBd"]) if mprv.get("XGBd") is not None else None,
        "career_epoch": int(biwl["cFQO"]) if biwl.get("cFQO") is not None else None,
        "manager_first_name": first_name,
        "manager_last_name": last_name,
        "manager_name": full_name,
        "manager_avatar": str(mprv.get("zvSh")) if mprv.get("zvSh") else None,
    }
    return {
        "status": "semantic_supported",
        "schema_id": structural.schema_id,
        "source_sha256": snapshot.snapshot_sha256,
        "source_path": snapshot.source_path,
        "snapshot_path": snapshot.snapshot_path,
        "player_count": len(players),
        "linked_player_count": sum(bool(player["links"]) for player in players),
        "club_contract_count": len(contracts),
        "loan_count": len(loans),
        "duplicate_player_id_count": duplicate_ids,
        "name_resolution": "not_available_without_local_game_names_database",
        "market_value": "not_stored_in_save",
        "manager_profile": manager_profile,
        "players": players,
        "contracts": contracts,
        "loans": loans,
    }
