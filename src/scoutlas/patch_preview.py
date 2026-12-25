"""Read-only, in-memory roster patch preview helpers.

This module deliberately has no SQLite or filesystem dependencies.  It is the
Phase 1 seam between a full snapshot and a future append-only patch store.
Only verified roster/transfer fields enter a separate diagnostic overlay; the
full-snapshot payload and its evidence are retained verbatim.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping

from .mini_projection import FieldState, normalize_projection, plan_patch, project_players, project_player


def merge_projection_patch(baseline: Mapping[int, Mapping[str, FieldState]],
                           changes: Mapping[int, Mapping[str, FieldState]]) -> dict:
    merged = {pid: deepcopy(normalize_projection(fields)) for pid, fields in baseline.items()}
    incoming = deepcopy(merged)
    for player_id, fields in changes.items():
        if player_id not in merged:
            continue
        incoming[player_id].update(normalize_projection(fields))
    # Reader and preparation use the same baseline transition gate. A directly
    # supplied VERIFIED/0 object cannot bypass the shared normalization.
    for player_id, fields in plan_patch(merged, incoming).changes.items():
        merged[player_id].update(deepcopy(fields))
    return merged


def merge_virtual_roster_patch(
    full_players: list[Mapping[str, Any]],
    patch_players: Mapping[int, Mapping[str, FieldState]],
) -> list[dict[str, Any]]:
    """Diagnostic preview for the candidate shared canonical change plan.

    Persistent writer activation is gated pending the real-data audit. This is
    not a Players serializer: labels/primary-link presentation stay deferred.
    The original payload stays unchanged, including its evidence. New values
    live in mini_projection with their own confidence/provenance so a new
    contract value cannot accidentally reuse the old full snapshot's proof.
    """
    baseline, _ = project_players(full_players, verified_save_links=True)
    incoming = {**baseline, **patch_players}
    plan = plan_patch(baseline, incoming)
    projection = merge_projection_patch(baseline, plan.changes)
    merged: list[dict[str, Any]] = []
    for source in full_players:
        player = deepcopy(dict(source))
        player["mini_projection"] = deepcopy(projection.get(player.get("player_id")))
        merged.append(player)
    return merged


def virtual_patch_projection(player: Mapping[str, Any]) -> dict[str, FieldState]:
    """Return a diagnostic roster projection, not a UI-ready player payload."""

    return project_player(player, verified_save_links=True)
