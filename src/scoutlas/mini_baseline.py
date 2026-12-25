"""Read-only, field-safe replay of the patches anchored to one full snapshot."""
from __future__ import annotations

import json
import sqlite3

from .mini_projection import (
    VERSION, canonical_patch_fingerprint, decode_projection_masks,
    plan_patch, storage_masks,
)


def replay_mini_baseline(connection, snapshot_id, career_id, branch_id, players, date):
    """Return effective fields/date and diagnostics without altering any input.

    A legacy or damaged patch is one baseline diagnostic, never a reason to
    demote every player. Only APPLIED patches in the exact anchor/scope enter
    the chain. The caller can reject persistence when diagnostics are present.
    """
    current = {pid: dict(fields) for pid, fields in players.items()}
    applied, diagnostics = [], []
    columns = {r[1] for r in connection.execute('PRAGMA table_info(mini_updates)')}
    if not columns:
        return current, date, applied, diagnostics
    version = 'projection_version' if 'projection_version' in columns else 'NULL'
    headers = connection.execute(
        f'SELECT mini_update_id,patch_date,previous_patch_date,patch_date_status,{version},patch_fingerprint '
        "FROM mini_updates WHERE career_id=? AND branch_id=? AND previous_snapshot_id=? AND status='APPLIED' "
        'ORDER BY patch_date,mini_update_id', (career_id, branch_id, snapshot_id))
    for update_id, patch_date, previous_date, status, version, fingerprint in headers:
        try:
            if version != VERSION:
                raise ValueError('LEGACY_PATCH_UNVERIFIED')
            if not date or status != 'VERIFIED' or previous_date != date or not patch_date or patch_date < date:
                raise ValueError('INVALID_PATCH_CHRONOLOGY')
            changes = {}
            for pid, values, presence, confidence, provenance in connection.execute(
                'SELECT player_id,projection_json,presence_mask,confidence_mask,provenance_mask '
                'FROM mini_update_player_changes WHERE mini_update_id=? ORDER BY player_id', (update_id,)):
                if pid in changes:
                    raise ValueError('DUPLICATE_PATCH_PLAYER')
                decoded = decode_projection_masks(*[json.loads(s or '{}') for s in (values, presence, confidence, provenance)])
                changes[pid] = {f: v for f, v in decoded.items() if v.presence == 'PRESENT'}
                storage_masks(changes[pid])
            if canonical_patch_fingerprint(changes) != fingerprint:
                raise ValueError('PATCH_CONTENT_MISMATCH')
            for pid in changes:
                if pid not in current:
                    raise ValueError('UNPROVEN_PLAYER_VISIBILITY')
            # plan_patch judges every player on its own and only plan.changes is read below, so
            # diffing just the players this patch touches gives the identical result without
            # re-normalising all ~21.6k baseline players for every stored Mini.
            touched = {pid: current[pid] for pid in changes}
            candidate = {pid: {**current[pid], **fields} for pid, fields in changes.items()}
            plan = plan_patch(touched, candidate)
            # Reject only the affected field if a newer decoder no longer
            # supports its old confidence; retain independent team/contracts.
            rejected = [(pid, f) for pid, fields in changes.items() for f in fields
                        if current[pid].get(f) != fields[f] and f not in plan.changes.get(pid, {})]
            for pid, field in rejected:
                diagnostics.append({'mini_update_id': update_id, 'player_id': pid,
                                    'field': field, 'reason': 'PATCH_FIELD_NOT_REVALIDATED'})
            for pid, fields in plan.changes.items():
                current[pid].update(fields)
            date = patch_date
            applied.append(update_id)
        except (ValueError, TypeError, KeyError, sqlite3.Error) as exc:
            diagnostics.append({'mini_update_id': update_id, 'reason': str(exc)})
            break
    return current, date, applied, diagnostics
