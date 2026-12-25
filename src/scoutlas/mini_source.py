"""Read-only, hash-bound historical projection for the scratch mini audit.

This is not an importer. Existing immutable saves and their history rows are
compared; date policy is applied in memory, never repaired in history.
"""
from __future__ import annotations

from collections import Counter, OrderedDict, defaultdict
from dataclasses import dataclass, field
import hashlib
from pathlib import Path
import sqlite3
import threading

from .container import SnapshotInfo, analyze_snapshot
from .history import _snapshot_rows
from .mini_loan import loan_membership_projection
from .mini_projection import FieldState, project_players
from .save_scanner import SaveHeaderInfo, read_save_header
from .storage import read_shared
from .semantic import _table_records


@dataclass
class ParsedMiniSource:
    """Memory-only parser result. Full report never enters mini storage."""
    sha256: str
    header: SaveHeaderInfo
    players: dict[int, dict[str, FieldState]]
    diagnostics: list[dict]
    semantic_report: dict
    structural_status: str
    managed_club: dict | None = None


def load_reference_cache(metadata_path: Path):
    """Read/hash-validate the existing reference DB without updating its cache."""
    import json
    from .game_data import (GameDataSource, GameDataBundle, _load_database, _tables,
        _decode_names, _decode_teams, _decode_leagues, _decode_nations)
    meta = json.loads(metadata_path.read_text(encoding="utf-8"))
    source = GameDataSource(**meta["source"])
    path = Path(source.db_path)
    data, database = _load_database(path)
    if hashlib.sha256(data).hexdigest() != source.db_sha256 or len(data) != source.db_size:
        raise ValueError("REFERENCE_HASH_MISMATCH")
    names, nv = _decode_names(data, _tables(database)["BGwe"])
    teams, tv = _decode_teams(data, database)
    leagues, lv = _decode_leagues(data, database)
    nations, cv = _decode_nations(data, database)
    return GameDataBundle(source, names, teams, nv, tv, leagues, lv, nations, cv)


def _fc27_parsed(source_path: Path) -> ParsedMiniSource:
    """FC27 two-tier read: six-field projection for everyone, full rows for the managed club."""
    from dataclasses import replace
    from .fc27_mini import parse_fc27_mini
    source = Path(source_path)
    parsed = parse_fc27_mini(source)
    header = replace(parsed.header, path=str(source), filename=source.name)
    club = {"club_id": parsed.managed_club_id, "source_sha256": parsed.sha256,
            "source_path": str(source), "proof": parsed.managed_proof}
    return ParsedMiniSource(
        parsed.sha256, header, parsed.players, parsed.diagnostics,
        {"fc27": True, "career_date": parsed.career_date, "managed_full": parsed.managed_full, "ratings": parsed.ratings},
        "structure_supported", club)


def load_save_projection(
    source_path: Path,
    scratch_workspace: Path,
    reference,
    *,
    allow_persistent_workspace: bool = False,
) -> ParsedMiniSource:
    """Use the canonical copy/scanner/parser/enrichment path.

    Scratch remains the default for audit callers.  The production Mini Update
    writer may explicitly opt into the user's persistent workspace; the source
    is still copied and hash-bound by :func:`snapshot_file` before parsing.
    """
    import os
    from .container import snapshot_file
    from .semantic import extract_semantic
    from .game_data import enrich_semantic
    from .workspace import default_workspace
    root = (Path(os.environ["LOCALAPPDATA"]) / "Scoutlas" / "scratch").resolve()
    workspace = scratch_workspace.resolve()
    if allow_persistent_workspace:
        persistent_roots = {(Path(os.environ["LOCALAPPDATA"]) / name).resolve()
                            for name in ("Scoutlas", "Scoutlas-27", "Scoutlas-Neon-27")}
        # Portable installs keep their data beside the app; require_production accepts the same root.
        persistent_roots.add(default_workspace().resolve())
        if workspace not in persistent_roots:
            raise ValueError("PERSISTENT_WORKSPACE_REQUIRED")
    elif workspace == root or not workspace.is_relative_to(root):
        raise ValueError("SCRATCH_ONLY: source projection workspace")
    snapshot = snapshot_file(source_path, workspace)
    path = Path(snapshot.snapshot_path)
    header = read_save_header(path)
    if header.error:
        raise ValueError(f"SOURCE_HEADER_UNREADABLE:{header.error}")
    if header.game_version == "fc27":
        return _fc27_parsed(path)
    structural = analyze_snapshot(snapshot)
    if structural.status != "structure_supported":
        raise ValueError("BLOCKED_UNSUPPORTED_SOURCE_SCHEMA")
    semantic = enrich_semantic(extract_semantic(snapshot, structural), reference)
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != snapshot.source_sha256:
        raise ValueError("SOURCE_CHANGED_DURING_PROJECTION")
    proof, diagnostics = loan_membership_projection(data, structural,
        [p["player_id"] for p in semantic["players"] if type(p.get("player_id")) is int])
    players, duplicates = project_players(semantic["players"], verified_save_links=True, loan_proofs=proof)
    if hashlib.sha256(read_shared(source_path)).hexdigest() != snapshot.source_sha256:
        raise ValueError("ORIGINAL_SOURCE_CHANGED_DURING_PROJECTION")
    return ParsedMiniSource(snapshot.source_sha256, header, players,
        diagnostics + duplicates, semantic, structural.status)


