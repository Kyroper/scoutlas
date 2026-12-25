from __future__ import annotations

"""Read-only FC26 installed-data discovery and name/team resolution.

This module deliberately sits beside the save parser.  It never opens the
game process and never writes below the FC26 installation directory.  CAS
archives are walked only when a cached, hash-verified game database is not
available; decompressed databases and decoded maps live under Scoutlas' own
workspace.
"""

import ctypes
import hashlib
import json
import os
import struct
import tempfile
import zlib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from collections.abc import Iterable, Mapping
from typing import Any

from .container import DB_SIGNATURE, DatabaseInfo, FieldInfo, TableInfo, _parse_database, _sha256
from .errors import ContainerError
from .identity import FC26_ADAPTER, FC27_ADAPTER, apply_identity, resolve_player_identity

GAME_DB_MAGIC = DB_SIGNATURE
CAS_NAMES = tuple(f"cas_{index:02d}.cas" for index in range(1, 16))
CANONICAL_CAS_SHA256 = "ED86F48F8A4DEFDE29D76AA10D0143BF69052DD40AFF8D7FF126EBF16AF2B6F4"
DB_MAX_SIZE = 400_000_000

VERIFIED_TEAM_OVERRIDES: dict[int, dict[str, Any]] = {
    111591: {
        "gender": "MEN",
        "gender_scope": "MEN",
        "gender_status": "COMPUTED",
        "gender_source": "verified team_id/team_name override",
        "gender_provenance": "GAME_REFERENCE_DERIVED",
        "roster_type": "FREE_AGENT",
        "roster_status": "COMPUTED",
    },
    131367: {
        "gender": "WOMEN",
        "gender_scope": "WOMEN",
        "gender_status": "COMPUTED",
        "gender_source": "verified team_id/team_name override",
        "gender_provenance": "GAME_REFERENCE_DERIVED",
        "roster_type": "FREE_AGENT",
        "roster_status": "COMPUTED",
    },
    112263: {
        "gender": None,
        "gender_scope": "UNKNOWN",
        "gender_status": "UNKNOWN",
        "gender_source": "Youth squad pool; gender unverified",
        "gender_provenance": "SAVE",
        "roster_type": "YOUTH_SQUAD",
        "roster_status": "COMPUTED",
    },
}


