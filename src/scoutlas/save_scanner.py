from __future__ import annotations

"""Lightweight, non-destructive FC 26 save header scanner and candidate matcher."""

import json
import hashlib
import os
import re
import time
from collections import OrderedDict
from dataclasses import asdict, dataclass, replace
from datetime import date, timedelta
from pathlib import Path
from threading import Lock
from typing import Any, Callable, Iterable

from .container import DatabaseInfo, FieldInfo, StructuralReport, TableInfo, analyze_snapshot, detect_save_version
from .errors import ContainerError
from .semantic import _table_records, _tables_by_name
from .storage import read_shared


def validate_calendar_date(raw_int: int | None) -> str | None:
    """Validate a YYYYMMDD value; this does not establish what the field means."""
    if not isinstance(raw_int, int) or raw_int <= 0:
        return None
    year = raw_int // 10000
    month = (raw_int % 10000) // 100
    day = raw_int % 100
    if not (2020 <= year <= 2050):
        return None
    try:
        validated = date(year, month, day)
        return validated.isoformat()
    except (ValueError, OverflowError):
        return None


def extract_verified_career_date(data: bytes) -> tuple[int | None, str | None, str, str | None, str]:
    """Extract FC 26's current career date from its mapped BNRY structure.

    The unique ``mfrt`` structure stores a YYYYMMDD value at +46.  A separate
    calendar chain can repeat the previous/current day pair at an 11-byte
    stride and is retained as corroboration.  Some valid save states omit that
    chain, so the uniquely shaped direct field remains the authoritative source.
    """
    marker = b"mfrt"
    first = data.find(marker)
    if first < 0:
        return None, None, "UNKNOWN", None, "FC 26 career-date marker was not found."
    if data.find(marker, first + len(marker)) >= 0:
        return None, None, "UNKNOWN", None, "FC 26 career-date marker was not unique."
    if data[first : first + 8] != b"mfrt\x01\x01\x00\x01" or first + 50 > len(data):
        return None, None, "UNKNOWN", None, "FC 26 career-date marker shape was not recognized."

    raw_date = int.from_bytes(data[first + 46 : first + 50], "little")
    valid_date = validate_calendar_date(raw_date)
    if valid_date is None:
        return raw_date, None, "UNKNOWN", None, "FC 26 career-date value was not a valid calendar date."

    current = date.fromisoformat(valid_date)
    previous = current - timedelta(days=1)
    previous_raw = previous.year * 10000 + previous.month * 100 + previous.day
    current_bytes = raw_date.to_bytes(4, "little")
    previous_bytes = previous_raw.to_bytes(4, "little")
    calendar_separator = b"\x01\x00\x00\x00\x00\x01\x01"
    confirmed = False
    cursor = 0
    while True:
        cursor = data.find(current_bytes, cursor)
        if cursor < 0:
            break
        if (
            cursor >= 11
            and data[cursor - 11 : cursor - 7] == previous_bytes
            and data[cursor - 7 : cursor] == calendar_separator
        ):
            confirmed = True
            break
        cursor += 1

    return (
        raw_date,
        valid_date,
        "VERIFIED",
        "FC26_BNRY:mfrt+46",
        (
            "Current in-game date was corroborated by the previous/current calendar chain."
            if confirmed
            else "Current in-game date was read from the uniquely shaped mapped career-date field."
        ),
    )


def extract_save_title(data: bytes) -> tuple[str | None, int | None]:
    """Read the FC container title and its trailing manual save-slot number."""
    if len(data) <= 18:
        return None, None
    raw = data[18 : 18 + 256].split(b"\x00", 1)[0]
    title = raw.decode("utf-8", errors="replace").strip() or None
    match = re.search(r"(\d+)\s*$", title or "")
    return title, int(match.group(1)) if match else None