def load_save_preview_projection(source_path: Path, reference) -> ParsedMiniSource:
    """Parse only an atomically copied, hash-verified ephemeral save.

    No persistent import, snapshot, patch or review is created. The original
    save is never used by semantic readers and is rechecked before returning.
    """
    from dataclasses import replace
    from tempfile import TemporaryDirectory
    from .container import snapshot_file
    from .semantic import extract_semantic
    from .game_data import enrich_semantic

    source = Path(source_path).expanduser().resolve(strict=True)
    with TemporaryDirectory(prefix="scoutlas-mini-preview-") as directory:
        snapshot = snapshot_file(source, Path(directory), durable=False)
        copied = Path(snapshot.snapshot_path)
        header = read_save_header(copied)
        if header.error:
            raise ValueError(f"SOURCE_HEADER_UNREADABLE:{header.error}")
        if header.game_version == "fc27":
            return _fc27_parsed(source)
        structural = analyze_snapshot(snapshot)
        if structural.status != "structure_supported":
            raise ValueError("BLOCKED_UNSUPPORTED_SOURCE_SCHEMA")
        semantic = enrich_semantic(extract_semantic(snapshot, structural), reference)
        proof, diagnostics = loan_membership_projection(copied.read_bytes(), structural,
            [p["player_id"] for p in semantic["players"] if type(p.get("player_id")) is int])
        players, duplicates = project_players(semantic["players"], verified_save_links=True, loan_proofs=proof)
        if hashlib.sha256(read_shared(source)).hexdigest() != snapshot.source_sha256:
            raise ValueError("SOURCE_CHANGED_DURING_PREVIEW")
        from .managed_club import resolve_managed_club_data
        managed_club = resolve_managed_club_data(copied.read_bytes(), structural)
        managed_club.update(source_sha256=snapshot.source_sha256, source_path=str(source))
        return ParsedMiniSource(snapshot.source_sha256, replace(header, path=str(source), filename=source.name),
            players, diagnostics + duplicates, semantic, structural.status, managed_club)


# The baseline snapshot is immutable, and preview + apply both project it (~8 s each): keep the two most recent results.
_HISTORICAL_CACHE: "OrderedDict[tuple, HistoricalProjection]" = OrderedDict()
_HISTORICAL_LOCK = threading.Lock()


def _historical_copy(value: "HistoricalProjection") -> "HistoricalProjection":
    import copy
    import dataclasses
    return dataclasses.replace(
        value, header=copy.copy(value.header),
        players={pid: dict(fields) for pid, fields in value.players.items()},   # FieldState is frozen
        diagnostics=copy.deepcopy(value.diagnostics), ratings=dict(value.ratings))


def clear_caches() -> None:
    with _HISTORICAL_LOCK:
        _HISTORICAL_CACHE.clear()


@dataclass
class HistoricalProjection:
    snapshot_id: int
    career_id: int
    branch_id: int
    sha256: str
    header: SaveHeaderInfo
    players: dict[int, dict[str, FieldState]]
    diagnostics: list[dict]
    db_date: str | None
    db_date_status: str
    ratings: dict = field(default_factory=dict)   # player_id -> (OVR, POT) read from the stored snapshot rows