def resolve_team_scope(
    team_id: int | None,
    default_league_info: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve gender and roster scope contracts for a team link deterministically.

    Single source of truth for both static enrichment and runtime snapshot resolution.
    """
    if team_id is not None and team_id in VERIFIED_TEAM_OVERRIDES:
        return dict(VERIFIED_TEAM_OVERRIDES[team_id])

    if default_league_info:
        gender = default_league_info.get("gender", "UNKNOWN")
        is_computed = gender in {"MEN", "WOMEN"}
        return {
            "gender": gender if is_computed else None,
            "gender_scope": gender,
            "gender_status": "COMPUTED" if is_computed else "UNKNOWN",
            "gender_source": (
                "RrqT.mCXg -> qdZF.aQrQ -> onMQ.aQrQ -> onMQ.HEQX/SDHe (league-key derived classification)"
                if is_computed
                else "No verified gender field in save; league is generic/unmapped"
            ),
            "gender_provenance": "GAME_REFERENCE_DERIVED" if is_computed else "SAVE",
            "roster_type": "CLUB" if is_computed else "UNKNOWN",
            "roster_status": "COMPUTED" if is_computed else "UNKNOWN",
        }

    return {
        "gender": None,
        "gender_scope": "UNKNOWN",
        "gender_status": "UNKNOWN",
        "gender_source": "No verified gender field in save; unmapped team link",
        "gender_provenance": "SAVE",
        "roster_type": "UNKNOWN",
        "roster_status": "UNKNOWN",
    }


@dataclass(frozen=True)
class GameDataSource:
    game_dir: str
    cas_path: str
    cas_sha256: str
    db_path: str
    db_sha256: str | None
    db_size: int
    table_count: int
    oodle_path: str
    oodle_sha256: str


@dataclass(frozen=True)
class GameDataBundle:
    source: GameDataSource
    names: dict[int, str]
    teams: dict[int, str]
    name_validation: dict[str, Any]
    team_validation: dict[str, Any]
    leagues: dict[int, dict[str, Any]] = field(default_factory=dict)
    league_validation: dict[str, Any] = field(default_factory=dict)
    nations: dict[int, dict[str, str]] = field(default_factory=dict)
    nation_validation: dict[str, Any] = field(default_factory=dict)
    players: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    def to_report(self) -> dict[str, Any]:
        report = {
            "status": "game_data_supported",
            "source": asdict(self.source),
            "names": self.name_validation | {"decoded_count": len(self.names)},
            "teams": self.team_validation | {"decoded_count": len(self.teams)},
            "leagues": self.league_validation | {"decoded_count": len(self.leagues)},
            "nations": self.nation_validation | {"decoded_count": len(self.nations)},
            "static_only": True,
            "writes_to_game_install": False,
        }
        if self.players:
            report["players"] = {"decoded_count": len(self.players)}
        return report


class _Oodle:
    def __init__(self, path: Path) -> None:
        if os.name != "nt":
            raise ContainerError("FC26 Oodle extraction is supported on Windows only")
        try:
            dll = ctypes.WinDLL(str(path))
        except OSError as error:
            raise ContainerError(f"Could not load FC26 Oodle DLL: {path}: {error}") from error
        self._decompress = dll.OodleLZ_Decompress
        self._decompress.restype = ctypes.c_longlong
        self._decompress.argtypes = [
            ctypes.c_void_p, ctypes.c_longlong, ctypes.c_void_p, ctypes.c_longlong,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
            ctypes.c_longlong, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_longlong, ctypes.c_int,
        ]

    def decompress(self, payload: bytes, raw_size: int) -> bytes:
        output = ctypes.create_string_buffer(raw_size)
        result = self._decompress(
            payload, len(payload), output, raw_size, 1, 0, 0,
            None, 0, None, None, None, 0, 3,
        )
        if result != raw_size:
            raise ContainerError(f"Oodle returned {result} bytes; expected {raw_size}")
        return output.raw[:raw_size]


def find_game_dir(explicit: Path | None = None) -> Path:
    candidates: list[Path] = []
    if explicit is not None:
        candidates.append(explicit.expanduser())
    for env_key in ("FC27_GAME_DIR", "FC26_GAME_DIR"):
        env = os.environ.get(env_key)
        if env:
            candidates.append(Path(env))
    for drive in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        candidates.extend(
            [
                Path(f"{drive}:/Program Files/EA Games/EA SPORTS FC 27"),
                Path(f"{drive}:/Program Files (x86)/Steam/steamapps/common/FC 27"),
                Path(f"{drive}:/SteamLibrary/steamapps/common/FC 27"),
                Path(f"{drive}:/Program Files/EA Games/EA SPORTS FC 26"),
                Path(f"{drive}:/Program Files (x86)/Steam/steamapps/common/FC 26"),
                Path(f"{drive}:/SteamLibrary/steamapps/common/FC 26"),
            ]
        )
    for candidate in candidates:
        resolved = candidate.resolve()
        if resolved.is_dir():
            return resolved
    raise ContainerError("FC game installation was not found; pass --game-dir or set FC27_GAME_DIR / FC26_GAME_DIR")


def _bundle_dir(game_dir: Path) -> Path:
    return game_dir / "Data" / "Win32" / "superbundlelayout" / "installpackage_00"


def _u16be(data: bytes) -> int:
    return int.from_bytes(data, "big")


def _decode_cas_block(handle: Any, position: int, file_size: int, oodle: _Oodle) -> tuple[bytes, int] | None:
    if position + 8 > file_size:
        return None
    handle.seek(position)
    header = handle.read(8)
    if len(header) != 8:
        return None
    uncompressed = int.from_bytes(header[0:4], "big")
    compression_code = _u16be(header[4:6])
    compressed_low = _u16be(header[6:8])
    compression_type = (compression_code >> 8) & 0xFF
    compressed = ((compression_code & 0x0F) << 16) | compressed_low
    if not 0 < uncompressed <= 0x40000 or not 0 < compressed <= 0x80000:
        return None
    payload = handle.read(compressed)
    if len(payload) != compressed:
        return None
    try:
        if compression_type == 0x19 or compression_type in (0x0F, 0x11, 0x15):
            output = oodle.decompress(payload, uncompressed)
        elif compression_type == 0:
            output = payload[:uncompressed]
        elif compression_type == 2:
            output = zlib.decompress(payload)
        else:
            return None
    except (ContainerError, OSError, zlib.error):
        return None
    if len(output) != uncompressed:
        return None
    return output, position + 8 + compressed


def _plausible_db(data: bytes, offset: int) -> tuple[int, int] | None:
    if offset + 24 > len(data) or data[offset : offset + 8] != GAME_DB_MAGIC:
        return None
    db_size = int.from_bytes(data[offset + 8 : offset + 12], "little")
    table_count = int.from_bytes(data[offset + 16 : offset + 20], "little")
    if 1000 <= db_size <= DB_MAX_SIZE and 20 <= table_count <= 5000:
        return db_size, table_count
    return None


def _atomic_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".scoutlas-", suffix=".partial", dir=path.parent)
    os.close(fd)
    temp_path = Path(temporary)
    try:
        temp_path.write_bytes(payload)
        if _sha256(temp_path) != hashlib.sha256(payload).hexdigest():
            raise ContainerError("Game-data cache hash verification failed")
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)


def _extract_db(cas_path: Path, oodle_path: Path, output: Path) -> tuple[int, int]:
    oodle = _Oodle(oodle_path)
    size = cas_path.stat().st_size
    stream_position = 0
    tail = b""
    tail_stream_base = 0
    invalid = 0
    capture: bytearray | None = None
    capture_size = 0
    capture_stream_offset = 0
    blocks = 0
    with cas_path.open("rb") as handle:
        position = 0
        while position + 8 <= size:
            decoded = _decode_cas_block(handle, position, size, oodle)
            if decoded is None:
                invalid += 1
                position += 1
                if invalid > 5_000_000:
                    break
                continue
            invalid = 0
            block, next_position = decoded
            blocks += 1
            if capture is not None:
                capture.extend(block[: max(0, capture_size - len(capture))])
                if len(capture) >= capture_size:
                    _atomic_bytes(output, bytes(capture[:capture_size]))
                    return blocks, stream_position + len(block)
            else:
                haystack = tail + block
                search_from = 0
                while True:
                    index = haystack.find(GAME_DB_MAGIC, search_from)
                    if index < 0:
                        break
                    info = _plausible_db(haystack, index)
                    if info is not None:
                        db_size, table_count = info
                        capture_stream_offset = tail_stream_base + index
                        capture = bytearray(haystack[index:])
                        capture_size = db_size
                        if len(capture) >= db_size:
                            _atomic_bytes(output, bytes(capture[:db_size]))
                            return blocks, stream_position + len(block)
                        break
                    search_from = index + 1
            tail = block[-64:]
            stream_position += len(block)
            tail_stream_base = stream_position - len(tail)
            position = next_position
    raise ContainerError(f"No valid fifa_ng_db was found in {cas_path}")


def _read_bits(record: bytes, bit_offset: int, bit_depth: int) -> int:
    if bit_offset < 0 or bit_depth < 0 or bit_offset + bit_depth > len(record) * 8:
        raise ContainerError("Game-data field range exceeds record bounds")
    value = 0
    for bit in range(bit_depth):
        value |= ((record[(bit_offset + bit) // 8] >> ((bit_offset + bit) % 8)) & 1) << bit
    return value


def _record_start(table: TableInfo) -> int:
    return table.header_offset + 36 + table.field_count * 16


def _field(table: TableInfo, name: str) -> FieldInfo:
    for item in table.fields:
        if item.shortname == name:
            return item
    raise ContainerError(f"Game-data table {table.shortname} has no {name} field")


def _table(data: bytes, table: TableInfo) -> Iterable[bytes]:
    start = _record_start(table)
    for index in range(table.valid_records):
        record = data[start + index * table.record_size : start + (index + 1) * table.record_size]
        if len(record) != table.record_size:
            raise ContainerError(f"Game-data table {table.shortname} record {index} is truncated")
        yield record


def _tables(database: DatabaseInfo) -> dict[str, TableInfo]:
    return {table.shortname: table for table in database.tables}


def _decode_string(record: bytes, field: FieldInfo) -> str:
    if field.bit_offset % 8 or field.bit_depth % 8:
        raise ContainerError(f"String field {field.shortname} is not byte aligned")
    raw = record[field.bit_offset // 8 : field.bit_offset // 8 + field.bit_depth // 8]
    return raw.split(b"\x00", 1)[0].decode("utf-8", errors="replace").strip()


def _decode_huffman_name(data: bytes, base: int, tree: list[int]) -> str:
    if base < 0 or base >= len(data):
        raise ContainerError("Name offset is outside the game database")
    length = data[base]
    if length > 128 or base + 1 >= len(data):
        raise ContainerError("Name length prefix is implausible")
    output: list[int] = []
    node = 0
    bit_position = 0
    byte_position = base + 1
    guard = 0
    while len(output) < length:
        guard += 1
        if guard > length * 40 + 64 or byte_position >= len(data) or 2 * node + 1 >= len(tree):
            raise ContainerError("Huffman name exceeded decoder bounds")
        bit = (data[byte_position] >> (7 - bit_position)) & 1
        bit_position += 1
        if bit_position == 8:
            bit_position = 0
            byte_position += 1
        child = tree[2 * node + bit]
        if child < 0x100:
            node = child
        else:
            output.append(child >> 8)
            node = 0
    return bytes(output).decode("utf-8")


def _decode_names(data: bytes, table: TableInfo) -> tuple[dict[int, str], dict[str, Any]]:
    id_field = _field(table, "FuiB")
    start = _record_start(table)
    records_end = start + table.record_size * table.valid_records
    rows: list[tuple[int, int]] = []
    for record in _table(data, table):
        name_id = _read_bits(record, id_field.bit_offset, id_field.bit_depth)
        # The type-13 BGwe payload is not a normal scalar field.  Its first
        # four bytes are the records-end-relative offset; the dynamic table
        # manifest exposes the ID field but intentionally does not pretend the
        # payload is a regular 16-bit value.
        if len(record) < 4:
            raise ContainerError("BGwe record is shorter than its offset prefix")
        relative_offset = int.from_bytes(record[:4], "little")
        if relative_offset != 0xFFFFFFFF:
            rows.append((name_id, relative_offset))
    if not rows:
        raise ContainerError("BGwe contains no valid name offsets")
    minimum_offset = min(offset for _, offset in rows)
    tree_end = records_end + minimum_offset
    if minimum_offset < 2 or tree_end > len(data) or minimum_offset % 2:
        raise ContainerError("BGwe Huffman tree boundary is invalid")
    tree = [int.from_bytes(data[index : index + 2], "little") for index in range(records_end, tree_end, 2)]
    if len(tree) < 2:
        raise ContainerError("BGwe Huffman tree is too short")
    decoded: dict[int, str] = {}
    failures = 0
    for name_id, relative_offset in rows:
        try:
            value = _decode_huffman_name(data, records_end + relative_offset, tree)
        except (ContainerError, UnicodeDecodeError):
            failures += 1
            continue
        if value:
            decoded[name_id] = value
    clean_rate = len(decoded) / len(rows)
    if clean_rate < 0.90:
        raise ContainerError(f"BGwe validation rejected low clean decode rate: {clean_rate:.1%}")
    return decoded, {
        "status": "VERIFIED",
        "field_chain": "BGwe.FuiB -> type-13 payload u32 prefix -> records-end-relative Huffman payload",
        "valid_rows": len(rows),
        "failed_rows": failures,
        "clean_decode_rate": clean_rate,
        "tree_bytes": minimum_offset,
    }


def _decode_teams(data: bytes, database: DatabaseInfo) -> tuple[dict[int, str], dict[str, Any]]:
    tables = _tables(database)
    teams_table = tables.get("lyxL")
    links_table = tables.get("RrqT")
    if teams_table is None or links_table is None:
        raise ContainerError("Game database is missing lyxL or RrqT")
    id_field = _field(teams_table, "mCXg")
    name_field = _field(teams_table, "AUsv")
    link_id_field = _field(links_table, "mCXg")
    link_ids = {
        _read_bits(record, link_id_field.bit_offset, link_id_field.bit_depth)
        for record in _table(data, links_table)
    }
    decoded: dict[int, str] = {}
    placeholders = 0
    for record in _table(data, teams_table):
        team_id = _read_bits(record, id_field.bit_offset, id_field.bit_depth)
        name = _decode_string(record, name_field)
        if not name or name.startswith("*"):
            placeholders += 1
            continue
        decoded[team_id] = name
    overlap = len(set(decoded) & link_ids)
    overlap_rate = overlap / len(link_ids) if link_ids else 0.0
    if len(decoded) < 100 or overlap_rate < 0.80:
        raise ContainerError(
            f"lyxL validation rejected team mapping: {len(decoded)} names, "
            f"{overlap_rate:.1%} link overlap"
        )
    return decoded, {
        "status": "VERIFIED",
        "field_chain": "RrqT.mCXg -> lyxL.mCXg -> lyxL.AUsv",
        "link_team_ids": len(link_ids),
        "overlap_ids": overlap,
        "overlap_rate": overlap_rate,
        "placeholder_rows": placeholders,
    }


def _decode_leagues(data: bytes, database: DatabaseInfo) -> tuple[dict[int, dict[str, Any]], dict[str, Any]]:
    tables = _tables(database)
    leagues_table = tables.get("onMQ")
    bridge_table = tables.get("qdZF")
    if leagues_table is None or bridge_table is None:
        raise ContainerError("Game database is missing onMQ or qdZF")
    league_id_field = _field(leagues_table, "WDGJ")
    league_name_field = _field(leagues_table, "HEQX")
    league_key_field = _field(leagues_table, "aQrQ")

    bridge_team_id_field = _field(bridge_table, "mCXg")
    bridge_league_key_field = _field(bridge_table, "aQrQ")

    SPECIAL_UNKNOWN_KEYS = {381, 382, 383, 110, 1999, 2027, 2091, 2239, 2241, 2256, 2261, 2262}
    women_flag_field = next((f for f in leagues_table.fields if f.shortname == "SDHe"), None)

    leagues_by_key: dict[int, dict[str, Any]] = {}
    for record in _table(data, leagues_table):
        league_id = _read_bits(record, league_id_field.bit_offset, league_id_field.bit_depth)
        name = _decode_string(record, league_name_field)
        key = _read_bits(record, league_key_field.bit_offset, league_key_field.bit_depth)
        is_women = _read_bits(record, women_flag_field.bit_offset, women_flag_field.bit_depth) if women_flag_field else 0
        if name and not name.startswith("*"):
            if key in SPECIAL_UNKNOWN_KEYS:
                gender = "UNKNOWN"
            elif is_women == 1 or key in {2135, 2214, 2215, 2217, 2220, 2221, 2225}:
                gender = "WOMEN"
            else:
                gender = "MEN"
            leagues_by_key[key] = {
                "league_id": league_id,
                "league_key": key,
                "competition_key": key,
                "league_name": name,
                "gender": gender,
            }

    decoded: dict[int, dict[str, Any]] = {}
    for record in _table(data, bridge_table):
        team_id = _read_bits(record, bridge_team_id_field.bit_offset, bridge_team_id_field.bit_depth)
        key = _read_bits(record, bridge_league_key_field.bit_offset, bridge_league_key_field.bit_depth)
        if key in leagues_by_key:
            entry = dict(leagues_by_key[key])
            entry["bridge_key"] = key
            decoded[team_id] = entry
    for override_tid, override_info in VERIFIED_TEAM_OVERRIDES.items():
        if override_tid in decoded:
            decoded[override_tid]["gender"] = override_info["gender_scope"]
            decoded[override_tid]["roster_type"] = override_info["roster_type"]
            decoded[override_tid]["roster_status"] = override_info["roster_status"]

    if len(leagues_by_key) < 20 or len(decoded) < 100:
        raise ContainerError(
            f"onMQ/qdZF validation rejected league mapping: {len(leagues_by_key)} leagues, {len(decoded)} teams"
        )
    return decoded, {
        "status": "VERIFIED",
        "field_chain": "RrqT.mCXg -> qdZF.aQrQ -> onMQ.aQrQ -> onMQ.HEQX",
        "league_count": len(leagues_by_key),
        "mapped_team_count": len(decoded),
    }


def _decode_nations(data: bytes, database: DatabaseInfo) -> tuple[dict[int, dict[str, str]], dict[str, Any]]:
    tables = _tables(database)
    nations_table = tables.get("Crbb")
    if nations_table is None:
        raise ContainerError("Game database is missing Crbb")
    id_field = _field(nations_table, "LEtt")
    name_field = _field(nations_table, "zMVU")
    iso_field = _field(nations_table, "UItq")

    decoded: dict[int, dict[str, str]] = {}
    for record in _table(data, nations_table):
        nat_id = _read_bits(record, id_field.bit_offset, id_field.bit_depth)
        name = _decode_string(record, name_field)
        iso = _decode_string(record, iso_field)
        if name and not name.startswith("*"):
            decoded[nat_id] = {
                "nationality_id": nat_id,
                "nationality_name": name,
                "nationality_iso": iso,
            }

    if len(decoded) < 180:
        raise ContainerError(
            f"Crbb validation rejected nation mapping: {len(decoded)} nations (expected >= 180)"
        )
    return decoded, {
        "status": "VERIFIED",
        "field_chain": "CZUM.enmm -> Crbb.LEtt -> Crbb.zMVU / Crbb.UItq",
        "decoded_count": len(decoded),
    }


def _load_database(db_path: Path) -> tuple[bytes, DatabaseInfo]:
    data = db_path.read_bytes()
    if not data.startswith(GAME_DB_MAGIC):
        raise ContainerError("Cached game database has no fifa_ng_db signature")
    database = _parse_database(data, 0, 0)
    return data, database


def _cache_path(workspace: Path, cas_hash: str) -> Path:
    return workspace / "game_data" / f"cas_{cas_hash[:16]}.fifa_ng_db"


def _decode_game_data_players(
    data: bytes,
    tables: dict[str, TableInfo],
    names: dict[int, str],
    teams: dict[int, str],
    leagues: dict[int, dict[str, Any]],
    nations: dict[int, dict[str, str]],
    schema_id: str = "fc27-cmmgr-structural-v1",
) -> tuple[dict[str, Any], ...]:
    from datetime import date, timedelta
    from .semantic import _decode_field, _load_manifest, LILIAN_EPOCH, PLAYSTYLE_FIELDS, gk_playstyle_lists, merge_gk_playstyles

    czum = tables.get("CZUM")
    if czum is None or czum.valid_records == 0:
        return ()

    manifest = _load_manifest(schema_id)
    manifest_players = manifest.get("players", {})
    position_map = manifest.get("position_map", {})
    playstyle_map = manifest.get("playstyle_map", {})
    czum_fields = {f.shortname: f for f in czum.fields}

    # Non-career / bot / custom leagues to exclude from club assignment:
    # 2241 = 5v5 Rush League (bot goalkeepers)
    # 2256 = Rest of World Men Custom (Classic XI, Real Madrid Classic, Chelsea Classic, etc.)
    # 112 = OTP Generics, 2093 = FIFA Twist, 384 = Create Player League
    NON_CAREER_LEAGUES = {112, 2093, 2241, 2256, 2261, 2262, 384}
    links_by_player: dict[int, list[dict[str, Any]]] = {}
    rrqt = tables.get("RrqT")
    if rrqt and rrqt.valid_records > 0:
        rrqt_fields = {f.shortname: f for f in rrqt.fields}
        ykFq_f = rrqt_fields.get("ykFq")
        mCXg_f = rrqt_fields.get("mCXg")
        vjla_f = rrqt_fields.get("vjla")
        JFiY_f = rrqt_fields.get("JFiY")
        if ykFq_f and mCXg_f:
            for rec in _table(data, rrqt):
                pid = _decode_field(rec, ykFq_f)
                tid = _decode_field(rec, mCXg_f)
                pos = _decode_field(rec, vjla_f) if vjla_f else None
                num = (_decode_field(rec, JFiY_f) + 1) if JFiY_f else None

                tname = teams.get(tid)
                league_info = leagues.get(tid)
                lkey = league_info.get("league_key") if league_info else None
                if lkey in NON_CAREER_LEAGUES:
                    continue
                link = {
                    "team_id": tid,
                    "team_name": tname,
                    "team_name_status": "VERIFIED" if tname else "UNKNOWN",
                    "jersey_number": num,
                    "position_code": pos,
                    "position": position_map.get(str(pos)) if pos is not None else None,
                    "league_id": league_info["league_id"] if league_info else None,
                    "league_name": league_info["league_name"] if league_info else None,
                    "league_key": league_info["league_key"] if league_info else None,
                    "competition_key": league_info["league_key"] if league_info else None,
                    "league_status": "VERIFIED" if league_info else "UNKNOWN",
                    "league_source": "RrqT.mCXg -> qdZF.aQrQ -> onMQ.aQrQ -> onMQ.HEQX",
                    "league_provenance": "GAME_REFERENCE",
                }
                link.update(resolve_team_scope(tid, league_info))
                links_by_player.setdefault(pid, []).append(link)

        for pid_links in links_by_player.values():
            pid_links.sort(
                key=lambda l: 1 if (
                    l.get("league_name") in ("International", "International Women")
                    or l.get("league_key") in (77, 79, 2135)
                ) else 0
            )

    # Resolve each column once instead of once per player. Plain integer columns are cut out of
    # the record read as one number; text, float and out-of-range columns keep _decode_field.
    columns = []
    for code, spec in manifest_players.items():
        field = czum_fields.get(code)
        if field is None:
            continue
        transform = spec.get("transform")
        plain = (
            field.field_type != 0
            and not (field.field_type == 1 and field.bit_offset % 8 == 0 and field.bit_depth == 32)
            and field.bit_offset >= 0 and field.bit_depth >= 0
            and field.bit_offset + field.bit_depth <= czum.record_size * 8
        )
        columns.append((
            field, field.bit_offset, (1 << field.bit_depth) - 1 if plain else None,
            spec.get("name", code), transform,
            spec["map"] if isinstance(spec.get("map"), dict) else None,
            spec.get("public", True), f"CZUM.{code}" + (f" ({transform})" if transform else ""),
        ))

    players: list[dict[str, Any]] = []
    for rec in _table(data, czum):
        fields: dict[str, Any] = {}
        field_evidence: dict[str, dict[str, Any]] = {}
        field_status: dict[str, str] = {}

        record_bits = int.from_bytes(rec, "little")
        for field, bit_offset, mask, name, transform, value_map, public, source in columns:
            val = _decode_field(rec, field) if mask is None else (record_bits >> bit_offset) & mask
            if transform == "plus_one":
                mapped = val + 1 if isinstance(val, int) else val
            elif transform == "plus_thirty":
                mapped = val + 30 if isinstance(val, int) else val
            elif transform == "plus_one_hundred_thirty":
                mapped = val + 130 if isinstance(val, int) else val
            elif transform == "minus_one":
                mapped = val - 1 if (isinstance(val, int) and val > 0) else None
            else:
                mapped = val
            if value_map is not None:
                mapped = value_map.get(str(val), mapped)
            if public:
                fields[name] = mapped
                field_status[name] = "VERIFIED"
                field_evidence[name] = {
                    "value": mapped,
                    "status": "VERIFIED",
                    "source": source,
                    "provenance": "GAME_REFERENCE",
                }
            else:
                fields[name] = mapped

        bdate_lilian = fields.get("birthdate_lilian_day")
        if isinstance(bdate_lilian, int) and bdate_lilian > 0:
            try:
                bdate = (LILIAN_EPOCH + timedelta(days=bdate_lilian)).isoformat()
                fields["birthdate"] = bdate
                field_status["birthdate"] = "COMPUTED"
                field_evidence["birthdate"] = {
                    "value": bdate,
                    "status": "COMPUTED",
                    "source": "CZUM.WVIU (Lilian day to ISO date)",
                    "provenance": "GAME_REFERENCE_DERIVED",
                }
            except (OverflowError, ValueError):
                pass

        for k in ("preferred_position_1", "preferred_position_2", "preferred_position_3", "preferred_position_4"):
            v = fields.get(k)
            lbl = position_map.get(str(v)) if v is not None else None
            fields[f"{k}_label"] = lbl
            field_status[f"{k}_label"] = "VERIFIED" if lbl else "UNKNOWN"
            field_evidence[f"{k}_label"] = {
                "value": lbl,
                "status": "VERIFIED" if lbl else "UNKNOWN",
                "source": f"schemas/{schema_id[:4]}_fields.json position_map",
                "provenance": "GAME_REFERENCE_DERIVED",
            }

        playstyle_mask = fields.get("playstyle_mask")
        if isinstance(playstyle_mask, int) and playstyle_mask >= 0:
            playstyle_count = playstyle_mask.bit_count()
            if playstyle_count <= 7:
                fields["playstyle_count"] = playstyle_count
                field_status["playstyle_count"] = "VERIFIED"
                field_evidence["playstyle_count"] = {
                    "value": playstyle_count,
                    "status": "VERIFIED",
                    "source": PLAYSTYLE_FIELDS["playstyle_count"]["source"],
                    "provenance": "GAME_REFERENCE_DERIVED",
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
                        "provenance": "GAME_REFERENCE_DERIVED",
                    }
                    for b in standard_slots
                ]
                field_evidence["playstyles"] = {
                    "value": fields["playstyles"],
                    "status": "VERIFIED" if all(str(b) in playstyle_map for b in standard_slots) else "UNKNOWN",
                    "source": PLAYSTYLE_FIELDS["playstyles"]["source"],
                    "provenance": "GAME_REFERENCE_DERIVED",
                }

        playstyle_plus_mask = fields.get("playstyle_plus_mask")
        if isinstance(playstyle_plus_mask, int) and playstyle_plus_mask >= 0:
            has_plus = playstyle_plus_mask != 0
            fields["has_playstyle_plus"] = has_plus
            field_status["has_playstyle_plus"] = "VERIFIED"
            field_evidence["has_playstyle_plus"] = {
                "value": has_plus,
                "status": "VERIFIED",
                "source": PLAYSTYLE_FIELDS["has_playstyle_plus"]["source"],
                "provenance": "GAME_REFERENCE_DERIVED",
            }
            plus_slots = [b for b in range(30) if (playstyle_plus_mask >> b) & 1]
            fields["playstyles_plus"] = [
                {
                    "slot": b,
                    "kind": "plus",
                    "name": playstyle_map.get(str(b), {}).get("plus_name", playstyle_map.get(str(b), {}).get("name")),
                    "category": playstyle_map.get(str(b), {}).get("category"),
                    "label_tr": playstyle_map.get(str(b), {}).get("plus_label_tr", playstyle_map.get(str(b), {}).get("label_tr")),
                    "status": "VERIFIED" if str(b) in playstyle_map else "UNKNOWN",
                    "provenance": "GAME_REFERENCE_DERIVED",
                }
                for b in plus_slots
            ]
            field_evidence["playstyles_plus"] = {
                "value": fields["playstyles_plus"],
                "status": "VERIFIED" if all(str(b) in playstyle_map for b in plus_slots) else "UNKNOWN",
                "source": PLAYSTYLE_FIELDS["playstyles_plus"]["source"],
                "provenance": "GAME_REFERENCE_DERIVED",
            }

        gk_standard, gk_plus = gk_playstyle_lists(
            fields.get("preferred_position_1"), fields.get("gk_trait_mask"), fields.get("gk_playstyle_plus_mask"), manifest.get("gk_playstyle_map"))
        merge_gk_playstyles(fields, field_evidence, gk_standard, gk_plus)

        nat_id = fields.get("nationality_id")
        if nat_id in nations:
            nat_info = nations[nat_id]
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

        fname_id = fields.get("first_name_id")
        lname_id = fields.get("last_name_id")
        cname_id = fields.get("common_name_id")
        fn = names.get(fname_id) if fname_id else None
        ln = names.get(lname_id) if lname_id else None
        cn = names.get(cname_id) if cname_id else None
        display_name = cn or (f"{fn or ''} {ln or ''}".strip() or None) or "Unknown Player"

        pid = fields.get("player_id")
        plinks = links_by_player.get(pid, [])

        player_obj = {
            "player_id": pid,
            "display_name": display_name,
            "name_status": "VERIFIED" if (fn or ln or cn) else "UNKNOWN",
            "first_name": fn,
            "last_name": ln,
            "common_name": cn,
            "first_name_id": fname_id,
            "last_name_id": lname_id,
            "common_name_id": cname_id,
            "fields": fields,
            "field_status": field_status,
            "field_evidence": field_evidence,
            "links": plinks,
            "gender_scope": "UNKNOWN",
        }

        if plinks:
            primary = plinks[0]
            field_status["team_name"] = primary.get("team_name_status", "UNKNOWN")
            field_status["league"] = primary.get("league_status", "UNKNOWN")
            field_status["gender"] = primary.get("gender_status", "UNKNOWN")
            player_obj["gender_scope"] = primary.get("gender_scope", "UNKNOWN")
            if "roster_type" in primary:
                player_obj["roster_type"] = primary["roster_type"]
                player_obj["roster_status"] = primary.get("roster_status", "UNKNOWN")

        players.append(player_obj)

    return tuple(players)


def load_game_data(game_dir: Path | None, workspace: Path, *, force: bool = False) -> GameDataBundle:
    """Discover, cache and validate the installed static FC26 game database."""
    root = find_game_dir(game_dir)
    db_path = root / "data" / "db" / "fifa_ng_db.db"
    if not db_path.is_file():
        raise ContainerError(f"Pre-extracted DB not found: {db_path}")
        
    data, database = _load_database(db_path)
    tables = _tables(database)
    if not {"BGwe", "lyxL", "RrqT", "qdZF", "onMQ", "Crbb"}.issubset(tables):
        raise ContainerError("Required tables missing from fifa_ng_db.db")
        
    names, name_validation = _decode_names(data, tables["BGwe"])
    teams, team_validation = _decode_teams(data, database)
    leagues, league_validation = _decode_leagues(data, database)
    nations, nation_validation = _decode_nations(data, database)
    players: tuple[dict[str, Any], ...] = ()
    if "CZUM" in tables:
        players = _decode_game_data_players(data, tables, names, teams, leagues, nations)
        
    source = GameDataSource(
        game_dir=str(root), cas_path="direct_extract", cas_sha256="N/A",
        db_path=str(db_path), db_sha256=_sha256(db_path), db_size=len(data),
        table_count=database.table_count, oodle_path="N/A", oodle_sha256="N/A",
    )
    result = GameDataBundle(
        source, names, teams, name_validation, team_validation,
        leagues, league_validation, nations, nation_validation,
        players=players,
    )
    
    workspace = workspace.expanduser().resolve()
    metadata_path = workspace / "game_data" / "metadata.json"
    metadata_path.parent.mkdir(parents=True, exist_ok=True)
    metadata_path.write_text(json.dumps(result.to_report(), indent=2), encoding="utf-8")
    
    return result


def enrich_semantic(semantic_payload: dict[str, Any], game_data: GameDataBundle) -> dict[str, Any]:
    """Attach reference labels to an extracted semantic payload in-place."""

    is_fc27 = "fc27" in semantic_payload.get("schema_id", "")

    for player in semantic_payload.get("players", []):
        field_status = player.setdefault("field_status", {})
        field_evidence = player.setdefault("field_evidence", {})
        name_ids = {
            "first_name_id": player.get("first_name_id"),
            "last_name_id": player.get("last_name_id"),
            "common_name_id": player.get("common_name_id"),
        }
        identity = resolve_player_identity(
            name_ids,
            game_data.names,
            game_data_sha256=game_data.source.db_sha256,
            adapter=FC27_ADAPTER if is_fc27 else FC26_ADAPTER,
        )
        apply_identity(player, identity)
        for link in player.get("links", []):
            team_id = link.get("team_id")
            label = game_data.teams.get(team_id)
            if label:
                link["team_name"] = label
                link["team_name_status"] = "VERIFIED"
            else:
                link["team_name_status"] = "UNKNOWN"
            league_info = game_data.leagues.get(team_id)
            if league_info:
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
            
            scope_res = resolve_team_scope(team_id, league_info)
            link.update(scope_res)

        field_status["team_name"] = "VERIFIED" if player.get("links") and all(
            link.get("team_name_status") == "VERIFIED" for link in player["links"]
        ) else "UNKNOWN"

        primary_link = player.get("links", [])[0] if player.get("links") else None
        if primary_link and primary_link.get("league_status") == "VERIFIED":
            field_status["league"] = "VERIFIED"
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
            field_status["league"] = "UNKNOWN"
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
            field_status["gender"] = "COMPUTED"
            field_evidence["gender"] = {
                "value": primary_link["gender"],
                "status": "COMPUTED",
                "league_key": primary_link.get("league_key"),
                "competition_key": primary_link.get("competition_key"),
                "source": primary_link["gender_source"],
                "provenance": primary_link.get("gender_provenance", "GAME_REFERENCE_DERIVED"),
            }
            player["gender_scope"] = primary_link["gender"]
        else:
            field_status["gender"] = "UNKNOWN"
            field_evidence["gender"] = {
                "value": None,
                "status": "UNKNOWN",
                "league_key": primary_link.get("league_key") if primary_link else None,
                "competition_key": primary_link.get("competition_key") if primary_link else None,
                "source": primary_link.get("gender_source", "No verified gender field in save; league is generic/unmapped") if primary_link else "No verified gender field in save; unmapped team link",
                "provenance": primary_link.get("gender_provenance", "SAVE") if primary_link else "SAVE",
            }
            player["gender_scope"] = "UNKNOWN"

        if primary_link and "roster_type" in primary_link:
            player["roster_type"] = primary_link["roster_type"]
            player["roster_status"] = primary_link.get("roster_status", "UNKNOWN")

        fields = player.setdefault("fields", {})
        nat_id = fields.get("nationality_id")
        if nat_id is not None and nat_id in game_data.nations:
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
    for player in semantic_payload.get("players", []):
        parent_id = player.get("parent_club_id_from_loan")
        if parent_id is not None and parent_id in game_data.teams:
            player["parent_club_name_from_loan"] = game_data.teams[parent_id]
            if "parent_club_id" in player.get("field_evidence", {}):
                player["field_evidence"]["parent_club_id"]["team_name"] = game_data.teams[parent_id]
        else:
            player["parent_club_name_from_loan"] = None

    semantic_payload["name_resolution"] = "verified_installed_game_data"
    semantic_payload["team_resolution"] = "verified_installed_game_data"
    semantic_payload["league_resolution"] = "verified_installed_game_data"
    semantic_payload["nationality_resolution"] = "verified_installed_game_data"
    semantic_payload["game_data"] = game_data.to_report()
    return semantic_payload
