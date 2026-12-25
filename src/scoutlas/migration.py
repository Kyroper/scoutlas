from __future__ import annotations

"""Versioned, sequential schema migration system for the Scoutlas history database.

Each migration is a named tuple of (version, description, steps).  A step is
either a plain SQL string or a callable ``(connection) -> None`` for operations
that need runtime checks (e.g. idempotent ALTER TABLE ADD COLUMN).

Migrations run inside a SAVEPOINT; a failure rolls back the entire version and
raises ContainerError so the caller can report the problem without leaving the
database in a partial state.

The ``schema_migrations`` table itself is created with CREATE TABLE IF NOT
EXISTS so it is safe to call on a brand-new or a pre-migration database.
"""

import sqlite3
from datetime import datetime, timezone
from typing import Any, Callable, NamedTuple, Union

from .errors import ContainerError

# A step is either a SQL string or a callable that receives the connection.
_Step = Union[str, Callable[[sqlite3.Connection], None]]


class _Migration(NamedTuple):
    version: str
    description: str
    steps: list[_Step]


# ---------------------------------------------------------------------------
# Helpers for idempotent DDL
# ---------------------------------------------------------------------------

def _add_column_if_missing(
    connection: sqlite3.Connection,
    table: str,
    column: str,
    definition: str,
) -> None:
    """ALTER TABLE ADD COLUMN only when the column does not already exist."""

    columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
    if column not in columns:
        connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _v001_add_career_id(connection: sqlite3.Connection) -> None:
    _add_column_if_missing(
        connection, "snapshots", "career_id",
        "INTEGER REFERENCES careers(career_id)",
    )


def _v001_add_branch_id(connection: sqlite3.Connection) -> None:
    _add_column_if_missing(
        connection, "snapshots", "branch_id",
        "INTEGER REFERENCES branches(branch_id)",
    )


def _v002_add_scope_metadata(connection: sqlite3.Connection) -> None:
    """Add nullable-by-contract scope metadata without assigning old rows."""

    for table in ("careers", "branches"):
        _add_column_if_missing(connection, table, "gender_scope", "TEXT NOT NULL DEFAULT 'UNKNOWN'")
        _add_column_if_missing(connection, table, "scope_source", "TEXT NOT NULL DEFAULT 'UNKNOWN'")
        _add_column_if_missing(connection, table, "scope_status", "TEXT NOT NULL DEFAULT 'UNKNOWN'")
        _add_column_if_missing(connection, table, "competition_scope", "TEXT NOT NULL DEFAULT 'UNKNOWN'")


def _v004_add_fingerprint_columns(connection: sqlite3.Connection) -> None:
    """Add composite fingerprint columns to careers and branches without inventing values."""

    for table in ("careers", "branches"):
        _add_column_if_missing(connection, table, "manager_id", "INTEGER")
        _add_column_if_missing(connection, table, "manager_head_id", "INTEGER")
        _add_column_if_missing(connection, table, "career_epoch", "INTEGER")
        _add_column_if_missing(connection, table, "manager_name", "TEXT")
        _add_column_if_missing(connection, table, "fingerprint_json", "TEXT")


def _v005_add_career_date_provenance(connection: sqlite3.Connection) -> None:
    """Keep the verified source and any historical correction separate."""
    _add_column_if_missing(connection, "snapshots", "career_date_source", "TEXT")
    _add_column_if_missing(connection, "snapshots", "career_date_status", "TEXT NOT NULL DEFAULT 'UNKNOWN'")
    _add_column_if_missing(connection, "snapshots", "career_date_original", "TEXT")
    _add_column_if_missing(connection, "snapshots", "career_date_correction_reason", "TEXT")
    _add_column_if_missing(connection, "snapshots", "career_date_corrected_at", "TEXT")



# ---------------------------------------------------------------------------
# Migration registry — append only, never reorder or remove entries.
# ---------------------------------------------------------------------------

