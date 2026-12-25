from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .errors import ContainerError
from .schema import load_registry
from .storage import MB, SAFETY_RESERVE, ensure_free_space, open_shared, read_shared

CONTAINER_MAGIC = b"FBCHUNKS"
DB_SIGNATURE = b"DB\x00\x08\x00\x00\x00\x00"

# These are table identifiers observed in the community's documented FC26
# CmMgr structure. They are used only as structural requirements here; no
# gameplay meaning is inferred from a short name in this phase.
REQUIRED_TABLES = frozenset({"CZUM", "RrqT", "Knen", "mPrV", "lyxL", "onMQ"})

# FC27 removes mPrV and RrqT; DysP also absent. Minimum set validated across two saves.
REQUIRED_TABLES_FC27 = frozenset({"CZUM", "lyxL", "onMQ"})

# FC27 DB1 record sizes empirically confirmed from authentic FC 27 engine:
#   lyxL rec_size=188  (team records; 110 fields)
#   CZUM rec_size=156  (player records; 152 fields)
#   Knen rec_size=308  (player attribute detail; 52 fields)
#   onMQ rec_size=128  (squad/lineup records)
_FC27_DB1_REC_SIZE: dict[str, int] = {
    "lyxL": 188,
    "CZUM": 156,
    "Knen": 308,
    "onMQ": 128,
}


@dataclass(frozen=True)
class FieldInfo:
    shortname: str
    field_type: int
    bit_offset: int
    bit_depth: int