def load_mini_roster_evidence(connection, snapshot_id, career_id, branch_id):
    """Revalidate current contract admission from the immutable mini source.

    Contracts are scope evidence only, never new persisted mini fields or
    proof of ownership. No installed-game enrichment or world-player decode.
    """
    columns = {r[1] for r in connection.execute('PRAGMA table_info(mini_updates)')}
    if 'projection_version' not in columns:
        return {}
    row = connection.execute(
        'SELECT source_path,source_sha256,patch_date FROM mini_updates WHERE previous_snapshot_id=? '
        "AND career_id=? AND branch_id=? AND status='APPLIED' AND projection_version='mini-projection-v1' "
        "AND patch_date_status='VERIFIED' ORDER BY patch_date DESC,mini_update_id DESC LIMIT 1",
        (snapshot_id, career_id, branch_id)).fetchone()
    if not row:
        return {}
    path = Path(row[0])
    try:
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != row[1]:
            return {}
        structural = analyze_snapshot(SnapshotInfo(str(path), str(path), len(data), len(data), row[1], row[1]))
        if structural.status != 'structure_supported':
            return {}
        tables = [t for db in structural.databases for t in db.tables if t.shortname == 'DvsP']
        if len(tables) != 1:
            return {}
        records = list(_table_records(data, tables[0]))
        counts = Counter(r.get('ykFq') for r in records)
        return {r['ykFq']: {'contract_club_id': r['mCXg'], 'status': 'VERIFIED',
                            'source': 'SAVE|DvsP.mCXg', 'source_sha256': row[1], 'source_date': row[2]}
                for r in records if counts[r.get('ykFq')] == 1 and type(r.get('mCXg')) is int}
    except (OSError, ValueError):
        return {}


_DISK_CACHE_VERSION = "mini-hist-disk-v1"
_TUPLE_FIELDS = {"team_id", "league_id"}


def _disk_cache_path(connection: sqlite3.Connection, snapshot_id: int, sha: str) -> Path | None:
    try:
        db_row = connection.execute("PRAGMA database_list").fetchone()
        if not db_row or not db_row[2]:
            return None
        db_path = Path(db_row[2]).resolve()
        # Only cache beside persistent history DBs (under <workspace>/db/history.sqlite)
        if db_path.parent.name.lower() != "db":
            return None
        cache_dir = db_path.parent.parent / "cache"
        return cache_dir / f"{_DISK_CACHE_VERSION}_{snapshot_id}_{sha[:16]}.json.gz"
    except Exception:
        return None