@dataclass(frozen=True)
class SaveHeaderInfo:
    """Lightweight metadata extracted from a save header without parsing full player rosters."""

    path: str
    filename: str
    file_size: int
    file_mtime: float
    manager_id: int | None
    manager_head_id: int | None
    career_epoch: int | None
    manager_first_name: str | None
    manager_last_name: str | None
    manager_name: str | None
    manager_avatar: str | None
    current_club: str | None
    current_club_id: int | None
    raw_in_game_date: int | None
    valid_in_game_date: str | None
    error: str | None = None
    calendar_date_status: str = "UNKNOWN"
    calendar_date_source: str | None = None
    calendar_date_message: str = (
        "FC 26 current career date has not been independently mapped in this save format."
    )
    legacy_gcov_event_date: int | None = None
    save_title: str | None = None
    save_slot_number: int | None = None
    save_mode: str = "UNKNOWN"
    game_version: str | None = None

    @property
    def composite_fingerprint(self) -> tuple[int | None, int | None, int | None, str | None]:
        return (
            self.manager_id,
            self.manager_head_id,
            self.career_epoch,
            self.manager_name,
        )

    def fingerprint_dict(self) -> dict[str, Any]:
        return {
            "manager_id": self.manager_id,
            "manager_head_id": self.manager_head_id,
            "career_epoch": self.career_epoch,
            "manager_first_name": self.manager_first_name,
            "manager_last_name": self.manager_last_name,
            "manager_name": self.manager_name,
            "manager_avatar": self.manager_avatar,
        }

    def fingerprint_json(self) -> str:
        return json.dumps(self.fingerprint_dict(), ensure_ascii=False, sort_keys=True)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# Parsed headers by content hash. The bytes are still read and stability-checked on every call.
_HEADER_CACHE: OrderedDict[str, SaveHeaderInfo] = OrderedDict()
_HEADER_CACHE_LIMIT = 64
_HEADER_LOCK = Lock()


