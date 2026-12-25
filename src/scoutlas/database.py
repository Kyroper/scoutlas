from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from .errors import ContainerError


def write_snapshot_database(report: dict[str, Any], destination: Path) -> Path:
    """Materialize one semantic snapshot into a queryable, local SQLite file."""

    if report.get("status") != "semantic_supported":
        raise ContainerError("Only a semantic-supported report can be stored")
    destination = destination.expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = destination.with_name(f".{destination.name}.{os.getpid()}.partial")
    try:
        with sqlite3.connect(temp) as connection:
            connection.executescript(
                """
                PRAGMA journal_mode = DELETE;
                PRAGMA foreign_keys = ON;
                CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE players (
                    row_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    player_id INTEGER NOT NULL,
                    overall_rating INTEGER,
                    potential INTEGER,
                    birthdate TEXT,
                    height_cm INTEGER,
                    weight_kg INTEGER,
                    first_name_id INTEGER,
                    last_name_id INTEGER,
                    common_name_id INTEGER,
                    first_name TEXT,
                    last_name TEXT,
                    common_name TEXT,
                    display_name TEXT,
                    search_aliases_json TEXT NOT NULL,
                    name_status TEXT NOT NULL,
                    name_resolution_kind TEXT NOT NULL,
                    name_resolution_completeness TEXT NOT NULL,
                    name_resolution_source_json TEXT,
                    field_evidence_json TEXT NOT NULL,
                    fields_json TEXT NOT NULL
                );
                CREATE TABLE player_links (
                    player_id INTEGER NOT NULL,
                    team_id INTEGER,
                    jersey_number INTEGER,
                    position_code INTEGER,
                    position TEXT,
                    team_name TEXT,
                    team_name_status TEXT,
                    PRIMARY KEY (player_id, team_id, position_code)
                );
                CREATE INDEX players_potential_idx ON players(potential DESC);
                CREATE INDEX players_rating_idx ON players(overall_rating DESC);
                CREATE INDEX players_birthdate_idx ON players(birthdate);
                CREATE INDEX player_links_team_idx ON player_links(team_id);
                """
            )
            connection.executemany(
                "INSERT INTO metadata(key, value) VALUES (?, ?)",
                [
                    ("schema_id", str(report["schema_id"])),
                    ("source_sha256", str(report["source_sha256"])),
                    ("source_path", str(report["source_path"])),
                    ("snapshot_path", str(report["snapshot_path"])),
                    ("name_resolution", str(report["name_resolution"])),
                    ("team_resolution", str(report.get("team_resolution", "unknown"))),
                    ("market_value", str(report["market_value"])),
                    ("duplicate_player_id_count", str(report.get("duplicate_player_id_count", 0))),
                ],
            )
            for player in report["players"]:
                fields = player.get("fields", {})
                connection.execute(
                    """
                    INSERT INTO players(
                        player_id, overall_rating, potential, birthdate, height_cm,
                        weight_kg, first_name_id, last_name_id, common_name_id,
                        first_name, last_name, common_name, display_name,
                        search_aliases_json, name_status, name_resolution_kind,
                        name_resolution_completeness, name_resolution_source_json,
                        field_evidence_json, fields_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        player.get("player_id"),
                        fields.get("overall_rating"),
                        fields.get("potential"),
                        fields.get("birthdate"),
                        fields.get("height_cm"),
                        fields.get("weight_kg"),
                        fields.get("first_name_id"),
                        fields.get("last_name_id"),
                        fields.get("common_name_id"),
                        player.get("first_name"),
                        player.get("last_name"),
                        player.get("common_name"),
                        player.get("display_name"),
                        json.dumps(player.get("search_aliases", []), ensure_ascii=False, separators=(",", ":")),
                        player.get("name_status", "unknown"),
                        player.get("name_resolution_kind", "UNRESOLVED"),
                        player.get("name_resolution_completeness", "NONE"),
                        json.dumps(player.get("name_resolution_source"), ensure_ascii=False, separators=(",", ":")),
                        json.dumps(player.get("field_evidence", {}), ensure_ascii=False, separators=(",", ":")),
                        json.dumps(fields, ensure_ascii=False, separators=(",", ":")),
                    ),
                )
                for link in player.get("links", []):
                    connection.execute(
                        """
                        INSERT OR IGNORE INTO player_links(
                            player_id, team_id, jersey_number, position_code, position,
                            team_name, team_name_status
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            player.get("player_id"),
                            link.get("team_id"),
                            link.get("jersey_number"),
                            link.get("position_code"),
                            link.get("position"),
                            link.get("team_name"),
                            link.get("team_name_status", "unknown"),
                        ),
                    )
            connection.commit()
        connection.close()
        time.sleep(0.2)
        temp.replace(destination)
    finally:
        try:
            temp.unlink(missing_ok=True)
        except PermissionError:
            # OneDrive can briefly retain a just-closed SQLite handle. The
            # complete temporary file is harmless and will be replaced next run.
            pass
    return destination
