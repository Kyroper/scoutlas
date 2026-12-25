"""One source-derived roster rule; no tenure, names or player-specific rules."""
from __future__ import annotations

from collections import Counter, OrderedDict, defaultdict
from copy import deepcopy
import hashlib
import json
import os
import threading
from pathlib import Path
from threading import RLock

from .container import SnapshotInfo, analyze_snapshot
from .semantic import _table_records

YOUTH_POOL_TEAM_ID = 112263
RULE_VERSION = "rrqt-dvsp-v1"
_cache = OrderedDict()
_lock = RLock()

# The FC27 proof needs a full decode of the save (~6-10 s). It is a pure function of the save's bytes, so the result is
# also kept on disk, keyed by the file's SHA-256. Bump the version whenever fc27_save.fc27_managed_club_proof changes.
FC27_PROOF_CACHE_VERSION = "fc27-emmj-v1"
# The facts outlive the save copy they came from: a superseded copy may be cleaned once its facts are stored.
_persist_dir: Path | None = None
_legacy_dir: Path | None = None
USAGE_FACTS_VERSION = "fc27-tthg-v1"


def configure_persistent_cache(directory, legacy=None) -> None:
    """Directory for derived, hash-keyed results (never for user saves). ``None`` turns the on-disk store off."""
    global _persist_dir, _legacy_dir
    _persist_dir = Path(directory) if directory else None
    _legacy_dir = Path(legacy) if legacy else None


def _fact_file(directory: Path | None, kind: str, sha: str):
    if directory is None or len(sha) != 64 or not all(c in "0123456789abcdef" for c in sha):
        return None
    return directory / f"{kind}_{sha}.json"


def _write_fact(path: Path, payload) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(f".{threading.get_ident()}.tmp")     # two requests may store the same fact
        temporary.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        os.replace(temporary, path)
    except (OSError, TypeError, ValueError):
        pass


def _persist_load(sha: str):
    for directory in (_persist_dir, _legacy_dir):
        path = _fact_file(directory, f"managed_club_{FC27_PROOF_CACHE_VERSION}", sha)
        if path is None:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        proof = data.get("proof") if isinstance(data, dict) else None
        if (isinstance(proof, dict) and data.get("sha256") == sha and data.get("version") == FC27_PROOF_CACHE_VERSION
                and proof.get("status") == "VERIFIED_CANDIDATE"):
            if directory is _legacy_dir:
                _persist_store(sha, proof)
            return proof
    return None


def load_match_usage_facts(sha: str):
    """Match rows stored earlier for exactly these save bytes, or None."""
    path = _fact_file(_persist_dir, "match_usage", sha)
    if path is None:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("sha256") != sha or data.get("version") != USAGE_FACTS_VERSION:
            return None
        return [(int(pid), day, int(mins), int(rating), int(pos)) for pid, day, mins, rating, pos in data["rows"]]
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def store_match_usage_facts(sha: str, rows) -> None:
    path = _fact_file(_persist_dir, "match_usage", sha)
    if path is not None and rows is not None:
        _write_fact(path, {"version": USAGE_FACTS_VERSION, "sha256": sha, "rows": [list(row) for row in rows]})


def match_usage_rows(source_path, source_sha256: str):
    """Match rows of one hash-checked save copy; None when they cannot be read from it."""
    stored = load_match_usage_facts(source_sha256)
    if stored is not None:
        return stored
    from .fc27_save import load_payload_bytes, read_match_usage_rows
    try:
        raw = Path(source_path).read_bytes()
    except OSError:
        return None
    if hashlib.sha256(raw).hexdigest() != source_sha256:
        return None
    payload = load_payload_bytes(raw)
    rows = read_match_usage_rows(payload) if payload is not None else None
    store_match_usage_facts(source_sha256, rows)
    return rows


def preserve_facts(source_path, source_sha256: str) -> bool:
    """Store everything later screens read from this copy. True only when all of it can be read back."""
    proof = resolve_managed_club_source(source_path, source_sha256)
    if proof.get("status") != "VERIFIED_CANDIDATE" or _persist_load(source_sha256) is None:
        return False
    rows = match_usage_rows(source_path, source_sha256)
    return rows is not None and load_match_usage_facts(source_sha256) == [tuple(row) for row in rows]


def _persist_store(sha: str, proof) -> None:
    path = _fact_file(_persist_dir, f"managed_club_{FC27_PROOF_CACHE_VERSION}", sha)
    if path is None or not isinstance(proof, dict) or proof.get("status") != "VERIFIED_CANDIDATE":
        return
    _write_fact(path, {"version": FC27_PROOF_CACHE_VERSION, "sha256": sha, "proof": proof})


def _known_fc27_proof(sha: str):
    with _lock:
        cached = deepcopy(_cache.get(("fc27", sha)))
    if cached is None:
        cached = deepcopy(_persist_load(sha))
        if cached is not None:
            _remember(sha, cached)
    return cached


def _remember(sha: str, proof) -> None:
    with _lock:
        _cache[("fc27", sha)] = deepcopy(proof)
        if len(_cache) > 32:
            _cache.popitem(last=False)


def remember_fc27_proof(sha: str, proof) -> None:
    """Seed both caches with a proof that was just computed from exactly these bytes (Mini Update parse)."""
    if not isinstance(proof, dict) or proof.get("status") != "VERIFIED_CANDIDATE":
        return
    _remember(sha, proof)
    _persist_store(sha, proof)


