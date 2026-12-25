from __future__ import annotations

"""Player names and nations from the user's own FC27 installation (read-only).

Career saves store name *ids*; the text lives in the game's database.  Scoutlas does not ship that
database: it reads it from the installed game, keeps the decoded names in its own data folder and
never writes below the game folder.

A game archive holds several databases with the same structure but different name ids, so a database is
accepted only when it agrees with the save itself: the same players must carry the same name ids.
Without an agreeing database every name stays UNKNOWN.
"""

import ctypes
import gzip
import hashlib
import json
import os
import re
import threading
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .container import _parse_database
from .errors import ContainerError
from .fc27_db import Table, find_table, parse_dbs
from .identity import FC27_ADAPTER, apply_identity, resolve_player_identity
from .game_data import (
    GAME_DB_MAGIC, _atomic_bytes, _decode_cas_block, _decode_game_data_players, _decode_leagues,
    _decode_names, _decode_nations, _decode_teams, _Oodle, _plausible_db, _tables,
)

CACHE_SCHEMA = 1
GAME_SCHEMA_ID = "fc27-cmmgr-structural-v1"
NAME_ID_FIELDS = ("tHlO", "QCfa", "Vqpv")          # CZUM first / last / common name id
MIN_SHARED_PLAYERS = 500
MIN_AGREEMENT = 0.80                                # measured: right database 96-98 %, wrong ones 0 %
STAR_MIN_POTENTIAL = 78
BUNDLE_PARTS = ("Win32", "superbundlelayout", "installpackage_00")
# Where the database was found; tried first because scanning every archive takes minutes.
LIKELY_ARCHIVES = ("Patch/cas_03.cas", "Data/cas_08.cas")
SCAN_WORKERS = 4

PlayerIds = dict[int, tuple[int, ...]]


@dataclass(frozen=True)
class GameNames:
    names: dict[int, str]
    nations: dict[int, dict[str, str]]
    player_ids: PlayerIds
    source: dict[str, Any]
    stars: list[dict[str, Any]] = field(default_factory=list)

    @property
    def db_sha256(self) -> str:
        return str(self.source.get("db_sha256") or "")


_LOCK = threading.RLock()                           # one search at a time; may be held for a while
_CACHE_LOCK = threading.RLock()                     # protects the loaded names; held only briefly
_workspace: Path | None = None
_loaded: GameNames | None = None
_loaded_from: Path | None = None
_failed: set[str] = set()                           # install signatures already searched without a match
_state = "NOT_READ"
_searching = False
_on_first_read: Callable[[], None] | None = None


# --- finding the game -------------------------------------------------------------------------------

def is_game_folder(folder: Path) -> bool:
    try:
        return any(folder.glob("FC27*.exe")) and folder.joinpath("Data", *BUNDLE_PARTS).is_dir() and _oodle_path(folder) is not None
    except OSError:
        return False


def _oodle_path(folder: Path) -> Path | None:
    return next(iter(sorted(folder.glob("oo2core_*_win64.dll"), reverse=True)), None)


def _registry_values(root: str, key: str, name: str) -> Iterator[str]:
    try:
        import winreg
    except ImportError:
        return
    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        try:
            with winreg.OpenKey(getattr(winreg, root), key, 0, winreg.KEY_READ | view) as handle:
                value, _ = winreg.QueryValueEx(handle, name)
        except OSError:
            continue
        if isinstance(value, str) and value.strip():
            yield value.strip()


def _steam_folders() -> Iterator[Path]:
    for steam in dict.fromkeys(_registry_values("HKEY_CURRENT_USER", r"Software\Valve\Steam", "SteamPath")):
        libraries = [Path(steam)]
        try:
            text = Path(steam, "steamapps", "libraryfolders.vdf").read_text(encoding="utf-8", errors="replace")
            libraries += [Path(value.replace("\\\\", "\\")) for value in re.findall(r'"path"\s+"([^"]+)"', text)]
        except OSError:
            pass
        for library in libraries:
            try:
                yield from (item for item in (library / "steamapps" / "common").iterdir() if "27" in item.name)
            except OSError:
                continue


def _fixed_drives() -> list[str]:
    if os.name != "nt":
        return []
    kernel = ctypes.windll.kernel32
    mask = kernel.GetLogicalDrives()
    return [f"{chr(65 + i)}:/" for i in range(26) if mask >> i & 1 and kernel.GetDriveTypeW(f"{chr(65 + i)}:\\") == 3]