_MIGRATIONS: list[_Migration] = [
    _Migration(
        version="v001",
        description="Add careers, branches tables and career_id/branch_id columns to snapshots",
        steps=[
            # Career isolation table
            """
            CREATE TABLE IF NOT EXISTS careers (
                career_id   INTEGER PRIMARY KEY AUTOINCREMENT,
                label       TEXT    NOT NULL,
                created_at  TEXT    NOT NULL
            )
            """,
            # Branch isolation table
            """
            CREATE TABLE IF NOT EXISTS branches (
                branch_id        INTEGER PRIMARY KEY AUTOINCREMENT,
                career_id        INTEGER NOT NULL REFERENCES careers(career_id),
                label            TEXT    NOT NULL DEFAULT 'main',
                created_at       TEXT    NOT NULL,
                parent_branch_id INTEGER REFERENCES branches(branch_id)
            )
            """,
            # Index for branch lookup by career
            "CREATE INDEX IF NOT EXISTS branches_career_idx ON branches(career_id)",
            # Nullable FK columns on snapshots — idempotent via PRAGMA check
            _v001_add_career_id,
            _v001_add_branch_id,
            # Index for branch-scoped snapshot queries
            "CREATE INDEX IF NOT EXISTS snapshots_branch_idx ON snapshots(branch_id)",
        ],
    ),
    _Migration(
        version="v002",
        description="Add career and branch gender/competition scope metadata; preserve legacy rows as UNKNOWN",
        steps=[_v002_add_scope_metadata],
    ),
    _Migration(
        version="v003",
        description="Add career_club_tenures, career_roster_history, transfer_offers and transfer_events tables",
        steps=[
            """
            CREATE TABLE IF NOT EXISTS career_club_tenures (
                tenure_id          INTEGER PRIMARY KEY AUTOINCREMENT,
                career_id          INTEGER NOT NULL REFERENCES careers(career_id),
                branch_id          INTEGER REFERENCES branches(branch_id),
                club_id            INTEGER NOT NULL,
                club_name          TEXT    NOT NULL,
                start_snapshot_id  INTEGER NOT NULL REFERENCES snapshots(snapshot_id),
                start_career_date  TEXT,
                end_snapshot_id    INTEGER REFERENCES snapshots(snapshot_id),
                end_career_date    TEXT,
                is_active          INTEGER NOT NULL DEFAULT 1
            )
            """,
            "CREATE INDEX IF NOT EXISTS tenures_career_branch_idx ON career_club_tenures(career_id, branch_id)",
            """
            CREATE TABLE IF NOT EXISTS career_roster_history (
                roster_entry_id                 INTEGER PRIMARY KEY AUTOINCREMENT,
                career_id                       INTEGER NOT NULL REFERENCES careers(career_id),
                branch_id                       INTEGER REFERENCES branches(branch_id),
                tenure_id                       INTEGER REFERENCES career_club_tenures(tenure_id),
                player_id                       INTEGER NOT NULL,
                status                          TEXT NOT NULL,
                current_team_id                 INTEGER,
                current_team_name               TEXT,
                loan_destination_team_name      TEXT,
                first_seen_snapshot_id          INTEGER NOT NULL REFERENCES snapshots(snapshot_id),
                first_seen_career_date          TEXT,
                last_seen_in_club_snapshot_id   INTEGER NOT NULL REFERENCES snapshots(snapshot_id),
                last_seen_in_club_career_date   TEXT,
                departure_type                  TEXT,
                last_known_overall              INTEGER,
                last_known_potential            INTEGER,
                last_known_position             TEXT,
                last_known_jersey_number        INTEGER,
                display_name                    TEXT,
                nationality_iso                 TEXT,
                nationality_name                TEXT,
                birthdate                       TEXT,
                contract_year                   INTEGER,
                current_contract_wage           INTEGER,
                UNIQUE(career_id, branch_id, tenure_id, player_id)
            )
            """,
            "CREATE INDEX IF NOT EXISTS roster_player_idx ON career_roster_history(player_id)",
            "CREATE INDEX IF NOT EXISTS roster_tenure_idx ON career_roster_history(tenure_id)",
            """
            CREATE TABLE IF NOT EXISTS transfer_offers (
                offer_id          INTEGER PRIMARY KEY AUTOINCREMENT,
                career_id         INTEGER NOT NULL REFERENCES careers(career_id),
                branch_id         INTEGER REFERENCES branches(branch_id),
                snapshot_id       INTEGER NOT NULL REFERENCES snapshots(snapshot_id),
                player_id         INTEGER NOT NULL,
                offering_club_id  INTEGER,
                target_club_id    INTEGER,
                fee_raw           INTEGER,
                raw_gllz_json     TEXT,
                created_at        TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS offers_player_idx ON transfer_offers(player_id)",
            """
            CREATE TABLE IF NOT EXISTS transfer_events (
                event_id                INTEGER PRIMARY KEY AUTOINCREMENT,
                career_id               INTEGER NOT NULL REFERENCES careers(career_id),
                branch_id               INTEGER REFERENCES branches(branch_id),
                snapshot_id             INTEGER NOT NULL REFERENCES snapshots(snapshot_id),
                player_id               INTEGER NOT NULL,
                event_type              TEXT NOT NULL,
                source_club_id          INTEGER,
                source_club_name        TEXT,
                target_club_id          INTEGER,
                target_club_name        TEXT,
                transfer_fee            INTEGER,
                fee_provenance          TEXT NOT NULL,
                source_provenance       TEXT NOT NULL,
                current_contract_wage   INTEGER,
                career_date             TEXT,
                UNIQUE(career_id, branch_id, player_id, snapshot_id, event_type)
            )
            """,
            "CREATE INDEX IF NOT EXISTS transfer_events_player_idx ON transfer_events(player_id)",
            "CREATE INDEX IF NOT EXISTS transfer_events_career_idx ON transfer_events(career_id, branch_id)",
        ],
    ),
    _Migration(
        version="v004",
        description="Add composite manager and career fingerprint metadata columns to careers and branches",
        steps=[_v004_add_fingerprint_columns],
    ),
    _Migration(
        version="v005",
        description="Add transparent career-date source and historical-correction provenance",
        steps=[_v005_add_career_date_provenance],
    ),
    _Migration(
        version="v006",
        description="Add append-only mini roster/transfer patch tables without changing full snapshots",
        steps=[
            """
            CREATE TABLE IF NOT EXISTS mini_updates (
                mini_update_id       INTEGER PRIMARY KEY AUTOINCREMENT,
                career_id            INTEGER NOT NULL REFERENCES careers(career_id),
                branch_id            INTEGER NOT NULL REFERENCES branches(branch_id),
                source_sha256        TEXT NOT NULL,
                patch_fingerprint    TEXT NOT NULL,
                patch_date           TEXT,
                patch_date_status    TEXT NOT NULL DEFAULT 'UNKNOWN',
                previous_patch_date  TEXT,
                previous_snapshot_id INTEGER REFERENCES snapshots(snapshot_id),
                source_path          TEXT,
                status               TEXT NOT NULL DEFAULT 'CANDIDATE',
                created_at           TEXT NOT NULL,
                -- A source save is processed once per career branch.  The
                -- fingerprint describes its projection but must not permit a
                -- second row when the same immutable source is reinterpreted.
                UNIQUE(career_id, branch_id, source_sha256)
            )
            """,
            "CREATE INDEX IF NOT EXISTS mini_updates_branch_date_idx ON mini_updates(career_id, branch_id, patch_date)",
            "CREATE INDEX IF NOT EXISTS mini_updates_source_hash_idx ON mini_updates(source_sha256)",
            """
            CREATE TABLE IF NOT EXISTS mini_update_player_changes (
                change_id       INTEGER PRIMARY KEY AUTOINCREMENT,
                mini_update_id  INTEGER NOT NULL REFERENCES mini_updates(mini_update_id) ON DELETE CASCADE,
                player_id       INTEGER NOT NULL,
                presence_mask   TEXT NOT NULL,
                team_id         INTEGER,
                league_id       INTEGER,
                roster_status   TEXT,
                loan_status     TEXT,
                contract_year   INTEGER,
                contract_status TEXT,
                UNIQUE(mini_update_id, player_id)
            )
            """,
            "CREATE INDEX IF NOT EXISTS mini_update_changes_player_idx ON mini_update_player_changes(player_id)",
            "CREATE INDEX IF NOT EXISTS mini_update_changes_update_idx ON mini_update_player_changes(mini_update_id)",
        ],
    ),
]



def _ensure_migration_table(connection: sqlite3.Connection) -> None:
    """Create the bookkeeping table if it does not exist yet."""

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version     TEXT PRIMARY KEY,
            applied_at  TEXT NOT NULL,
            description TEXT NOT NULL
        )
        """
    )


def _applied_versions(connection: sqlite3.Connection) -> set[str]:
    """Return the set of migration versions already recorded."""

    rows = connection.execute("SELECT version FROM schema_migrations").fetchall()
    return {row[0] for row in rows}


def ensure_migrations(connection: sqlite3.Connection) -> list[str]:
    """Apply any pending migrations and return the list of newly applied versions.

    Each migration is executed inside a SAVEPOINT so that a failure in one
    migration does not corrupt previously applied work or the pre-existing
    data.  If a migration fails, its SAVEPOINT is rolled back and a
    ``ContainerError`` is raised with the version and the original error.
    """

    _ensure_migration_table(connection)
    applied = _applied_versions(connection)
    newly_applied: list[str] = []

    for migration in _MIGRATIONS:
        if migration.version in applied:
            continue

        savepoint = f"migration_{migration.version}"
        connection.execute(f"SAVEPOINT {savepoint}")
        try:
            for step in migration.steps:
                if callable(step):
                    step(connection)
                else:
                    connection.execute(step)
            connection.execute(
                "INSERT INTO schema_migrations(version, applied_at, description) VALUES (?, ?, ?)",
                (
                    migration.version,
                    datetime.now(timezone.utc).isoformat(),
                    migration.description,
                ),
            )
            connection.execute(f"RELEASE SAVEPOINT {savepoint}")
            newly_applied.append(migration.version)
        except sqlite3.Error as error:
            connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
            connection.execute(f"RELEASE SAVEPOINT {savepoint}")
            raise ContainerError(
                f"Schema migration {migration.version} failed: {error}"
            ) from error

    return newly_applied
