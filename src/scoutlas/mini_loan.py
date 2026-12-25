"""Mini-only loan membership proof; full parser/history semantics are unchanged."""
from __future__ import annotations

from collections import Counter
from typing import Iterable

from .container import StructuralReport
from .mini_projection import FieldState, state
from .semantic import _table_records

MEMBERSHIP_SOURCE = "SAVE|ZrAO.ykFq:complete-membership-v1"


def loan_membership_projection(
    data: bytes, structural: StructuralReport, player_ids: Iterable[int],
) -> tuple[dict[int, FieldState], list[dict]]:
    """Distinguish an absent table from absence inside a validated complete table.

    Absence proves no row was observed, NOT that a loan was explicitly cleared.
    NOT_ON_LOAN is retained only as UNKNOWN until independent OFF/CLEARED proof
    is mapped. No parent-club, end-date or loan-type
    interpretation is added. Duplicate loan IDs remain UNKNOWN diagnostics.
    Callers must bind data and structural to a stable, hash-matched source.
    """
    player_ids = set(player_ids)
    if any(type(pid) is not int for pid in player_ids):
        raise ValueError("Canonical player IDs required")
    tables = [t for db in structural.databases for t in db.tables if t.shortname == "ZrAO"]
    if structural.status != "structure_supported":
        return {pid: state(None, "UNKNOWN") for pid in player_ids}, [{"reason": "UNSUPPORTED_LOAN_SOURCE"}]
    if not tables:
        return {pid: FieldState() for pid in player_ids}, [{"reason": "LOAN_TABLE_MISSING"}]
    if len(tables) != 1:
        return {pid: state(None, "UNKNOWN") for pid in player_ids}, [{"reason": "AMBIGUOUS_LOAN_TABLE"}]
    table = tables[0]
    fields = {f.shortname: f for f in table.fields}
    pid_field = fields.get("ykFq")
    if pid_field is None or pid_field.field_type != 3 or pid_field.bit_depth != 19:
        return {pid: state(None, "UNKNOWN") for pid in player_ids}, [{"reason": "LOAN_FIELD_UNMAPPED"}]
    start = table.header_offset + 36 + table.field_count * 16
    if start < 0 or start + table.record_size * table.valid_records > len(data):
        return {pid: state(None, "UNKNOWN") for pid in player_ids}, [{"reason": "INCOMPLETE_LOAN_TABLE"}]
    try:
        records = list(_table_records(data, table))
    except (ValueError, IndexError, RuntimeError):
        return {pid: state(None, "UNKNOWN") for pid in player_ids}, [{"reason": "UNREADABLE_LOAN_TABLE"}]
    if len(records) != table.valid_records or any(
        type(row.get("ykFq")) is not int or row["ykFq"] <= 0 for row in records
    ):
        return {pid: state(None, "UNKNOWN") for pid in player_ids}, [{"reason": "INVALID_LOAN_MEMBERSHIP"}]
    counts = Counter(row["ykFq"] for row in records)
    review = [{"player_id": pid, "reason": "DUPLICATE_LOAN_RECORD", "count": count}
              for pid, count in sorted(counts.items()) if count > 1]
    result = {}
    for pid in sorted(player_ids):
        result[pid] = state("ON_LOAN" if pid in counts else "NOT_ON_LOAN",
                            "UNKNOWN",
                            [MEMBERSHIP_SOURCE])
    return result, review
