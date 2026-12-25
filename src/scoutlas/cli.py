from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from .container import analyze_snapshot, snapshot_file
from .database import write_snapshot_database
from .errors import ContainerError
from .game_data import enrich_semantic, load_game_data
from .history import prune_orphan_versions, write_history_snapshot
from .semantic import extract_semantic
from .verification import build_verification_report, write_verification_report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Validate an FC 27 career save without modifying it.")
    parser.add_argument("save", type=Path, help="Path to a copied CmMgr save (extension is not required).")
    parser.add_argument(
        "--workspace",
        type=Path,
        default=Path(".scoutlas"),
        help="Scoutlas-owned directory for snapshots and reports (default: .scoutlas).",
    )
    parser.add_argument("--report", type=Path, help="Write the JSON report to this path as well as stdout.")
    parser.add_argument(
        "--players-report",
        type=Path,
        help="Decode verified player fields and write a separate JSON report (read-only).",
    )
    parser.add_argument(
        "--include-raw",
        action="store_true",
        help="Include the original coded field values in the player report (larger output).",
    )
    parser.add_argument(
        "--database",
        type=Path,
        help="Write the semantic snapshot to a local SQLite database (read-only import).",
    )
    parser.add_argument(
        "--verification-report",
        type=Path,
        help="Write a 10–20 player confidence report as JSON and Markdown.",
    )
    parser.add_argument(
        "--career-date",
        help="Confirmed in-game career date (YYYY-MM-DD); enables computed ages in the verification report.",
    )
    parser.add_argument(
        "--game-dir",
        type=Path,
        help="FC 27 installation directory for static name/team resolution (never modified).",
    )
    parser.add_argument(
        "--game-data-report",
        type=Path,
        help="Discover and validate installed FC 27 name/team data, writing a JSON report.",
    )
    parser.add_argument(
        "--resolve-game-data",
        action="store_true",
        help="Resolve player names and team labels from the installed static FC 27 database.",
    )
    parser.add_argument(
        "--history-db",
        type=Path,
        help="Append this semantic import to an idempotent snapshot-history SQLite database.",
    )
    parser.add_argument(
        "--diff-report",
        type=Path,
        help="Write the previous-snapshot diff JSON (requires --history-db).",
    )
    parser.add_argument(
        "--prune-orphans",
        action="store_true",
        help="Run orphan version detection and pruning (dry-run by default unless --apply-prune is passed).",
    )
    parser.add_argument(
        "--apply-prune",
        action="store_true",
        help="Execute confirmed orphan pruning with backup and parity validation.",
    )
    parser.add_argument("--json", action="store_true", help="Print the complete JSON report to stdout.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        snapshot = snapshot_file(args.save, args.workspace)
        structural = analyze_snapshot(snapshot)
        report = structural.to_dict()
        need_game_data = bool(args.game_data_report or args.resolve_game_data)
        game_data = load_game_data(args.game_dir, args.workspace) if need_game_data else None
        need_semantic = bool(
            args.players_report or args.database or args.verification_report
            or args.resolve_game_data or args.history_db
        )
        semantic = extract_semantic(snapshot, structural, include_raw=args.include_raw) if need_semantic else None
        if semantic is not None and game_data is not None:
            semantic = enrich_semantic(semantic, game_data)
        career_date = date.fromisoformat(args.career_date) if args.career_date else None
        verification = (
            build_verification_report(semantic, career_date=career_date)
            if args.verification_report and semantic is not None
            else None
        )
    except (OSError, ContainerError, ValueError) as error:
        payload = {"status": "error", "error": str(error)}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 2

    serialized = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(serialized + "\n", encoding="utf-8")
    if args.json:
        print(serialized)
    else:
        snapshot = report["snapshot"]
        print(f"Status: {report['status']}")
        print(f"Compatibility: {report['compatibility']}")
        print(f"Source: {snapshot['source_path']}")
        print(f"Snapshot: {snapshot['snapshot_path']}")
        print(f"SHA-256: {snapshot['snapshot_sha256']}")
        print(f"Databases: {len(report['databases'])}")
        print(f"Tables: {sum(len(db['tables']) for db in report['databases'])}")
        print(f"Missing required tables: {', '.join(report['missing_required_tables']) or 'none'}")
        print(f"Schema fingerprint: {report['schema_fingerprint'] or 'none'}")
        if args.report:
            print(f"Report: {args.report.resolve()}")
        for warning in report["warnings"]:
            print(f"Warning: {warning}")
    if args.players_report and semantic is not None:
        args.players_report.parent.mkdir(parents=True, exist_ok=True)
        args.players_report.write_text(json.dumps(semantic, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Players report: {args.players_report.resolve()}")
        print(f"Players decoded: {semantic['player_count']}")
        print(f"Players with team links: {semantic['linked_player_count']}")
        print(f"Duplicate player IDs preserved: {semantic['duplicate_player_id_count']}")
    if args.database and semantic is not None:
        database_path = write_snapshot_database(semantic, args.database)
        print(f"SQLite database: {database_path}")
    if args.verification_report and verification is not None:
        verification_json, verification_markdown = write_verification_report(verification, args.verification_report)
        print(f"Verification JSON: {verification_json}")
        print(f"Verification Markdown: {verification_markdown}")
        print(f"Verification players: {verification['sample_size']}")
    if args.game_data_report and game_data is not None:
        args.game_data_report.parent.mkdir(parents=True, exist_ok=True)
        args.game_data_report.write_text(json.dumps(game_data.to_report(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Game-data report: {args.game_data_report.resolve()}")
        print(f"Game-data DB: {game_data.source.db_path}")
        print(f"Verified names: {len(game_data.names)}")
        print(f"Verified teams: {len(game_data.teams)}")
    if args.history_db and semantic is not None:
        history_path, diff = write_history_snapshot(
            semantic, args.history_db, career_date=args.career_date
        )
        print(f"History database: {history_path}")
        print(f"History status: {diff['status']}")
        print(f"History snapshot: {diff['snapshot_id']}")
        summary = diff["summary"]
        print(
            "Diff: "
            f"+{summary['new_players']} new, "
            f"-{summary['disappeared_players']} disappeared, "
            f"{summary['changed_players']} changed"
        )
        if args.diff_report:
            args.diff_report.parent.mkdir(parents=True, exist_ok=True)
            args.diff_report.write_text(json.dumps(diff, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"Diff report: {args.diff_report.resolve()}")
    if args.prune_orphans and args.history_db and args.history_db.is_file():
        import sqlite3
        conn = sqlite3.connect(args.history_db)
        try:
            prune_result = prune_orphan_versions(conn, dry_run=not args.apply_prune)
            print("Prune report:", json.dumps(prune_result, ensure_ascii=False, indent=2))
        finally:
            conn.close()
    return 0 if report["status"] == "structure_supported" else 3


if __name__ == "__main__":
    sys.exit(main())