def read_save_header(
    save_path: Path,
    *,
    max_retries: int = 3,
    retry_delay_sec: float = 0.25,
) -> SaveHeaderInfo:
    """Read save metadata with stability checks in strictly read-only mode."""
    resolved = save_path.expanduser().resolve()
    from .fc27_container import MAX_SAVE_FILE_BYTES
    try:
        oversized = resolved.is_file() and resolved.stat().st_size > MAX_SAVE_FILE_BYTES
    except OSError:
        oversized = False
    if oversized:
        return SaveHeaderInfo(
            path=str(resolved),
            filename=resolved.name,
            file_size=resolved.stat().st_size,
            file_mtime=0.0,
            manager_id=None,
            manager_head_id=None,
            career_epoch=None,
            manager_first_name=None,
            manager_last_name=None,
            manager_name=None,
            manager_avatar=None,
            current_club=None,
            current_club_id=None,
            raw_in_game_date=None,
            valid_in_game_date=None,
            error="file_too_large",
            game_version=None,
        )
    if not resolved.is_file():
        return SaveHeaderInfo(
            path=str(resolved),
            filename=resolved.name,
            file_size=0,
            file_mtime=0.0,
            manager_id=None,
            manager_head_id=None,
            career_epoch=None,
            manager_first_name=None,
            manager_last_name=None,
            manager_name=None,
            manager_avatar=None,
            current_club=None,
            current_club_id=None,
            raw_in_game_date=None,
            valid_in_game_date=None,
            error="file_not_found",
            game_version=None,
        )

    data: bytes | None = None
    stat_before: os.stat_result | None = None
    last_error: str | None = None
    stable_read = False

    for attempt in range(max_retries):
        try:
            stat_before = resolved.stat()
            data = read_shared(resolved)
            stat_after = resolved.stat()

            if (
                stat_before.st_size != stat_after.st_size
                or stat_before.st_mtime_ns != stat_after.st_mtime_ns
            ):
                last_error = "file_changing_during_read"
                time.sleep(retry_delay_sec)
                continue

            # Successfully read stable bytes
            stable_read = True
            break
        except (PermissionError, OSError) as exc:
            last_error = f"file_locked: {exc}"
            time.sleep(retry_delay_sec)

    if data is None or stat_before is None or not stable_read:
        return SaveHeaderInfo(
            path=str(resolved),
            filename=resolved.name,
            file_size=0,
            file_mtime=0.0,
            manager_id=None,
            manager_head_id=None,
            career_epoch=None,
            manager_first_name=None,
            manager_last_name=None,
            manager_name=None,
            manager_avatar=None,
            current_club=None,
            current_club_id=None,
            raw_in_game_date=None,
            valid_in_game_date=None,
            error=last_error or "read_failed",
            game_version=None,
        )

    content_key = hashlib.sha256(data).hexdigest()
    with _HEADER_LOCK:
        cached = _HEADER_CACHE.get(content_key)
        if cached is not None:
            _HEADER_CACHE.move_to_end(content_key)
    if cached is not None:
        return replace(cached, path=str(resolved), filename=resolved.name,
                       file_size=stat_before.st_size, file_mtime=stat_before.st_mtime)

    try:
        dummy_snap = type(
            "DummySnapshot",
            (),
            {
                "source_path": str(resolved),
                "snapshot_path": str(resolved),
                "source_sha256": "",
                "snapshot_sha256": "",
            },
        )()
        structural = analyze_snapshot(dummy_snap)
        tables = _tables_by_name(structural.databases)

        def _safe_records(name: str) -> list:
            # One damaged/truncated table (seen on FC27 gCOv) must not discard the whole header.
            if name not in tables:
                return []
            try:
                return list(_table_records(data, tables[name]))
            except (ValueError, IndexError, KeyError, RuntimeError):
                return []

        mprv_recs = _safe_records("mPrV")
        biwl_recs = _safe_records("biWl")
        zdmm_recs = _safe_records("zdMM")
        gcov_recs = _safe_records("gCOv")

        mprv = mprv_recs[0] if mprv_recs else {}
        biwl = biwl_recs[0] if biwl_recs else {}
        zdmm = zdmm_recs[0] if zdmm_recs else {}

        raw_first = mprv.get("HdeP")
        raw_last = mprv.get("rREd")
        first_name = str(raw_first).strip() if raw_first else None
        last_name = str(raw_last).strip() if raw_last else None
        full_name = f"{first_name or ''} {last_name or ''}".strip() or None

        raw_date, valid_date, date_status, date_source, date_message = extract_verified_career_date(data)
        save_title, save_slot_number = extract_save_title(data)

        # gCOv.GHrs occurs across event/fixture-like rows and can contain several
        # different dates in one save.  It is retained only as diagnostic evidence;
        # it is not the career calendar and must never drive snapshot chronology.
        legacy_values = [int(gr["GHrs"]) for gr in gcov_recs if gr.get("GHrs")]
        legacy_event_date = legacy_values[0] if legacy_values else None
        # FC 26 can emit a same-day transfer-deadline sentinel as YYYYMM32.
        # It occurs during the final hours of the two 31-day transfer windows:
        # August 31 (YYYY0832) and January 31 (YYYY0132).
        # In this state, mfrt+46 emits 0x01000000 (16777216) while gCOv records
        # contain recent events culminating in the YYYYMM32 deadline sentinel.
        transfer_deadline_date = None
        transfer_deadline_status = False

        deadline_sentinels = {
            val for val in legacy_values
            if 2020 <= (val // 10000) <= 2050
            and ((val % 10000) // 100) in {1, 8}
            and (val % 100) == 32
        }
        if (
            (raw_date == 16777216 or raw_date is None or valid_date is None)
            and deadline_sentinels
            and len(deadline_sentinels) == 1
            and max(legacy_values) in deadline_sentinels
        ):
            sentinel = next(iter(deadline_sentinels))
            year = sentinel // 10000
            month = (sentinel % 10000) // 100
            transfer_deadline_date = f"{year:04d}-{month:02d}-31"
            transfer_deadline_status = True
        elif not transfer_deadline_status and isinstance(raw_date, int) and raw_date > 0:
            year, month, day = raw_date // 10000, (raw_date % 10000) // 100, raw_date % 100
            if 2020 <= year <= 2050 and month in {1, 8} and day == 32:
                transfer_deadline_date = f"{year:04d}-{month:02d}-31"
                transfer_deadline_status = True

        current_club = str(zdmm.get("TrVp")) if zdmm.get("TrVp") else None
        current_club_id = int(zdmm["JMld"]) if zdmm.get("JMld") is not None else None

        # FC 27 fallback: mPrV is absent, extract manager and club from BNRY header (HEURISTIC)
        if full_name is None or current_club is None:
            bnry = data.find(b"BNRY")
            if bnry >= 0:
                chunk = data[bnry : bnry + 250]
                matches = [
                    m.decode("latin1", errors="ignore").strip()
                    for m in re.findall(b"[a-zA-Z0-9\\.\\s\\-]{3,}", chunk)
                ]
                if len(matches) >= 3:
                    if full_name is None and matches:
                        full_name = matches[-1]
                    if current_club is None and len(matches) >= 2:
                        current_club = matches[-2]

        has_manager = mprv.get("NTyS") is not None or bool(full_name)

        # FC27: the FC26 mfrt+46 shape does not hold (different BNRY layout,
        # garbage at +46). Do NOT fake a VERIFIED baseline date — leave it
        # UNKNOWN so the preflight/mini gates block honestly instead of
        # showing a wrong green "01 Jul 2026".
        from .container import detect_save_version
        if detect_save_version(data) == "fc27":
            # FC27 career saves are Zstandard-wrapped; the same mfrt+46 date field exists in the payload.
            from .fc27_save import load_payload_bytes, read_career_calendar, managed_club_info
            from .fc27_db import parse_dbs
            payload = load_payload_bytes(data)
            calendar = read_career_calendar(payload) if payload is not None else {"status": "UNKNOWN", "date": None, "raw": None, "message": "FC27 payload could not be decompressed."}
            valid_date = calendar["date"]
            raw_date = calendar["raw"]
            date_status = calendar["status"]
            date_source = calendar.get("source")
            date_message = calendar["message"]
            if payload is not None:
                fc27_club_id, fc27_club_name = managed_club_info(payload)
                if fc27_club_id is not None:
                    current_club_id = fc27_club_id
                    current_club = fc27_club_name or current_club

        header = SaveHeaderInfo(
            path=str(resolved),
            filename=resolved.name,
            file_size=stat_before.st_size,
            file_mtime=stat_before.st_mtime,
            manager_id=int(mprv["NTyS"]) if mprv.get("NTyS") is not None else 1,
            manager_head_id=int(mprv["XGBd"]) if mprv.get("XGBd") is not None else None,
            career_epoch=int(biwl["cFQO"]) if biwl.get("cFQO") is not None else 0,
            manager_first_name=first_name,
            manager_last_name=last_name,
            manager_name=full_name,
            manager_avatar=str(mprv.get("zvSh")) if mprv.get("zvSh") else None,
            current_club=current_club,
            current_club_id=current_club_id,
            raw_in_game_date=raw_date,
            valid_in_game_date=transfer_deadline_date or valid_date,
            error=None if has_manager else "no_manager_profile",
            calendar_date_status="VERIFIED" if transfer_deadline_status else date_status,
            calendar_date_source="FC26_BNRY:gCOv.GHrs:YYYYMM32-normalized-month-end" if transfer_deadline_status else date_source,
            calendar_date_message=(
                "FC 26 transfer-deadline sentinel YYYYMM32 is deterministically normalized to day 31 for January/August."
                if transfer_deadline_status else date_message
            ),
            legacy_gcov_event_date=legacy_event_date,
            save_title=save_title,
            save_slot_number=save_slot_number,
            game_version=detect_save_version(data),
        )
        # analyze_snapshot() opened the file again, so keep the result only if the file did not change meanwhile.
        stat_parsed = resolved.stat()
        if header.error is None and (stat_parsed.st_size, stat_parsed.st_mtime_ns) == (stat_before.st_size, stat_before.st_mtime_ns):
            with _HEADER_LOCK:
                _HEADER_CACHE[content_key] = header
                while len(_HEADER_CACHE) > _HEADER_CACHE_LIMIT:
                    _HEADER_CACHE.popitem(last=False)
        return header
    except Exception as exc:
        return SaveHeaderInfo(
            path=str(resolved),
            filename=resolved.name,
            file_size=stat_before.st_size,
            file_mtime=stat_before.st_mtime,
            manager_id=None,
            manager_head_id=None,
            career_epoch=None,
            manager_first_name=None,
            manager_last_name=None,
            manager_name=None,
            manager_avatar=None,
            current_club=None,
            current_club_id=None,
            raw_in_game_date=None,
            valid_in_game_date=None,
            error=f"parse_error: {exc}",
            game_version=None,
        )


def scan_save_directory(directory: Path) -> list[SaveHeaderInfo]:
    """Scan all FC 27 CmMgrC* save files in directory and return header metadata."""
    resolved = directory.expanduser().resolve()
    if not resolved.is_dir():
        return []

    candidates = sorted(
        resolved.glob("CmMgrC*"),
        key=lambda f: f.stat().st_mtime if f.is_file() else 0,
        reverse=True,
    )
    headers = [read_save_header(path) for path in candidates if path.is_file()]
    return [h for h in headers if h.error is None and h.manager_id is not None and h.game_version != "fc26"]


def hash_save_source(save_path: Path) -> str:
    """Return the source SHA-256 without mutating or copying the save."""
    before = save_path.stat()
    data = read_shared(save_path)
    after = save_path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise OSError("source_changed_during_hash")
    return hashlib.sha256(data).hexdigest()


def evaluate_mini_update_candidates(
    save_directory: Path,
    active_fingerprint: dict[str, Any] | None,
    baseline_date: str | None,
    used_source_hashes: set[str] | None = None,
    *,
    source_scope: Callable[[SaveHeaderInfo, str], str] | None = None,
) -> dict[str, Any]:
    """Select only safe, newer Mini Update candidates from the FC settings folder.

    This deliberately reuses the Full Snapshot scanner and fingerprint matcher,
    but never selects a candidate that is unverified, older than the active full
    baseline, already processed, or tied on the newest in-game date.  It is a
    read-only candidate evaluation; parsing and patch preview happen later.
    """
    all_headers = scan_save_directory(save_directory)
    used = {str(value) for value in (used_source_hashes or set()) if value}
    common = {"save_directory": str(save_directory.resolve()), "candidates": []}
    if not all_headers:
        return {**common, "status": "NO_SAVES_FOUND", "message": "No career saves found in the configured settings folder."}
    if not active_fingerprint or active_fingerprint.get("manager_id") is None:
        return {**common, "status": "MANUAL_REVIEW", "message": "The active career has no complete composite fingerprint; Mini Update selection is blocked.", "reason": "FINGERPRINT_UNKNOWN"}
    if not baseline_date:
        return {**common, "status": "MANUAL_REVIEW", "message": "The active full snapshot has no verified date; Mini Update selection is blocked.", "reason": "BASELINE_DATE_UNKNOWN"}

    try:
        baseline = date.fromisoformat(str(baseline_date))
    except (TypeError, ValueError):
        return {**common, "status": "MANUAL_REVIEW", "message": "The active full snapshot date is not a valid ISO date.", "reason": "BASELINE_DATE_UNKNOWN"}

    matching = [header for header in all_headers if matches_fingerprint(header, active_fingerprint)]
    if not matching:
        return {**common, "status": "MANUAL_REVIEW", "message": "No save matches the active career fingerprint. No Mini Update candidate was selected.", "reason": "NO_SCOPE_MATCH"}

    eligible: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    for header in matching:
        item = header.to_dict()
        if header.calendar_date_status not in {"VERIFIED", "TRANSFER_DEADLINE_REVIEW"} or not header.valid_in_game_date:
            item["selection_status"] = "MANUAL_REVIEW"
            item["selection_reason"] = "DATE_UNKNOWN"
            blocked.append(item)
            continue
        try:
            candidate_date = date.fromisoformat(header.valid_in_game_date)
        except ValueError:
            item["selection_status"] = "MANUAL_REVIEW"
            item["selection_reason"] = "DATE_UNKNOWN"
            blocked.append(item)
            continue
        try:
            source_sha256 = hash_save_source(Path(header.path))
        except (OSError, ValueError):
            item["selection_status"] = "MANUAL_REVIEW"
            item["selection_reason"] = "SOURCE_UNREADABLE"
            blocked.append(item)
            continue
        item["source_sha256"] = source_sha256
        item["source_hash"] = source_sha256
        scope_status = source_scope(header, source_sha256) if source_scope is not None else "SCOPE_MATCHED"
        if scope_status != "SCOPE_MATCHED":
            item["selection_status"] = scope_status
            item["selection_reason"] = "CAREER_SAVE_LINK_UNVERIFIED"
            blocked.append(item)
            continue
        item["selection_status"] = "TRANSFER_DEADLINE_REVIEW" if header.calendar_date_status == "TRANSFER_DEADLINE_REVIEW" else "ELIGIBLE"
        if source_sha256 in used:
            item["selection_status"] = "UNCHANGED_UPDATE"
            item["selection_reason"] = "SOURCE_ALREADY_PROCESSED"
            blocked.append(item)
        elif candidate_date <= baseline:
            item["selection_status"] = "OLDER_SAVE_REJECTED"
            item["selection_reason"] = "SOURCE_DATE_NOT_NEWER_THAN_BASELINE"
            blocked.append(item)
        else:
            item["selection_reason"] = (
                "TRANSFER_DEADLINE_SENTINEL_REQUIRES_USER_REVIEW"
                if item["selection_status"] == "TRANSFER_DEADLINE_REVIEW"
                else "VERIFIED_SCOPE_DATE_AND_NEW_SOURCE"
            )
            item["candidate_date"] = header.valid_in_game_date
            if item["selection_status"] == "ELIGIBLE":
                eligible.append(item)
            else:
                blocked.append(item)

    if eligible:
        eligible.sort(key=lambda item: (str(item.get("valid_in_game_date")), float(item.get("file_mtime") or 0.0)), reverse=True)
        newest_date = eligible[0]["valid_in_game_date"]
        newest = [item for item in eligible if item.get("valid_in_game_date") == newest_date]
        if len(newest) > 1:
            return {
                **common,
                "status": "AMBIGUOUS_MATCHES",
                "message": "Multiple matching saves share the newest verified in-game date. Choose one explicitly.",
                "candidates": newest,
                "blocked_candidates": blocked,
            }
        return {
            **common,
            "status": "SINGLE_MATCH",
            "message": "One matching save is newer than the active baseline and has not been processed.",
            "candidate": newest[0],
            "candidates": newest,
            "blocked_candidates": blocked,
        }

    if any(item.get("selection_status") == "TRANSFER_DEADLINE_REVIEW" for item in blocked):
        status = "MANUAL_REVIEW"
        message = "A matching save is at the FC 26 transfer deadline sentinel; review it explicitly before previewing."
        reason = "TRANSFER_DEADLINE_REVIEW"
    elif any(item.get("selection_reason") == "CAREER_SAVE_LINK_UNVERIFIED"
             and item.get("selection_status") == "MANUAL_REVIEW" for item in blocked):
        status = "MANUAL_REVIEW"
        message = "Scoutlas could not verify which save slot belongs to this career."
        reason = "CAREER_SAVE_LINK_UNVERIFIED"
    elif any(item.get("selection_status") == "MANUAL_REVIEW" for item in blocked):
        status = "MANUAL_REVIEW"
        message = "Matching saves require manual review because their date or source could not be verified."
        reason = "DATE_OR_SOURCE_UNKNOWN"
    elif any(item.get("selection_status") == "UNCHANGED_UPDATE" for item in blocked):
        status = "UNCHANGED_UPDATE"
        message = "All matching saves have already been processed for this career and branch."
        reason = "SOURCE_ALREADY_PROCESSED"
    elif any(item.get("selection_status") == "OLDER_SAVE_REJECTED" for item in blocked):
        status = "OLDER_SAVE_REJECTED"
        message = "Matching saves are not newer than the active full snapshot."
        reason = "SOURCE_DATE_NOT_NEWER_THAN_BASELINE"
    elif blocked and all(item.get("selection_status") == "REJECTED_WRONG_SCOPE" for item in blocked):
        status = "REJECTED_WRONG_SCOPE"
        message = "The matching save slots belong to other careers or branches."
        reason = "CAREER_SAVE_LINK_UNVERIFIED"
    else:
        status = "MANUAL_REVIEW"
        message = "Matching saves require manual review because their date or source could not be verified."
        reason = "DATE_OR_SOURCE_UNKNOWN"
    return {**common, "status": status, "message": message, "reason": reason, "candidates": [], "blocked_candidates": blocked}


def matches_fingerprint(
    header: SaveHeaderInfo,
    fingerprint: dict[str, Any] | tuple[Any, ...],
) -> bool:
    """Check if header matches a composite career fingerprint."""
    if isinstance(fingerprint, tuple):
        mgr_id, head_id, epoch, name = fingerprint[:4]
    elif isinstance(fingerprint, dict):
        mgr_id = fingerprint.get("manager_id")
        head_id = fingerprint.get("manager_head_id")
        epoch = fingerprint.get("career_epoch")
        name = fingerprint.get("manager_name")
    else:
        return False

    if mgr_id is None:
        return False

    return (
        header.manager_id == mgr_id
        and (head_id is None or header.manager_head_id == head_id)
        and (epoch is None or header.career_epoch == epoch)
        and (name is None or header.manager_name == name)
    )


def evaluate_update_candidates(
    save_directory: Path,
    active_fingerprint: dict[str, Any] | None,
    known_careers: list[dict[str, Any]],
    *,
    active_club_id: int | None = None,
    active_slot: int | None = None,
) -> dict[str, Any]:
    """Evaluate save directory candidates against active career fingerprint, club, and slot."""
    all_headers = scan_save_directory(save_directory)

    if not all_headers:
        return {
            "status": "NO_SAVES_FOUND",
            "message": "No FC career manager save files found in the directory.",
            "candidates": [],
        }

    # Case 1: Active career has no linked fingerprint yet -> First Link Flow
    if not active_fingerprint or active_fingerprint.get("manager_id") is None:
        return {
            "status": "FIRST_LINK_REQUIRED",
            "message": "Active career has no linked manager fingerprint. Please confirm the corresponding save file.",
            "candidates": [h.to_dict() for h in all_headers],
        }

    # Filter candidates matching the active composite fingerprint
    matching = [h for h in all_headers if matches_fingerprint(h, active_fingerprint)]

    if matching:
        if active_club_id is not None:
            same_club = [h for h in matching if h.current_club_id == active_club_id]
            same_slot_job_change = [
                h for h in matching
                if active_slot is not None and h.save_slot_number == active_slot and h.current_club_id != active_club_id
            ]
            other_club = [
                h for h in matching
                if h.current_club_id != active_club_id and h not in same_slot_job_change
            ]
            if same_club or same_slot_job_change:
                # Prioritize exact slot + club match, then same club by newest file_mtime.
                same_club.sort(
                    key=lambda h: (
                        1 if (active_slot is not None and h.save_slot_number == active_slot) else 0,
                        str(h.valid_in_game_date or ""),
                        h.file_mtime,
                    ),
                    reverse=True,
                )
                same_slot_job_change.sort(key=lambda h: h.file_mtime, reverse=True)
                preferred = same_club + same_slot_job_change
                return {
                    "status": "REVIEW_REQUIRED",
                    "message": "Confirm the matching save slot for this career before Scoutlas imports.",
                    "candidates": [h.to_dict() for h in preferred],
                    "other_career_candidates": [h.to_dict() for h in other_club],
                }
            # Matching manager name exists on disk, but ONLY for other clubs!
            other_club.sort(key=lambda h: h.file_mtime, reverse=True)
            top_other = other_club[0]
            return {
                "status": "DIFFERENT_CAREER_DETECTED",
                "message": (
                    f"The saves matching manager '{top_other.manager_name}' belong to another club "
                    f"({top_other.current_club or 'unknown club'}), not the active career."
                ),
                "detected_save": top_other.to_dict(),
                "available_candidates": [h.to_dict() for h in all_headers],
            }

        # Fallback when active_club_id is unknown (e.g. legacy FC26 career)
        matching.sort(key=lambda h: h.file_mtime, reverse=True)
        return {
            "status": "REVIEW_REQUIRED",
            "message": "Confirm the save slot before Scoutlas imports anything.",
            "candidates": [h.to_dict() for h in matching],
        }

    # Case 3: 0 matches for active career -> Check if newest save belongs to another career
    globally_newest = all_headers[0]
    matched_other_career = None
    for other in known_careers:
        other_fp = other.get("fingerprint") or {}
        if other_fp and matches_fingerprint(globally_newest, other_fp):
            matched_other_career = other
            break

    if matched_other_career:
        return {
            "status": "DIFFERENT_CAREER_DETECTED",
            "message": (
                f"The newest save file ({globally_newest.filename}) belongs to career "
                f"'{matched_other_career.get('label')}' ({globally_newest.manager_name})."
            ),
            "detected_save": globally_newest.to_dict(),
            "matched_career": matched_other_career,
            "available_candidates": [h.to_dict() for h in all_headers],
        }

    return {
        "status": "NO_MATCH",
        "message": "No save file matches the active career's manager fingerprint.",
        "available_candidates": [h.to_dict() for h in all_headers],
    }