def resolve_managed_club_records(team_rows, contract_rows, identity_counts=None):
    """Apply the same rule to validated records in full saves and previews.

    A unique senior contract club needs a nonempty team/contract intersection.
    Contract retention at another team does NOT establish an active loan.
    Synthetic record checks exercise this function, not a parallel algorithm.
    """
    links = defaultdict(set)
    for row in team_rows:
        pid, tid = row.get("ykFq"), row.get("mCXg")
        if type(pid) is int and type(tid) is int and tid > 0:
            links[pid].add(tid)
    rows = list(contract_rows)
    counts = Counter(row.get("ykFq") for row in rows)
    clubs = {row["mCXg"] for row in rows if type(row.get("mCXg")) is int and row["mCXg"] > 0}
    contracts = {row["ykFq"]: row["mCXg"] for row in rows
                 if type(row.get("ykFq")) is int and type(row.get("mCXg")) is int
                 and row["mCXg"] > 0 and counts[row["ykFq"]] == 1}
    identity_counts = identity_counts if identity_counts is not None else Counter({pid: 1 for pid in links})
    conflicts = sorted(pid for pid in contracts if identity_counts.get(pid, 0) != 1)
    conflict_ids = set(conflicts)
    usable = {pid: club for pid, club in contracts.items() if pid not in conflict_ids}
    candidates = sorted(club for club in clubs if club != YOUTH_POOL_TEAM_ID)
    youth = sorted(pid for pid, club in usable.items()
                   if club == YOUTH_POOL_TEAM_ID and club in links[pid])
    result = {
        "status": "UNKNOWN", "confidence": "UNKNOWN", "club_id": None,
        "rule_version": RULE_VERSION, "senior_candidate_ids": candidates,
        "current_senior_player_ids": [], "current_youth_player_ids": youth,
        "contract_clubs_by_player": contracts, "identity_conflict_ids": conflicts,
        "team_ids_by_player": {pid: sorted(links[pid]) for pid in contracts},
        "provenance": "SAVE|RrqT.ykFq/mCXg + DvsP.ykFq/mCXg",
        "validation_limit": "Job-change behavior checked synthetically; real job-change save not available.",
    }
    if len(candidates) != 1:
        result.update(status="AMBIGUOUS" if candidates else "UNKNOWN",
                      reason="AMBIGUOUS_SENIOR_CONTRACT_CLUBS" if candidates else "NO_SENIOR_CONTRACT_CLUB")
        return result
    club = candidates[0]
    senior = sorted(pid for pid, contract in usable.items() if contract == club and club in links[pid])
    if not senior:
        result["reason"] = "NO_RRQT_DVSP_SENIOR_INTERSECTION"
        return result
    result.update(status="VERIFIED_CANDIDATE", confidence="COMPUTED", club_id=club,
                  current_senior_player_ids=senior, reason=None)
    return result


def resolve_managed_club_data(data, structural):
    tables = defaultdict(list)
    for database in structural.databases:
        for table in database.tables:
            tables[table.shortname].append(table)
    if structural.status != "structure_supported" or any(len(tables[name]) != 1 for name in ("RrqT", "DvsP", "CZUM")):
        return {"status": "UNKNOWN", "club_id": None, "reason": "SOURCE_SCHEMA_OR_TABLE_AMBIGUOUS"}
    identities = Counter(row.get("ykFq") for row in _table_records(data, tables["CZUM"][0], ('ykFq',)))
    return resolve_managed_club_records(
        _table_records(data, tables["RrqT"][0], ('ykFq', 'mCXg')),
        _table_records(data, tables["DvsP"][0], ('ykFq', 'mCXg')), identities)


def resolve_managed_club_source(source_path, source_sha256):
    """Hash-check every call; cache only the rule result for identical bytes."""
    path = Path(source_path).expanduser().resolve()
    try:
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            # A cleaned copy: its facts were stored under the hash of the bytes they were read from.
            cached = _known_fc27_proof(str(source_sha256))
            if cached is None or cached.get("status") != "VERIFIED_CANDIDATE":
                raise
            cached.update(source_sha256=source_sha256, source_path=str(path))
            return cached
        actual = hashlib.sha256(data).hexdigest()
        if actual != source_sha256:
            return {"status": "UNKNOWN", "club_id": None, "reason": "SOURCE_HASH_MISMATCH"}
        key = (RULE_VERSION, actual)
        from .fc27_save import fc27_managed_club_proof, load_payload_bytes
        cached = _known_fc27_proof(actual)
        if cached is not None or (data.startswith(b"FBCHUNKS") and load_payload_bytes(data) is not None):
            if cached is None:
                cached = fc27_managed_club_proof(data)
                _persist_store(actual, cached)
                _remember(actual, cached)
            cached.update(source_sha256=actual, source_path=str(path))
            return cached
        with _lock:
            cached = deepcopy(_cache.get(key))
        if cached is None:
            info = SnapshotInfo(str(path), str(path), len(data), len(data), actual, actual)
            cached = resolve_managed_club_data(data, analyze_snapshot(info))
            if hashlib.sha256(path.read_bytes()).hexdigest() != actual:
                return {"status": "UNKNOWN", "club_id": None, "reason": "SOURCE_CHANGED_DURING_READ"}
            with _lock:
                _cache[key] = deepcopy(cached)
                if len(_cache) > 32:
                    _cache.popitem(last=False)
        cached.update(source_sha256=actual, source_path=str(path))
        return cached
    except (OSError, ValueError) as exc:
        return {"status": "UNKNOWN", "club_id": None, "reason": f"SOURCE_UNREADABLE:{type(exc).__name__}"}
