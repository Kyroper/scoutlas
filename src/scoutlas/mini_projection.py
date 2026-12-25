"""Shared six-field mini contract for preview, reader and writer preparation.

Presence, confidence and provenance are independent.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import hashlib
import json
from collections.abc import Iterable, Mapping
from typing import Any

FIELDS = ("team_id", "league_id", "roster_status", "loan_status", "contract_year", "contract_status")
VERSION = "mini-projection-v1"
CONFIDENCES = {"VERIFIED", "COMPUTED", "UNKNOWN", "MISSING"}


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass(frozen=True)
class FieldState:
    value: Any = None
    presence: str = "ABSENT"
    confidence: str = "MISSING"
    provenance: tuple[str, ...] = ()


def state(value: Any, confidence: str, provenance: Iterable[str] = ()) -> FieldState:
    confidence = confidence if confidence in CONFIDENCES else "UNKNOWN"
    return FieldState(value, "ABSENT" if value is None else "PRESENT", confidence,
                      tuple(sorted(set(p for p in provenance if p))))


def normalize_field(field: str, value: FieldState) -> FieldState:
    """Normalize at every boundary, including directly constructed FieldState.

    A source's VERIFIED tag cannot turn raw contract year 0 into a known year.
    Unknown raw values remain observable without becoming eligible patch data.
    There is no mapped CLEARED/tombstone representation in this version.
    """
    if field not in FIELDS or not isinstance(value, FieldState):
        raise ValueError("Expected a canonical mini field, not a flat/status payload")
    if value.presence not in {"PRESENT", "ABSENT"}:
        raise ValueError("Unsupported presence/tombstone")
    if value.presence == "ABSENT" and value.value is not None:
        raise ValueError("ABSENT cannot carry a value")
    confidence = value.confidence if value.confidence in CONFIDENCES else "UNKNOWN"
    if isinstance(value.provenance, (str, bytes)) or not all(
        isinstance(p, str) and p for p in value.provenance
    ):
        raise ValueError("Invalid field provenance")
    provenance = tuple(sorted(set(value.provenance)))
    if value.value is not None and confidence == "MISSING":
        confidence = "UNKNOWN"
    if confidence == "VERIFIED" and (value.value is None or not provenance):
        confidence = "UNKNOWN"
    if field == "contract_year" and value.value is not None:
        if type(value.value) is not int or not 1 <= value.value <= 9999:
            confidence = "UNKNOWN"
    if field in {"contract_status", "loan_status"} and value.value is not None:
        if not isinstance(value.value, str) or not value.value:
            confidence = "UNKNOWN"
    normalized_value = value.value
    if field in {"team_id", "league_id"} and value.value is not None:
        if isinstance(value.value, (list, tuple)) and all(type(v) is int for v in value.value):
            normalized_value = tuple(sorted(set(value.value)))
        elif confidence == "VERIFIED":
            confidence = "UNKNOWN"
    return FieldState(normalized_value, value.presence, confidence, provenance)


def normalize_projection(fields: Mapping[str, FieldState]) -> dict[str, FieldState]:
    if not isinstance(fields, Mapping):
        raise ValueError("Expected canonical field mapping")
    return {field: normalize_field(field, value) for field, value in fields.items()}


def _weakest(values: Iterable[str]) -> str:
    values = list(values)
    if not values:
        return "MISSING"
    if any(v not in {"VERIFIED", "COMPUTED"} for v in values):
        return "UNKNOWN"
    return "COMPUTED" if "COMPUTED" in values else "VERIFIED"


def _scalar(player: Mapping[str, Any], field: str) -> FieldState:
    fields = player.get("fields") or {}
    evidence = (player.get("field_evidence") or {}).get(field)
    statuses = player.get("field_status") or {}
    if not isinstance(evidence, Mapping):
        value = fields.get(field, player.get(field))
        return normalize_field(field, state(value, "UNKNOWN" if value is not None else "MISSING"))
    value = evidence.get("value")
    confidence = evidence.get("status", "UNKNOWN")
    if field in statuses and statuses[field] != confidence:
        confidence = "UNKNOWN"
    if field in fields and fields[field] != value:
        confidence = "UNKNOWN"
    provenance, source = evidence.get("provenance"), evidence.get("source")
    if not provenance or not source:
        confidence = "UNKNOWN"
    return normalize_field(field, state(value, confidence,
        [f"{provenance}|{source}"] if provenance and source else []))


def project_player(player: Mapping[str, Any], *, verified_save_links: bool = False,
                   loan_proof: FieldState | None = None) -> dict[str, FieldState]:
    """Decode all link ID sets; never use primary-link names as identity.

    verified_save_links must only be set for verified RrqT/history adapter rows.
    Team IDs come from SAVE:RrqT.mCXg. League proof comes from every link's
    separate reference confidence. No general player.status fallback exists.
    """
    result = {f: FieldState() for f in FIELDS}
    links = player.get("links")
    if isinstance(links, list) and links and all(isinstance(link, Mapping) for link in links):
        teams = tuple(sorted({link["team_id"] for link in links if type(link.get("team_id")) is int}))
        complete = all(type(link.get("team_id")) is int for link in links)
        result["team_id"] = state(teams or None, "VERIFIED" if verified_save_links and complete else "UNKNOWN",
                                  ["SAVE|RrqT.mCXg"])
        leagues = tuple(sorted({link["league_id"] for link in links if type(link.get("league_id")) is int}))
        confidences = [link.get("league_status", "MISSING") if type(link.get("league_id")) is int
                       and link.get("league_provenance") and link.get("league_source") else "UNKNOWN" for link in links]
        provenance = [f"{link['league_provenance']}|{link['league_source']}" for link in links
                      if link.get("league_provenance") and link.get("league_source")]
        result["league_id"] = state(leagues or None, _weakest(confidences), provenance)
        # resolve_team_scope returns confidence tokens, not roster membership.
        # Do not turn reference coverage changes into player roster changes.
    for field in ("loan_status", "contract_year", "contract_status"):
        result[field] = _scalar(player, field)
    observed = result["loan_status"]
    # An old evidence label alone does not prove that the entire source table
    # existed and was read. Revalidation never backfills a MISSING baseline.
    if loan_proof is None:
        result["loan_status"] = state(observed.value,
            "UNKNOWN" if observed.value is not None else "MISSING", observed.provenance)
    elif observed.confidence == "VERIFIED":
        proof = normalize_field("loan_status", loan_proof)
        result["loan_status"] = proof if proof.value == observed.value or proof.value is None else state(
            proof.value, "UNKNOWN", proof.provenance)
    return result


def project_players(players: Iterable[Mapping[str, Any]], *, verified_save_links: bool = False,
                    loan_proofs: Mapping[int, FieldState] | None = None
                    ) -> tuple[dict[int, dict[str, FieldState]], list[dict[str, Any]]]:
    grouped: dict[int, list[Mapping[str, Any]]] = defaultdict(list)
    review = []
    for player in players:
        player_id = player.get("player_id")
        if type(player_id) is not int:
            review.append({"player_id": None, "reason": "MISSING_PLAYER_ID"})
        else:
            grouped[player_id].append(player)
    result = {}
    for player_id, rows in sorted(grouped.items()):
        if len(rows) != 1:
            review.append({"player_id": player_id, "reason": "DUPLICATE_OCCURRENCE", "count": len(rows)})
            continue
        result[player_id] = project_player(rows[0], verified_save_links=verified_save_links,
            loan_proof=loan_proofs.get(player_id) if loan_proofs is not None else None)
    return result, review


def eligible(value: FieldState) -> bool:
    # No mapped CLEARED/tombstone source exists: NULL/empty cannot clear a field.
    return (isinstance(value, FieldState) and value.presence == "PRESENT"
            and value.confidence == "VERIFIED" and value.value is not None
            and value.value not in ("", (), [])
            and bool(value.provenance))


@dataclass
class PatchPlan:
    changes: dict[int, dict[str, FieldState]]
    review: list[dict[str, Any]]

    @property
    def action(self) -> str:
        return "patch_candidate" if self.changes else ("MANUAL_REVIEW" if self.review else "no_relevant_changes")


def plan_patch(baseline: Mapping[int, Mapping[str, FieldState]],
               incoming: Mapping[int, Mapping[str, FieldState]]) -> PatchPlan:
    for projection in (baseline, incoming):
        if any(type(pid) is not int for pid in projection):
            raise ValueError("Player IDs must be canonical integers")
    baseline = {pid: normalize_projection(fields) for pid, fields in baseline.items()}
    incoming = {pid: normalize_projection(fields) for pid, fields in incoming.items()}
    changes: dict[int, dict[str, FieldState]] = {}
    review: list[dict[str, Any]] = []
    for player_id in sorted(baseline.keys() | incoming.keys()):
        if player_id not in baseline or player_id not in incoming:
            review.append({"player_id": player_id, "reason": "VISIBILITY_CHANGE_ONLY"})
            continue
        for field in FIELDS:
            before = baseline[player_id].get(field, FieldState())
            after = incoming[player_id].get(field, FieldState())
            if before == after:
                continue
            if (before.value == after.value and before.presence == after.presence
                    and not eligible(before) and not eligible(after)):
                # Unchanged unknown data is a coverage limitation, not an event.
                # A loss of previously verified evidence still needs review.
                continue
            reason = None
            if not eligible(after):
                reason = "COMPUTED_REQUIRES_REVIEW" if after.confidence == "COMPUTED" else "UNKNOWN_OR_MISSING_BASELINE_PRESERVED"
            elif not eligible(before):
                reason = "BASELINE_NOT_VERIFIED"
            elif before.provenance != after.provenance:
                reason = "PROVENANCE_CHANGED"
            elif before.value != after.value:
                changes.setdefault(player_id, {})[field] = after
            if reason:
                review.append({"player_id": player_id, "field": field, "reason": reason,
                               "before": before.confidence, "after": after.confidence, "baseline_preserved": True})
    return PatchPlan(changes, review)


def canonical_patch_fingerprint(changes: Mapping[int, Mapping[str, FieldState]]) -> str:
    """Actual eligible values and IDs only; date/evidence/mask JSON excluded."""
    payload = []
    for player_id, fields in sorted(changes.items()):
        if type(player_id) is not int:
            raise ValueError("Player IDs must be canonical integers")
        values, _, _, _ = storage_masks(fields)
        if values:
            payload.append({"player_id": player_id, "values": values})
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def storage_masks(fields: Mapping[str, FieldState]) -> tuple[dict, dict, dict, dict]:
    fields = normalize_projection(fields)
    if any(f not in FIELDS or not eligible(v) for f, v in fields.items()):
        raise ValueError("Mini changes must contain only eligible canonical fields")
    return (
        {f: fields[f].value for f in FIELDS if f in fields},
        {f: "PRESENT" if f in fields else "ABSENT" for f in FIELDS},
        {f: fields[f].confidence if f in fields else "MISSING" for f in FIELDS},
        {f: list(fields[f].provenance) if f in fields else [] for f in FIELDS},
    )


def decode_projection_masks(values: Mapping[str, Any], presence: Mapping[str, str],
                            confidence: Mapping[str, str],
                            provenance: Mapping[str, Iterable[str]]) -> dict[str, FieldState]:
    """Memory-only decoder for the candidate storage contract, not v006 repair.

    Missing confidence never inherits VERIFIED from PRESENT. Raw 0 observations
    remain PRESENT/UNKNOWN. Only eligible storage_masks are future write data.
    """
    if any(set(mask) - set(FIELDS) for mask in (values, presence, confidence, provenance)):
        raise ValueError("Out-of-scope mini field")
    result = {}
    for field in FIELDS:
        mask = presence.get(field, "ABSENT")
        if mask == "PRESENT" and field not in values:
            raise ValueError("PRESENT field is missing its value")
        proof = provenance.get(field, ())
        if isinstance(proof, (str, bytes)):
            raise ValueError("Provenance must be a sequence of source identifiers")
        result[field] = normalize_field(field, FieldState(
            values.get(field), mask,
            confidence.get(field, "MISSING" if mask == "ABSENT" else "UNKNOWN"),
            tuple(proof)))
    return result


def decode_legacy_row(row: Mapping[str, Any]) -> dict[str, FieldState]:
    """v006 has no field provenance: PRESENT never implies VERIFIED."""
    mask = json.loads(row.get("presence_mask") or "{}")
    result = {}
    for field in FIELDS:
        value = row.get(field) if mask.get(field) == "PRESENT" else None
        confidence = "MISSING" if value is None else "UNKNOWN"
        if field == "roster_status" and value in {"COMPUTED", "UNKNOWN"}:
            confidence = value
        result[field] = normalize_field(field,
            state(value, confidence, ["LEGACY_UNVERIFIED|v006"] if value is not None else []))
    return result