def _candidate_folders() -> Iterator[Path]:
    chosen = chosen_folder()
    if chosen is not None:
        yield chosen
    if os.environ.get("FC27_GAME_DIR"):
        yield Path(os.environ["FC27_GAME_DIR"])
    for value in _registry_values("HKEY_LOCAL_MACHINE", r"SOFTWARE\EA Sports\EA SPORTS FC 27", "Install Dir"):
        yield Path(value)
    yield from _steam_folders()
    for drive in _fixed_drives():
        for parent in ("Program Files/EA Games", "Program Files (x86)/EA Games", "EA Games", "Games", "Program Files/Epic Games",
                       "Epic Games", "SteamLibrary/steamapps/common", "Program Files (x86)/Steam/steamapps/common"):
            yield Path(drive, parent, "EA SPORTS FC 27")


def find_game_folder() -> Path | None:
    seen: set[str] = set()
    for folder in _candidate_folders():
        key = os.path.normcase(str(folder))
        if key not in seen and is_game_folder(folder):
            return folder
        seen.add(key)
    return None


def _folder_file() -> Path | None:
    return _workspace / "game_data" / "game-folder.json" if _workspace else None


def chosen_folder() -> Path | None:
    path = _folder_file()
    try:
        value = json.loads(path.read_text(encoding="utf-8")).get("folder") if path else None
    except (OSError, ValueError, AttributeError):
        return None
    return Path(value) if isinstance(value, str) and value else None


def choose_folder(folder: Path) -> Path:
    """Remember the game folder the user picked; a parent or a folder inside the game is accepted too."""
    folder = folder.expanduser().resolve()
    options = [folder, *list(folder.parents)[:4]]
    try:
        options += [item for item in folder.iterdir() if item.is_dir()]
    except OSError:
        pass
    match = next((item for item in options if is_game_folder(item)), None)
    if match is None:
        raise ContainerError("EA SPORTS FC 27 was not found in this folder. Choose the folder that contains FC27.exe.")
    path = _folder_file()
    if path is None:
        raise ContainerError("The Scoutlas data folder is not ready.")
    _atomic_bytes(path, json.dumps({"folder": str(match)}, ensure_ascii=False).encode("utf-8"))
    with _LOCK:
        _failed.clear()
        fruitless = _fruitless_file()
        if fruitless is not None:
            fruitless.unlink(missing_ok=True)
    return match


# --- reading the archives ---------------------------------------------------------------------------

class _Guid(ctypes.Structure):
    _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD), ("d", ctypes.c_ubyte * 8)]


class _TrustFile(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("path", wintypes.LPCWSTR), ("handle", wintypes.HANDLE), ("subject", ctypes.c_void_p)]


class _TrustData(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("policy", ctypes.c_void_p), ("sip", ctypes.c_void_p), ("ui", wintypes.DWORD),
                ("revocation", wintypes.DWORD), ("choice", wintypes.DWORD), ("file", ctypes.POINTER(_TrustFile)),
                ("action", wintypes.DWORD), ("state", wintypes.HANDLE), ("url", wintypes.LPWSTR), ("flags", wintypes.DWORD),
                ("context", wintypes.DWORD), ("signature", ctypes.c_void_p)]


def _is_signed(path: Path) -> bool:
    """True when Windows accepts the file's publisher signature; the game's decompressor is loaded only then."""
    if os.name != "nt":
        return False
    generic_verify = _Guid(0x00AAC56B, 0xCD44, 0x11D0, (ctypes.c_ubyte * 8)(0x8C, 0xC2, 0x00, 0xC0, 0x4F, 0xC2, 0x95, 0xEE))
    target = _TrustFile(ctypes.sizeof(_TrustFile), str(path), None, None)
    data = _TrustData(size=ctypes.sizeof(_TrustData), ui=2, revocation=0, choice=1, file=ctypes.pointer(target), action=1,
                      flags=0x1000)                 # no UI, no network, cached certificates only
    verify = ctypes.WinDLL("wintrust").WinVerifyTrust
    verify.argtypes, verify.restype = [wintypes.HWND, ctypes.c_void_p, ctypes.c_void_p], ctypes.c_long
    result = verify(None, ctypes.byref(generic_verify), ctypes.byref(data))
    data.action = 2
    verify(None, ctypes.byref(generic_verify), ctypes.byref(data))
    return result == 0


