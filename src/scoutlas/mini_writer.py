"""Shared mini writer preparation; persistence is fail-closed pending audit.

The former v006 INSERT path discarded confidence/provenance and accepted a
flat VERIFIED/0 contract value without checking its baseline. It is deliberately
not callable while real-data, source-scope and storage gates remain open.
This module does not import the full snapshot writer or run migrations.
"""
from __future__ import annotations

import sqlite3
from typing import Any, Mapping

from .mini_projection import (
    FieldState, canonical_patch_fingerprint, plan_patch, storage_masks,
)


def prepare_mini_update(
    baseline_players: Mapping[int, Mapping[str, FieldState]],
    incoming_players: Mapping[int, Mapping[str, FieldState]],
) -> dict[str, Any]:
    """Pure preparation, not source identity validation or write authorization.

    Only canonical per-field states are accepted. No general status fallback,
    caller-supplied date, full player payload or enrichment enters the content.
    The baseline transition policy is shared with the in-memory reader.
    """
    plan = plan_patch(baseline_players, incoming_players)
    rows = []
    for player_id, fields in sorted(plan.changes.items()):
        values, presence, confidence, provenance = storage_masks(fields)
        rows.append({"player_id": player_id, "values": values,
                     "presence_mask": presence, "confidence_mask": confidence,
                     "provenance_mask": provenance})
    return {"action": plan.action, "change_count": len(rows), "changes": rows,
            "patch_fingerprint": canonical_patch_fingerprint(plan.changes),
            "review": plan.review, "persisted": False}


def write_mini_update(
    connection: sqlite3.Connection,
    *,
    career_id: int,
    branch_id: int,
    source_sha256: str,
    patch_players: Mapping[int, Mapping[str, FieldState]],
    patch_date: str | None,
    patch_date_status: str = "UNKNOWN",
    previous_patch_date: str | None = None,
    previous_snapshot_id: int | None = None,
    source_path: str | None = None,
    baseline_players: Mapping[int, Mapping[str, FieldState]] | None = None,
) -> dict[str, Any]:
    """Non-writing safety gate retained under the previous entry-point name.

    A missing scope is hard rejected. An existing scope is NOT proof of source
    identity: persistence stays blocked until actual source fingerprint,
    baseline chronology, lossless masks and scratch transaction tests pass.
    This BLOCKED result is not a manually approvable wrong-scope review.
    There is intentionally no flag enabling the old INSERT implementation.
    Call prepare_mini_update for memory-only contract diagnostics.
    """
    result = {"mini_update_id": None, "change_count": 0, "persisted": False}
    if type(career_id) is not int or type(branch_id) is not int:
        return {**result, "action": "REJECTED_WRONG_SCOPE"}
    scope = connection.execute(
        "SELECT 1 FROM branches b JOIN careers c ON c.career_id=b.career_id "
        "WHERE b.career_id=? AND b.branch_id=?", (career_id, branch_id),
    ).fetchone()
    if scope is None:
        return {**result, "action": "REJECTED_WRONG_SCOPE"}
    blocked = {**result, "action": "BLOCKED_PERSISTENCE_NOT_READY"}
    if baseline_players is None:
        return {**blocked, "reason": "CANONICAL_BASELINE_REQUIRED"}
    try:
        prepared = prepare_mini_update(baseline_players, patch_players)
    except (TypeError, ValueError) as exc:
        return {**blocked, "reason": "INVALID_CANONICAL_PROJECTION",
                "message": str(exc)}
    return {**blocked, "reason": "PERSISTENCE_GATES_PENDING",
            "preparation": prepared}