def _encode_historical_disk(cache_key: tuple, result: HistoricalProjection) -> bytes:
    import gzip, json
    players_out = {}
    for pid, fields in result.players.items():
        players_out[str(pid)] = {
            fname: [
                list(fs.value) if isinstance(fs.value, tuple) else fs.value,
                fs.presence,
                fs.confidence,
                list(fs.provenance),
            ]
            for fname, fs in fields.items()
        }
    ratings_out = {str(pid): [pair[0], pair[1]] for pid, pair in (result.ratings or {}).items()}
    payload = {
        "version": _DISK_CACHE_VERSION,
        "key": list(cache_key),
        "players": players_out,
        "diagnostics": result.diagnostics,
        "ratings": ratings_out,
    }
    return gzip.compress(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"), compresslevel=4)


def _load_historical_disk(cache_path: Path, cache_key: tuple, header: SaveHeaderInfo, meta: dict, sha: str) -> HistoricalProjection | None:
    import gzip, json
    try:
        if not cache_path.is_file():
            return None
        payload = json.loads(gzip.decompress(cache_path.read_bytes()).decode("utf-8"))
        if payload.get("version") != _DISK_CACHE_VERSION or tuple(payload.get("key") or ()) != cache_key:
            return None
        players: dict[int, dict[str, FieldState]] = {}
        for pid_s, fdict in payload["players"].items():
            pid = int(pid_s)
            players[pid] = {
                fname: FieldState(
                    tuple(raw[0]) if (fname in _TUPLE_FIELDS and isinstance(raw[0], list)) else raw[0],
                    raw[1],
                    raw[2],
                    tuple(raw[3]),
                )
                for fname, raw in fdict.items()
            }
        ratings = {int(pid_s): (pair[0], pair[1]) for pid_s, pair in (payload.get("ratings") or {}).items()}
        return HistoricalProjection(
            int(cache_key[0]), meta["career_id"], meta["branch_id"], sha,
            header, players, list(payload.get("diagnostics") or []),
            meta["career_date"], meta["career_date_status"], ratings,
        )
    except Exception:
        return None


def load_historical_projection(connection: sqlite3.Connection, snapshot_id: int) -> HistoricalProjection:
    cursor = connection.execute("SELECT * FROM snapshots WHERE snapshot_id=?", (snapshot_id,))
    row = cursor.fetchone()
    if row is None:
        raise ValueError("Missing historical snapshot")
    meta = dict(zip([d[0] for d in cursor.description], row))
    path = Path(meta["snapshot_path"]).resolve(strict=True)
    before = path.stat()
    data = path.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    if sha != meta["source_sha256"]:
        raise ValueError("SOURCE_HASH_MISMATCH")
    info = SnapshotInfo(str(path), str(path), len(data), len(data), sha, sha)
    header = read_save_header(path)
    is_fc27 = header.game_version == "fc27" or meta.get("schema_version") == "fc27-cmmgr-structural-v1"
    structural = None if is_fc27 else analyze_snapshot(info)
    if structural is not None and structural.status != "structure_supported":
        raise ValueError("UNSUPPORTED_SOURCE_SCHEMA")
    if header.error or header.calendar_date_status != "VERIFIED" or not header.valid_in_game_date:
        raise ValueError("MANUAL_REVIEW: source identity/date unavailable")
    cache_key = (snapshot_id, sha, meta["career_id"], meta["branch_id"], meta["career_date"], meta["career_date_status"])
    with _HISTORICAL_LOCK:
        cached = _HISTORICAL_CACHE.get(cache_key)
        if cached is not None:
            _HISTORICAL_CACHE.move_to_end(cache_key)
    if cached is not None:
        return _historical_copy(cached)
    disk_path = _disk_cache_path(connection, snapshot_id, sha)
    if disk_path is not None:
        disk_hit = _load_historical_disk(disk_path, cache_key, header, meta, sha)
        if disk_hit is not None:
            with _HISTORICAL_LOCK:
                _HISTORICAL_CACHE[cache_key] = disk_hit
                while len(_HISTORICAL_CACHE) > 2:
                    _HISTORICAL_CACHE.popitem(last=False)
            return _historical_copy(disk_hit)
    rows = list(_snapshot_rows(connection, snapshot_id).values())
    from .mini_ratings import ratings_from_players
    stored_ratings = ratings_from_players(rows)
    tables = [] if is_fc27 else [t for db in structural.databases for t in db.tables]
    def unique(name):
        found = [t for t in tables if t.shortname == name]
        if len(found) != 1:
            raise ValueError(f"Ambiguous {name} source")
        return found[0]
    is_fc27 = is_fc27 or not any(t.shortname == "RrqT" for t in tables)
    if not is_fc27:
        contracts = Counter((r["ykFq"], r["qvmK"]) for r in _table_records(data, unique("CZUM")))
        if contracts != Counter((r["player_id"], r["fields"].get("contract_year")) for r in rows):
            raise ValueError("RAW_HISTORY_CONTRACT_MISMATCH")
        teams = defaultdict(set)
        for r in _table_records(data, unique("RrqT")):
            teams[r["ykFq"]].add(r["mCXg"])
        for r in rows:
            if teams[r["player_id"]] != {link["team_id"] for link in r["links"]}:
                raise ValueError("RAW_HISTORY_TEAM_MISMATCH")
    if is_fc27:
        from .fc27_mini import _loan_proofs
        from .fc27_mini import club_links_only
        proof, diagnostics = _loan_proofs(rows), []
        rows = club_links_only(rows)
    else:
        proof, diagnostics = loan_membership_projection(data, structural, [r["player_id"] for r in rows])
    players, duplicates = project_players(rows, verified_save_links=True, loan_proofs=proof)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or hashlib.sha256(path.read_bytes()).hexdigest() != sha:
        raise ValueError("SOURCE_CHANGED_DURING_READ")
    result = HistoricalProjection(snapshot_id, meta["career_id"], meta["branch_id"], sha,
        header, players, diagnostics + duplicates, meta["career_date"], meta["career_date_status"], stored_ratings)
    if disk_path is not None:
        try:
            disk_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = disk_path.with_suffix(".tmp")
            tmp.write_bytes(_encode_historical_disk(cache_key, result))
            tmp.replace(disk_path)
        except OSError:
            pass
    with _HISTORICAL_LOCK:
        _HISTORICAL_CACHE[cache_key] = result
        while len(_HISTORICAL_CACHE) > 2:
            _HISTORICAL_CACHE.popitem(last=False)
    return _historical_copy(result)