def iter_databases(cas_path: Path, oodle: _Oodle, stop: Callable[[], bool] = lambda: False) -> Iterator[bytes]:
    """Every database inside one archive, in file order."""
    size = cas_path.stat().st_size
    position = invalid = 0
    tail = b""
    capture: bytearray | None = None
    wanted = 0
    with cas_path.open("rb") as handle:
        while position + 8 <= size and not stop():
            decoded = _decode_cas_block(handle, position, size, oodle)
            if decoded is None:
                invalid += 1
                position += 1
                if invalid > 5_000_000:
                    return
                continue
            invalid = 0
            block, position = decoded
            if capture is None:
                data = tail + block
                index = data.find(GAME_DB_MAGIC)
                while index >= 0 and (info := _plausible_db(data, index)) is None:
                    index = data.find(GAME_DB_MAGIC, index + 1)
                if index < 0:
                    tail = block[-64:]
                    continue
                capture, wanted = bytearray(data[index:]), info[0]
            else:
                capture += block
            if len(capture) >= wanted:
                yield bytes(capture[:wanted])
                capture, tail = None, block[-64:]


def _archives(folder: Path) -> tuple[list[Path], list[Path]]:
    """(likely, remaining) archives; the patch folder is newer than the base game, so it goes first."""
    likely = [folder.joinpath(root, *BUNDLE_PARTS, name) for root, name in (item.split("/") for item in LIKELY_ARCHIVES)]
    likely = [path for path in likely if path.is_file()]
    rest = [path for root in ("Patch", "Data")
            for path in sorted(folder.joinpath(root, *BUNDLE_PARTS).glob("cas_*.cas"), key=lambda item: item.stat().st_size)]
    return likely, [path for path in rest if path not in likely]


def _signature(path: Path) -> list[int]:
    stat = path.stat()
    return [stat.st_size, stat.st_mtime_ns]


def _install_signature(folder: Path) -> str:
    likely, rest = _archives(folder)
    return hashlib.sha256(json.dumps([[str(path), *_signature(path)] for path in (*likely, *rest)]).encode()).hexdigest()


# --- choosing the right database --------------------------------------------------------------------

def table_ids(table: Table | None) -> PlayerIds:
    if table is None or not {"ykFq", *NAME_ID_FIELDS} <= table.fields.keys():
        return {}
    return {table.get(row, "ykFq"): tuple(table.get(row, name) for name in NAME_ID_FIELDS) for _, row in table.active()}


def agrees(database: PlayerIds, save: PlayerIds) -> bool:
    shared = database.keys() & save.keys()
    return len(shared) >= MIN_SHARED_PLAYERS and sum(database[key] == save[key] for key in shared) >= MIN_AGREEMENT * len(shared)


def _stars(raw: bytes, database: Any, names: dict[int, str], nations: dict[int, dict[str, str]]) -> list[dict[str, Any]]:
    """Real high-potential players at the start of the game, used to recognise who a regen replaced."""
    teams, _ = _decode_teams(raw, database)
    leagues, _ = _decode_leagues(raw, database)
    stars = []
    for player in _decode_game_data_players(raw, _tables(database), names, teams, leagues, nations, schema_id=GAME_SCHEMA_ID):
        star = _star(player, nations)
        if star is not None:
            stars.append(star)
    return sorted(stars, key=lambda item: (-item["potential"], -(item["overall"] or 0), item["player_id"]))


def _star(player: dict[str, Any], nations: dict[int, dict[str, str]]) -> dict[str, Any] | None:
    fields = player["fields"]
    link = next(iter(player.get("links", [])), None)
    if link is None or (fields.get("potential") or 0) < STAR_MIN_POTENTIAL:
        return None
    return {
        "player_id": fields["player_id"] - 1, "display_name": player.get("display_name"),
        "nationality_id": fields.get("nationality_id"), "nationality_name": nations.get(fields.get("nationality_id"), {}).get("nationality_name"),
        "birthdate": fields.get("birthdate"),
        "positions": [fields[key] for key in (f"preferred_position_{i}_label" for i in range(1, 5)) if fields.get(key)],
        "potential": fields["potential"], "overall": fields.get("overall_rating"), "gender": link.get("gender") or "UNKNOWN",
        "team_id": link.get("team_id"), "team": link.get("team_name"),
        "league_id": link.get("league_id"), "league": link.get("league_name"),
    }


