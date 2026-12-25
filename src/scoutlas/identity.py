from __future__ import annotations

"""Deterministic player-name identity resolution with explicit provenance."""

from collections.abc import Mapping
from typing import Any


IDENTITY_FIELDS = (
    "first_name",
    "last_name",
    "common_name",
    "display_name",
    "search_aliases",
    "name_resolution_status",
    "name_resolution_kind",
    "name_resolution_completeness",
    "name_resolution_source",
)


FC26_ADAPTER = "installed_fc26_BGwe"
FC27_ADAPTER = "installed_fc27_BGwe"
# How the name source was written for FC27 players while Scoutlas shipped one fixed database.
_FIRST_FC27_SOURCE = {
    "adapter": FC26_ADAPTER,
    "game_data_sha256": "92938136ad6a0e1ba272cecf5df07ddc2a38bbe18913df5c5b253206acb18641",
}


def hashable_identity(identity: Mapping[str, Any]) -> dict[str, Any]:
    """Identity as it enters a player's content hash.

    A game update replaces the database file but not a player's name. If the file's id entered the hash,
    every player of the next import would be stored again as changed.
    """
    source = identity.get("name_resolution_source")
    if isinstance(source, Mapping) and source.get("adapter") == FC27_ADAPTER:
        return {**identity, "name_resolution_source": {**source, **_FIRST_FC27_SOURCE}}
    return dict(identity)


def resolve_player_identity(
    name_ids: Mapping[str, Any],
    names: Mapping[int, str],
    *,
    game_data_sha256: str | None,
    adapter: str = FC26_ADAPTER,
) -> dict[str, Any]:
    """Resolve only exact installed-data IDs; never infer a missing name part."""

    first = names.get(name_ids.get("first_name_id"))
    last = names.get(name_ids.get("last_name_id"))
    common = names.get(name_ids.get("common_name_id"))

    if first and last:
        display = f"{first} {last}"
        kind = "FULL_NAME"
        completeness = "FULL"
    elif common:
        display = common
        kind = "COMMON_NAME_ONLY"
        completeness = "PARTIAL"
    elif first:
        display = first
        kind = "FIRST_NAME_ONLY"
        completeness = "PARTIAL"
    elif last:
        display = last
        kind = "LAST_NAME_ONLY"
        completeness = "PARTIAL"
    else:
        display = None
        kind = "UNRESOLVED"
        completeness = "NONE"

    status = "VERIFIED" if display else "UNKNOWN"
    return {
        "first_name": first,
        "last_name": last,
        "common_name": common,
        "display_name": display,
        # Keep the exact common-name label available to search even when it is
        # identical to the preferred display name. Deduplication belongs to a
        # future search index, not to identity provenance.
        "search_aliases": [common] if common else [],
        "name_resolution_status": status,
        "name_resolution_kind": kind,
        "name_resolution_completeness": completeness,
        "name_resolution_source": {
            "scope": "REFERENCE",
            "adapter": adapter,
            "game_data_sha256": game_data_sha256,
        },
    }


def identity_from_player(player: Mapping[str, Any]) -> dict[str, Any]:
    """Return the persistable identity contract from an enriched player."""

    return {key: player.get(key) for key in IDENTITY_FIELDS}


def apply_identity(player: dict[str, Any], identity: Mapping[str, Any]) -> None:
    """Attach identity fields and their confidence without touching save IDs."""

    player.update(identity)
    player["name_status"] = identity["name_resolution_status"]
    field_status = player.setdefault("field_status", {})
    for field in ("first_name", "last_name", "common_name"):
        field_status[field] = "VERIFIED" if identity.get(field) else "UNKNOWN"
    field_status["display_name"] = identity["name_resolution_status"]
    # Retain the historical aggregate key while consumers migrate to the
    # explicit identity contract.
    field_status["name"] = identity["name_resolution_status"]