@dataclass(frozen=True)
class TableInfo:
    shortname: str
    directory_offset: int
    header_offset: int
    record_size: int
    valid_records: int
    field_count: int
    fields: tuple[FieldInfo, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class DatabaseInfo:
    index: int
    offset: int
    declared_size: int
    table_count: int
    tables: tuple[TableInfo, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class SnapshotInfo:
    source_path: str
    snapshot_path: str
    source_size: int
    snapshot_size: int
    source_sha256: str
    snapshot_sha256: str


@dataclass(frozen=True)
class StructuralReport:
    status: str
    compatibility: str
    snapshot: SnapshotInfo
    container_magic: str
    container_header_hex: str
    container_version_bytes: str
    databases: tuple[DatabaseInfo, ...]
    required_tables: tuple[str, ...]
    missing_required_tables: tuple[str, ...]
    schema_fingerprint: str | None
    schema_id: str | None
    warnings: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open_shared(path) as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def snapshot_file(source: Path, workspace: Path, *, durable: bool = True) -> SnapshotInfo:
    """Copy a source save into Scoutlas and verify it stayed stable.

    The source is opened only for reading. A changing source is rejected so a
    live/incomplete save cannot be silently parsed as a valid snapshot.
    ``durable=False`` skips the fsync for copies in a throw-away temporary folder.
    """

    source = source.expanduser().resolve()
    if not source.is_file():
        raise ContainerError(f"Source save is not a file: {source}")
    from .fc27_container import MAX_SAVE_FILE_BYTES
    if source.stat().st_size > MAX_SAVE_FILE_BYTES:
        raise ContainerError("Source file is too large to be a career save.")

    before = source.stat()
    # One short read into memory: Windows does not let the game overwrite a file that is still open here.
    data = read_shared(source)
    source_hash = hashlib.sha256(data).hexdigest()
    after = source.stat()
    if before.st_size != after.st_size or before.st_mtime_ns != after.st_mtime_ns:
        raise ContainerError("Source changed while it was being read; retry with the game closed.")

    import_dir = workspace.expanduser().resolve() / "imports"
    import_dir.mkdir(parents=True, exist_ok=True)
    hash_prefix = source_hash[:16]
    # Content identity wins over the source filename.  A user may rename the
    # same save before importing it again; that must not create a second
    # physical copy.  Existing copies are hash-verified before reuse.
    existing_candidates = sorted(import_dir.glob(f"*.{hash_prefix}.snapshot"))
    verified_existing = next(
        (candidate for candidate in existing_candidates if _sha256(candidate) == source_hash),
        None,
    )
    if existing_candidates and verified_existing is None:
        raise ContainerError(
            "An import with the same hash prefix exists but its full hash does not match."
        )
    base_name = source.name
    while base_name.lower().endswith(".snapshot"):
        base_name = base_name[:-len(".snapshot")]
    if base_name.lower().endswith(f".{hash_prefix}".lower()):
        base_name = base_name[:-(len(hash_prefix) + 1)]
    base_name = base_name or "career-save"
    target = verified_existing or (import_dir / f"{base_name}.{hash_prefix}.snapshot")
    if not target.exists():
        ensure_free_space(import_dir, before.st_size, SAFETY_RESERVE if durable else 50 * MB)
        fd, temp_name = tempfile.mkstemp(prefix=".scoutlas-", suffix=".partial", dir=import_dir)
        os.close(fd)
        temp_path = Path(temp_name)
        try:
            with temp_path.open("wb") as dst:
                dst.write(data)
                dst.flush()
                if durable:
                    os.fsync(dst.fileno())
            if _sha256(temp_path) != source_hash:
                raise ContainerError("Snapshot hash mismatch; refusing to parse the copy.")
            temp_path.replace(target)
        finally:
            temp_path.unlink(missing_ok=True)

    snapshot_hash = _sha256(target)
    if snapshot_hash != source_hash:
        raise ContainerError("Existing snapshot hash does not match the source; refusing to parse it.")

    return SnapshotInfo(
        source_path=str(source),
        snapshot_path=str(target),
        source_size=before.st_size,
        snapshot_size=target.stat().st_size,
        source_sha256=source_hash,
        snapshot_sha256=snapshot_hash,
    )


def _u16(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 2 > len(data):
        raise ContainerError(f"Truncated u16 at offset {offset}")
    return int.from_bytes(data[offset : offset + 2], "little")


def _u32(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 4 > len(data):
        raise ContainerError(f"Truncated u32 at offset {offset}")
    return int.from_bytes(data[offset : offset + 4], "little")


def _read_shortname(data: bytes, offset: int) -> str:
    if offset < 0 or offset + 4 > len(data):
        raise ContainerError(f"Truncated table identifier at offset {offset}")
    raw = data[offset : offset + 4]
    if any(byte < 0x20 or byte > 0x7E for byte in raw):
        raise ContainerError(f"Invalid table identifier bytes at offset {offset}")
    return raw.decode("ascii")



def _find_signatures(data: bytes) -> list[int]:
    positions: list[int] = []
    cursor = 0
    while True:
        found = data.find(DB_SIGNATURE, cursor)
        if found < 0:
            return positions
        positions.append(found)
        cursor = found + len(DB_SIGNATURE)


# ─────────────────────────────────────────────────────────────────────────────
# FC27 version detection and parsing
# ─────────────────────────────────────────────────────────────────────────────

def _fc27_payload_has_db(data: bytes) -> bool:
    """True when the save carries a Zstandard payload frame (FC27 career saves) that contains an EA DB.

    The raw bytes in front of that frame are compressed too, so the first raw DB signature can sit at a
    different offset, or lose a byte, from one save to the next (seen on a 5 Oct 2026 career save).
    The decoded payload is stable, so it is the reliable witness. Decoding the frame takes ~10 ms.
    """
    from .fc27_container import ZMAGIC, decode_zstd_frame
    pos = data.find(ZMAGIC)
    while pos >= 0:
        payload = decode_zstd_frame(data, pos)
        if payload is not None and len(payload) > 1_000_000:
            offset = payload.find(DB_SIGNATURE)
            # Inside the decoded payload the table count sits at +16, not at +12 as in the raw bytes.
            return (offset >= 0 and offset + 20 <= len(payload)
                    and 1 <= int.from_bytes(payload[offset + 16 : offset + 20], "little") <= 200)
        pos = data.find(ZMAGIC, pos + 4)
    return False


def detect_save_version(data: bytes) -> str:
    """Return 'fc27', 'fc26', or 'unknown' based on DB0 header layout.

    FC26: DB_SIGNATURE at some offset; table_count at +16 (small int), CRC at +20.
    FC27: DB_SIGNATURE at offset 2888; table_count at +12 (small int), CRC at +16.
    Detection: if bytes at DB0+12 form a plausible table_count and bytes at +16 do not,
    it is FC27; vice versa for FC26. An FC27 career save is recognised by its Zstandard payload first,
    because the raw bytes can carry extra padding after the first signature (seen on 2 and 12 Oct 2026
    saves: 4 zero bytes put a small value at +16 and the raw check fell through to FC26).
    """
    if not data.startswith(CONTAINER_MAGIC):
        return "unknown"
    if _fc27_payload_has_db(data):
        return "fc27"
    db0_off = data.find(DB_SIGNATURE)
    if db0_off < 0 or db0_off + 20 > len(data):
        return "unknown"
    tc_at_12 = int.from_bytes(data[db0_off + 12 : db0_off + 16], "little")
    tc_at_16 = int.from_bytes(data[db0_off + 16 : db0_off + 20], "little")
    # A valid table_count is 1..200; a CRC is typically > 100000.
    if 1 <= tc_at_12 <= 200 and tc_at_16 > 100_000:
        return "fc27"
    if 1 <= tc_at_16 <= 200 and tc_at_12 > 100_000:
        return "fc26"
    # Ambiguous - try FC26 first (backward-compatible default)
    if 1 <= tc_at_16 <= 200:
        return "fc26"
    return "unknown"


def _has_fc27_db1_directory_header(data: bytes, offset: int) -> bool:
    """Recognize the observed FC27 DB1 directory header without trusting rows.

    In real FC27 saves the DB1 header uses the FC27 DB0-style offsets:
    size at +8, table count at +12, CRC at +16, directory at +20. This is
    distinct from the two legacy DB1 layouts below. Recognition is deliberately
    conservative and only supports reporting the candidate; it does not validate
    table headers, row framing, or semantic fields.
    """
    if offset < 0 or offset + 20 > len(data) or data[offset : offset + 8] != DB_SIGNATURE:
        return False

    declared_size = _u32(data, offset + 8)
    table_count = _u32(data, offset + 12)
    if not 10 <= table_count <= 200 or not 100_000 < declared_size <= len(data) - offset:
        return False

    directory_start = offset + 20
    directory_end = directory_start + table_count * 8
    if directory_end > offset + declared_size:
        return False

    names: list[str] = []
    for index in range(table_count):
        entry = directory_start + index * 8
        try:
            names.append(_read_shortname(data, entry))
        except ContainerError:
            return False
        directory_offset = _u32(data, entry + 4)
        if directory_offset >= declared_size:
            return False

    return (
        len(set(names)) == table_count
        and REQUIRED_TABLES_FC27.issubset(names)
    )


def _find_db1_fc27(data: bytes) -> int | None:
    """Locate the FC27 DB1 block dynamically.

    FC27 DB1 comes in two variants across save files:
      Variant A (8-byte header): starts with DB_SIGNATURE (b"DB\\x00\\x08\\x00\\x00\\x00\\x00"),
        followed by u32 size (+8), u32 pad (+12), u32 count (+16), u32 CRC (+20),
        and directory at (+24).
      Variant B (2-byte header): starts with literal b"DB",
        followed by u32 size (+2), u32 pad (+6), u32 count (+10), u32 CRC (+14),
        and directory at (+18).
    """
    cursor = 50_000
    while cursor < len(data) - 30:
        pos = data.find(b"DB", cursor)
        if pos < 0:
            return None
        cursor = pos + 2

        # Some FC27 career saves use the DB0-style directory offsets for DB1:
        # count at +12 and directory at +20. Recognize the bounded directory,
        # but do not treat this as proof of table-row framing.
        if _has_fc27_db1_directory_header(data, pos):
            return pos

        # Check Variant A: 8-byte DB_SIGNATURE
        if pos + 8 <= len(data) and data[pos : pos + 8] == DB_SIGNATURE:
            if pos + 24 + 3 * 8 <= len(data):
                size = int.from_bytes(data[pos + 8 : pos + 12], "little")
                pad  = int.from_bytes(data[pos + 12 : pos + 16], "little")
                cnt  = int.from_bytes(data[pos + 16 : pos + 20], "little")
                if pad == 0 and 10 <= cnt <= 200 and 100_000 < size < 30_000_000:
                    try:
                        valid = all(
                            all(32 <= data[pos + 24 + i * 8 + j] <= 126 for j in range(4))
                            for i in range(3)
                        )
                        if valid:
                            return pos
                    except IndexError:
                        pass

        # Check Variant B: 2-byte "DB" signature
        if pos + 22 <= len(data):
            size = int.from_bytes(data[pos + 2 : pos + 6], "little")
            pad  = int.from_bytes(data[pos + 6 : pos + 10], "little")
            cnt  = int.from_bytes(data[pos + 10 : pos + 14], "little")
            if pad == 0 and 10 <= cnt <= 200 and 100_000 < size < 30_000_000:
                if pos + 18 + 3 * 8 <= len(data):
                    try:
                        valid = all(
                            all(32 <= data[pos + 18 + i * 8 + j] <= 126 for j in range(4))
                            for i in range(3)
                        )
                        if valid:
                            return pos
                    except IndexError:
                        pass
    return None


def _parse_database_fc27_db0(data: bytes, index: int, offset: int) -> DatabaseInfo:
    """Parse an FC27 DB0 block.

    Difference from FC26: table_count at +12 (not +16), directory at +20 (not +24).
    Table header format inside DB0 is the same as FC26 (magic, rec_size, valid_recs
    at +18, field_count at +24, fields at +36, 16-byte descriptors).
    """
    declared_size = _u32(data, offset + 8)
    table_count   = _u32(data, offset + 12)   # FC27: +12 not +16
    if not 0 < table_count <= 4096:
        raise ContainerError(f"FC27-DB0 {index}: invalid table count {table_count}")

    directory_start = offset + 20             # FC27: +20 not +24
    directory_end   = directory_start + table_count * 8
    tables_start    = directory_end + 4
    if tables_start > len(data):
        raise ContainerError(f"FC27-DB0 {index}: table directory truncated")

    tables: list[TableInfo] = []
    for table_index in range(table_count):
        entry          = directory_start + table_index * 8
        shortname      = _read_shortname(data, entry)
        directory_offset = _u32(data, entry + 4)
        header_offset  = tables_start + directory_offset
        record_size    = _u32(data, header_offset + 4)
        valid_records  = _u16(data, header_offset + 18)
        field_count    = data[header_offset + 24] if header_offset + 25 <= len(data) else -1
        if not 0 < record_size <= 100_000:
            # DB0 tables may have odd layouts; skip gracefully
            tables.append(
                TableInfo(
                    shortname=shortname,
                    directory_offset=directory_offset,
                    header_offset=header_offset,
                    record_size=1,
                    valid_records=0,
                    field_count=0,
                    fields=(),
                )
            )
            continue
        fields_start = header_offset + 36
        fields: list[FieldInfo] = []
        if 0 < field_count <= 4096:
            for fi in range(field_count):
                foff = fields_start + fi * 16
                if foff + 16 > len(data):
                    break
                field_type = _u32(data, foff)
                bit_offset = _u32(data, foff + 4)
                try:
                    field_name = _read_shortname(data, foff + 8)
                except ContainerError:
                    # Non-standard DB0 field metadata; keep remaining tables safe
                    fields.clear()
                    break
                bit_depth  = _u32(data, foff + 12)
                fields.append(FieldInfo(field_name, field_type, bit_offset, bit_depth))
        tables.append(
            TableInfo(
                shortname=shortname,
                directory_offset=directory_offset,
                header_offset=header_offset,
                record_size=record_size,
                valid_records=valid_records,
                field_count=field_count if 0 <= field_count <= 4096 else 0,
                fields=tuple(fields),
            )
        )

    return DatabaseInfo(index, offset, declared_size, table_count, tuple(tables))


def _load_fc27_field_manifest() -> dict[str, list[FieldInfo]]:
    """Load hardcoded FC27 DB1 field descriptors from the schema manifest.

    FC27 DB1 tables do NOT store field descriptors in the binary save file.
    The game engine uses compiled-in offsets.  We use FC26 bit_offsets, which
    are identical for FC27 (same underlying player data model).  The manifest
    `schemas/fc27_layout.json` is built from FC26 analysis.
    """
    from .resources import resource_path
    import json
    layout_path = resource_path("schemas", "fc27_layout.json")
    if not layout_path.is_file():
        return {}
    try:
        raw = json.loads(layout_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    result: dict[str, list[FieldInfo]] = {}
    for table_name, flist in raw.get("tables", {}).items():
        infos: list[FieldInfo] = []
        for f in flist:
            try:
                infos.append(
                    FieldInfo(
                        shortname=f["shortname"],
                        field_type=int(f["field_type"]),
                        bit_offset=int(f["bit_offset"]),
                        bit_depth=int(f["bit_depth"]),
                    )
                )
            except (KeyError, ValueError):
                pass
        result[table_name] = infos
    return result


def _parse_database_fc27_db1(data: bytes, index: int, offset: int) -> DatabaseInfo:
    """Parse an FC27 DB1 block.

    FC27 DB1 header layout:
      +0:  'DB' (2 bytes literal)
      +2:  declared_size (u32)
      +6:  padding zeros (u32, must be 0)
      +10: table_count (u32)
      +14: CRC (u32)
      +18: directory (table_count × 8 bytes of (name4, offset_u32))

    Table header layout (FC27 DB1 — differs from FC26 and FC27 DB0):
      FC27 DB1 table headers are 34 bytes; they do NOT contain a field
      descriptor area.  Records start immediately at header + 34.
      valid_records is stored at header + 28 as a u16.
      rec_size is NOT stored in the header and is hardcoded per table name.

    Field descriptors are injected from `schemas/fc27_layout.json` (built from
    FC26 analysis; bit_offsets are identical between FC26 and FC27).

    The header_offset stored in TableInfo is set to (records_start - 36) so that
    the existing `_record_start` helper (which adds 36) resolves to the correct
    records_start without code changes elsewhere.
    """
    # DB1 header
    is_8byte_sig = (offset + 8 <= len(data)) and (data[offset : offset + 8] == DB_SIGNATURE)
    if is_8byte_sig:
        dir_offset = 24
        declared_size = _u32(data, offset + 8)
        table_count   = _u32(data, offset + 16)
    else:
        dir_offset = 18
        declared_size = _u32(data, offset + 2)
        table_count   = _u32(data, offset + 10)

    if not 0 < table_count <= 4096:
        raise ContainerError(f"FC27-DB1 {index}: invalid table count {table_count}")

    directory_start = offset + dir_offset
    directory_end   = directory_start + table_count * 8
    tables_start    = directory_end + 4
    if tables_start > len(data):
        raise ContainerError(f"FC27-DB1 {index}: directory truncated")

    # Load hardcoded field manifests once
    field_manifest = _load_fc27_field_manifest()

    # FC27 DB1 table header constants
    FC27_DB1_HEADER_SIZE = 34           # records start at header + 34
    FC27_VRECORDS_OFFSET = 28           # valid_records at header+28 (u16)
    # For _record_start compatibility: header_offset + 36 + field_count*16 = records_start
    # We set field_count=0 and adjust header_offset accordingly.
    HEADER_OFFSET_ADJUST = FC27_DB1_HEADER_SIZE - 36  # = -2

    tables: list[TableInfo] = []
    for table_index in range(table_count):
        entry            = directory_start + table_index * 8
        shortname        = _read_shortname(data, entry)
        directory_offset = _u32(data, entry + 4)
        real_header      = tables_start + directory_offset

        # Read valid_records from empirically confirmed offset
        if real_header + 30 > len(data):
            continue
        valid_records = _u16(data, real_header + FC27_VRECORDS_OFFSET)

        # rec_size: hardcoded from analysis (not stored in FC27 DB1 header)
        record_size = _FC27_DB1_REC_SIZE.get(shortname, 0)
        if record_size == 0:
            # Unknown table — include structurally but with empty records
            record_size = 1
            valid_records = 0

        # Validate bounds
        records_start = real_header + FC27_DB1_HEADER_SIZE
        record_end    = records_start + record_size * valid_records
        if record_end > len(data):
            # Clamp to what fits
            valid_records = (len(data) - records_start) // max(record_size, 1)

        # Inject hardcoded field descriptors
        injected_fields = tuple(field_manifest.get(shortname, []))
        field_count = len(injected_fields)

        # Adjust header_offset so that _record_start(table) == records_start:
        # _record_start = header_offset + 36 + field_count*16
        # We want header_offset + 36 + field_count*16 = records_start
        # => header_offset = records_start - 36 - field_count * 16
        adjusted_header = records_start - 36 - field_count * 16

        tables.append(
            TableInfo(
                shortname=shortname,
                directory_offset=directory_offset,
                header_offset=adjusted_header,
                record_size=record_size,
                valid_records=valid_records,
                field_count=field_count,
                fields=injected_fields,
            )
        )

    return DatabaseInfo(index, offset, declared_size, table_count, tuple(tables))


def _parse_database(data: bytes, index: int, offset: int) -> DatabaseInfo:
    declared_size = _u32(data, offset + 8)
    table_count = _u32(data, offset + 16)
    if not 0 < table_count <= 4096:
        raise ContainerError(f"Database {index} has invalid table count {table_count}")

    directory_start = offset + 24
    directory_end = directory_start + table_count * 8
    tables_start = directory_end + 4
    if tables_start > len(data):
        raise ContainerError(f"Database {index} table directory is truncated")

    tables: list[TableInfo] = []
    for table_index in range(table_count):
        entry = directory_start + table_index * 8
        shortname = _read_shortname(data, entry)
        directory_offset = _u32(data, entry + 4)
        header_offset = tables_start + directory_offset
        record_size = _u32(data, header_offset + 4)
        valid_records = _u16(data, header_offset + 18)
        field_count = data[header_offset + 24] if header_offset + 25 <= len(data) else -1
        if not 0 < record_size <= 100_000:
            raise ContainerError(f"Table {shortname} has invalid record size {record_size}")
        if not 0 < field_count <= 4096:
            raise ContainerError(f"Table {shortname} has invalid field count {field_count}")

        fields_start = header_offset + 36
        fields: list[FieldInfo] = []
        for field_index in range(field_count):
            field_offset = fields_start + field_index * 16
            field_type = _u32(data, field_offset)
            bit_offset = _u32(data, field_offset + 4)
            field_name = _read_shortname(data, field_offset + 8)
            bit_depth = _u32(data, field_offset + 12)
            fields.append(FieldInfo(field_name, field_type, bit_offset, bit_depth))

        record_end = fields_start + field_count * 16 + record_size * valid_records
        if record_end > len(data):
            raise ContainerError(f"Table {shortname} records exceed file bounds")
        tables.append(
            TableInfo(
                shortname=shortname,
                directory_offset=directory_offset,
                header_offset=header_offset,
                record_size=record_size,
                valid_records=valid_records,
                field_count=field_count,
                fields=tuple(fields),
            )
        )

    return DatabaseInfo(index, offset, declared_size, table_count, tuple(tables))


def _schema_fingerprint(databases: tuple[DatabaseInfo, ...]) -> str:
    schema: list[dict[str, Any]] = []
    for database in databases:
        sorted_tables = sorted(database.tables, key=lambda table: table.shortname)
        schema.append(
            {
                "table_count": database.table_count,
                "tables": [
                    {
                        "name": table.shortname,
                        "record_size": table.record_size,
                        "field_count": table.field_count,
                        "fields": [asdict(field) for field in table.fields],
                    }
                    for table in sorted_tables
                ],
            }
        )
    payload = json.dumps(schema, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(payload).hexdigest()


def analyze_snapshot(snapshot: SnapshotInfo) -> StructuralReport:
    data = Path(snapshot.snapshot_path).read_bytes()
    warnings: list[str] = []
    if not data.startswith(CONTAINER_MAGIC):
        return StructuralReport(
            status="unsupported",
            compatibility="unknown",
            snapshot=snapshot,
            container_magic=data[:8].decode("ascii", errors="replace"),
            container_header_hex=data[:64].hex(),
            container_version_bytes="",
            databases=(),
            required_tables=tuple(sorted(REQUIRED_TABLES)),
            missing_required_tables=tuple(sorted(REQUIRED_TABLES)),
            schema_fingerprint=None,
            schema_id=None,
            warnings=("File does not start with the FBCHUNKS container magic.",),
        )

    version = detect_save_version(data)

    if version == "fc27":
        # ── FC27 path ──────────────────────────────────────────────────────
        required = REQUIRED_TABLES_FC27
        databases: list[DatabaseInfo] = []

        # Parse DB0 (FC27 layout: table_count at +12, dir at +20)
        db0_off = data.find(DB_SIGNATURE)
        if db0_off >= 0:
            try:
                databases.append(_parse_database_fc27_db0(data, 0, db0_off))
                warnings.append(f"FC27 DB0 parsed at offset {db0_off}.")
            except ContainerError as err:
                warnings.append(f"FC27 DB0 rejected: {err}")

        # Parse DB1 (dynamic find, FC27 DB1 layout)
        db1_off = _find_db1_fc27(data)
        unvalidated_db1_directory = False
        if db1_off is not None:
            if _has_fc27_db1_directory_header(data, db1_off):
                unvalidated_db1_directory = True
                warnings.append(
                    f"FC27 DB1 directory candidate recognized at offset {db1_off}; "
                    "table-row framing is unverified, so DB1 parsing and semantic decoding remain disabled."
                )
            else:
                try:
                    databases.append(_parse_database_fc27_db1(data, 1, db1_off))
                    warnings.append(f"FC27 DB1 parsed at offset {db1_off}.")
                except ContainerError as err:
                    warnings.append(f"FC27 DB1 rejected: {err}")
        else:
            warnings.append("FC27 DB1 block not found; player tables unavailable.")

        database_tuple = tuple(databases)
        table_names = {t.shortname for db in database_tuple for t in db.tables}
        missing = tuple(sorted(required - table_names))
        fingerprint = _schema_fingerprint(database_tuple) if database_tuple else None
        schema_entry = load_registry().get(fingerprint) if fingerprint else None

        if not databases:
            status = "unsupported"
            compatibility = "unknown"
            warnings.append("No FC27 databases could be parsed.")
        elif missing:
            status = "unsupported"
            compatibility = "partial"
            if unvalidated_db1_directory:
                warnings.append(
                    "Required table names occur in an unvalidated FC27 DB1 directory candidate; "
                    "they remain unavailable to semantic decoding until table-row framing is verified."
                )
            else:
                warnings.append(
                    f"FC27 required tables missing: {', '.join(missing)}; semantic decoding disabled."
                )
        else:
            # A registered directory fingerprint and a hardcoded logical row
            # width do not prove FC27 DB1's physical record framing. Keep the
            # directory visible for diagnostics, but never enable semantic
            # extraction until an independently verified row walk is registered.
            status = "unsupported_schema"
            compatibility = "fc27-directory-only-row-framing-unverified"
            warnings.append(
                "FC27 table directory was recognized, but DB1 row boundaries and field layout are not independently verified; "
                "semantic extraction is disabled."
            )

        return StructuralReport(
            status=status,
            compatibility=compatibility,
            snapshot=snapshot,
            container_magic=CONTAINER_MAGIC.decode("ascii"),
            container_header_hex=data[:64].hex(),
            container_version_bytes=data[8:12].hex(),
            databases=database_tuple,
            required_tables=tuple(sorted(required)),
            missing_required_tables=missing,
            schema_fingerprint=fingerprint,
            schema_id=None,
            warnings=tuple(warnings),
        )

    else:
        # ── FC26 path (unchanged) ──────────────────────────────────────────
        positions = _find_signatures(data)
        databases_fc26: list[DatabaseInfo] = []
        for index, offset in enumerate(positions):
            try:
                databases_fc26.append(_parse_database(data, index, offset))
            except ContainerError as error:
                warnings.append(f"Database at offset {offset} rejected: {error}")

        database_tuple = tuple(databases_fc26)
        table_names = {table.shortname for db in database_tuple for table in db.tables}
        missing = tuple(sorted(REQUIRED_TABLES - table_names))
        fingerprint = _schema_fingerprint(database_tuple) if database_tuple else None
        schema_entry = load_registry().get(fingerprint) if fingerprint else None
        if not positions:
            status = "unsupported"
            compatibility = "unknown"
            warnings.append("No embedded fifa_ng_db signature was found.")
        elif not databases_fc26:
            status = "unsupported"
            compatibility = "unknown"
            warnings.append("Embedded database signatures were found, but none passed structural validation.")
        elif missing:
            status = "unsupported"
            compatibility = "partial"
            warnings.append("Required structural tables are missing; semantic decoding is disabled.")
        elif schema_entry is None:
            status = "unsupported_schema"
            compatibility = "unknown-schema"
            warnings.append("The structural fingerprint is not in the supported schema manifest; semantic decoding is disabled.")
        else:
            status = "structure_supported"
            compatibility = str(schema_entry["id"])
            warnings.append("Structural schema is supported; semantic extraction uses the separate verified field manifest.")

        return StructuralReport(
            status=status,
            compatibility=compatibility,
            snapshot=snapshot,
            container_magic=CONTAINER_MAGIC.decode("ascii"),
            container_header_hex=data[:64].hex(),
            container_version_bytes=data[8:12].hex(),
            databases=database_tuple,
            required_tables=tuple(sorted(REQUIRED_TABLES)),
            missing_required_tables=missing,
            schema_fingerprint=fingerprint,
            schema_id=str(schema_entry["id"]) if schema_entry else None,
            warnings=tuple(warnings),
        )