def _decode(raw: bytes, archive: Path, folder: Path, player_ids: PlayerIds) -> GameNames:
    database = _parse_database(raw, 0, 0)
    names, _ = _decode_names(raw, _tables(database)["BGwe"])
    nations, _ = _decode_nations(raw, database)
    return GameNames(names, nations, player_ids, {
        "archive": archive.relative_to(folder).as_posix(), "folder": str(folder), "signature": _signature(archive),
        "db_sha256": hashlib.sha256(raw).hexdigest(), "db_size": len(raw),
        "read_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }, _stars(raw, database, names, nations))


def _search(archives: Iterable[Path], folder: Path, oodle: _Oodle, save: PlayerIds, workers: int) -> GameNames | None:
    found: list[tuple[bytes, Path, PlayerIds]] = []

    def scan(archive: Path) -> None:
        try:
            for raw in iter_databases(archive, oodle, lambda: bool(found)):
                ids = table_ids(find_table(parse_dbs(raw), "CZUM"))
                if agrees(ids, save):
                    found.append((raw, archive, ids))
                    return
        except (OSError, ContainerError, IndexError, KeyError, UnicodeDecodeError):
            return

    if workers == 1:
        for archive in archives:
            scan(archive)
            if found:
                break
    else:
        with ThreadPoolExecutor(workers, thread_name_prefix="scoutlas-names") as pool:
            list(pool.map(scan, archives))
    if not found:
        return None
    raw, archive, ids = found[0]
    return _decode(raw, archive, folder, ids)


def read_from_game(folder: Path, save: PlayerIds, *, everywhere: bool) -> GameNames | None:
    """Names from the usual archives, or with ``everywhere`` from all the others (slow)."""
    library = _oodle_path(folder)
    if library is None or not _is_signed(library):
        return None
    oodle = _Oodle(library)
    likely, rest = _archives(folder)
    return _search(rest, folder, oodle, save, SCAN_WORKERS) if everywhere else _search(likely, folder, oodle, save, 1)


# --- cache and public API ---------------------------------------------------------------------------

def configure(workspace: Path | None, on_first_read: Callable[[], None] | None = None) -> None:
    """Set the data folder. ``on_first_read`` runs when names become available for the first time."""
    global _workspace, _loaded, _loaded_from, _state, _on_first_read
    with _LOCK, _CACHE_LOCK:
        _on_first_read = on_first_read
        if workspace != _workspace:
            _workspace, _loaded, _loaded_from, _state = workspace, None, None, "NOT_READ"
            _failed.clear()


def _cache_file() -> Path | None:
    return _workspace / "game_data" / "fc27-names.json.gz" if _workspace else None


def cached() -> GameNames | None:
    global _loaded, _loaded_from
    path = _cache_file()
    if path is None:
        return None
    with _CACHE_LOCK:
        if _loaded_from == path:
            return _loaded
        try:
            payload = json.loads(gzip.decompress(path.read_bytes()))
            if payload["schema"] == CACHE_SCHEMA:
                _loaded = GameNames(
                    {int(key): value for key, value in payload["names"].items()},
                    {int(key): value for key, value in payload["nations"].items()},
                    {int(key): tuple(value) for key, value in payload["player_ids"].items()},
                    payload["source"], payload["stars"],
                )
        except (OSError, EOFError, ValueError, KeyError, TypeError, AttributeError):
            _loaded = None                          # missing or damaged: read again from the game
        _loaded_from = path
        return _loaded


def _store(result: GameNames) -> None:
    global _loaded, _loaded_from
    path = _cache_file()
    with _CACHE_LOCK:
        _loaded, _loaded_from = result, path
    if path is None:
        return
    payload = {"schema": CACHE_SCHEMA, "source": result.source, "names": result.names, "nations": result.nations,
               "player_ids": result.player_ids, "stars": result.stars}
    try:
        _atomic_bytes(path, gzip.compress(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), 6))
    except (OSError, ContainerError):
        pass                                        # still usable in this session


def _is_current(result: GameNames) -> bool:
    """False when a game update replaced the archive the names came from. A removed game keeps its names."""
    try:
        return _signature(Path(result.source["folder"], result.source["archive"])) == result.source["signature"]
    except (OSError, KeyError, TypeError):
        return True


def _fruitless_file() -> Path | None:
    return _workspace / "game_data" / "names-not-found.json" if _workspace else None


def _was_fruitless(signature: str) -> bool:
    """The long search of these exact game files already failed in an earlier session."""
    path = _fruitless_file()
    try:
        return path is not None and json.loads(path.read_text(encoding="utf-8")).get("signature") == signature
    except (OSError, ValueError, AttributeError):
        return False


def searching() -> bool:
    """True while every game archive is being searched, which can take a few minutes."""
    return _searching


def for_save(save: PlayerIds) -> GameNames | None:
    """Names that agree with this save, or None (every name is then UNKNOWN)."""
    global _state, _searching
    with _LOCK:
        current = cached()
        usable = current if current is not None and agrees(current.player_ids, save) else None
        if usable is not None and _is_current(usable):
            _state = "READY"
            return usable
        if len(save) < MIN_SHARED_PLAYERS:
            return usable
        folder = find_game_folder()
        if folder is None:
            _state = "READY" if usable else "GAME_NOT_FOUND"
            return usable
        signature = _install_signature(folder)
        if signature not in _failed:
            everywhere = usable is None and not _was_fruitless(signature)
            try:
                result = read_from_game(folder, save, everywhere=False)
                if result is None and everywhere:
                    _searching = True
                    result = read_from_game(folder, save, everywhere=True)
            except (OSError, ContainerError):
                result = None
            finally:
                _searching = False
            if result is not None:
                _store(result)
                _state = "READY"
                if usable is None and _on_first_read is not None:
                    _on_first_read()
                return result
            _failed.add(signature)                  # do not search the same files again in this session
            if everywhere and (path := _fruitless_file()) is not None:
                try:
                    _atomic_bytes(path, json.dumps({"signature": signature}).encode("utf-8"))
                except (OSError, ContainerError):
                    pass
        _state = "READY" if usable else "NO_MATCH"
        return usable


def fill_rows(rows: Iterable[dict[str, Any]], extra_names: dict[int, str], sample: Callable[[], list[dict[str, Any]]]) -> None:
    """Add names and nations to stored rows of a save that was imported without them. Nothing is written back.

    ``sample`` reads other players of the same save: a player created in the career is unknown to the game files,
    so on their own such rows cannot show whether these names belong to the save.
    """
    rows = list(rows)
    current = cached()
    if current is None:
        return

    def agreement(some: list[dict[str, Any]]) -> float | None:
        ids = {row["player_id"] + 1: tuple(row.get("fields", {}).get(key) for key in ("first_name_id", "last_name_id", "common_name_id"))
               for row in some if isinstance(row.get("player_id"), int)}
        shared = current.player_ids.keys() & ids.keys()
        return sum(current.player_ids[key] == ids[key] for key in shared) / len(shared) if shared else None

    agreed = agreement(rows)
    if agreed is None:
        agreed = agreement(sample())
    if agreed is None or agreed < MIN_AGREEMENT:
        return
    names = {**extra_names, **current.names}
    for row in rows:
        fields = row.get("fields", {})
        if row.get("name_resolution_kind") in (None, "", "UNRESOLVED"):
            apply_identity(row, resolve_player_identity(
                {key: fields.get(key) for key in ("first_name_id", "last_name_id", "common_name_id")}, names,
                game_data_sha256=current.db_sha256, adapter=FC27_ADAPTER))
        nation_id = fields.get("nationality_id")
        nation = current.nations.get(nation_id)
        if nation is None or fields.get("nationality"):
            continue
        for key, value, column in (("nationality", nation["nationality_name"], "zMVU"),
                                   ("nationality_name", nation["nationality_name"], "zMVU"),
                                   ("nationality_iso", nation["nationality_iso"], "UItq")):
            fields[key] = value
            row.setdefault("field_status", {})[key] = "VERIFIED"
            row.setdefault("field_evidence", {})[key] = {
                "value": value, "status": "VERIFIED", "nationality_id": nation_id,
                "source": f"CZUM.enmm -> Crbb.LEtt -> Crbb.{column}", "provenance": "GAME_REFERENCE"}


def info() -> dict[str, Any]:
    """What the interface shows about the name source."""
    current = cached()
    folder = find_game_folder()
    return {
        "status": "READY" if current is not None and _state in ("READY", "NOT_READ") else _state,
        "names": len(current.names) if current else 0,
        "read_at": current.source.get("read_at") if current else None,
        "game_folder": str(folder) if folder else None,
    }
