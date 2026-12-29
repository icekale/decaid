from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Sequence

from .client import DecaidClient, DecaidClientError
from .config import ConfigError, load_config
from .export import render_export
from .server import create_server
from .store import connect, init_db
from .sync import SyncFatalError, SyncInProgress, perform_sync


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m quality_lab",
        description="Decaid Quality Lab telemetry synchronization and local reviews.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    sync_parser = subparsers.add_parser(
        "sync",
        help="Read shot ids and full shots from Decaid and reconcile local SQLite.",
    )
    sync_parser.add_argument(
        "--base-url",
        dest="base_url",
        default=None,
        help="Decaid base URL; overrides DECAID_BASE_URL.",
    )

    sync_parser.add_argument(
        "--confirm-deletions", metavar="TOKEN",
        help="Confirm a held set of missing shots using the previous sync deletion_token.",
    )

    export_parser = subparsers.add_parser(
        "export",
        help="Export stored shot features and assessments as JSON or CSV.",
    )
    export_parser.add_argument("--format", choices=("json", "csv"), required=True)
    export_parser.add_argument(
        "--output",
        default=None,
        help="Write export to this file instead of stdout.",
    )
    export_parser.add_argument(
        "--include-deleted",
        action="store_true",
        help="Include soft-deleted source shots.",
    )

    subparsers.add_parser("serve", help="Run the Quality Lab HTTP API server.")
    return parser


def _print_error(message: str) -> None:
    print(f"quality_lab: {message}", file=sys.stderr)


def _cmd_sync(args: argparse.Namespace) -> int:
    try:
        config = load_config(base_url=args.base_url)
    except ConfigError as exc:
        _print_error(str(exc))
        return 2
    if not config.base_url:
        _print_error(
            "Decaid base URL is required; pass --base-url or set DECAID_BASE_URL"
        )
        return 2
    try:
        client = DecaidClient(config.base_url, config.api_token)
    except DecaidClientError as exc:
        _print_error(str(exc))
        return 2
    connection = connect(config.db_path, config.timezone)
    try:
        init_db(connection)
        summary = perform_sync(connection, client, config.source_id, confirm_deletions=args.confirm_deletions,
                               destinations=config.notify_destinations)
    except (SyncInProgress, sqlite3.Error, OSError) as exc:
        _print_error(str(exc))
        return 1
    except SyncFatalError as exc:
        payload = exc.summary or {"status": "failed", "error": str(exc)}
        print(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
            file=sys.stderr,
        )
        return 1
    finally:
        connection.close()
    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _cmd_export(args: argparse.Namespace) -> int:
    try:
        config = load_config()
    except ConfigError as exc:
        _print_error(str(exc))
        return 2
    output_path = Path(args.output).expanduser() if args.output else None
    if output_path is not None:
        database = config.db_path.resolve()
        protected = {database, Path(f"{database}-wal"), Path(f"{database}-shm"),
                     Path(f"{database}.sync-lock.sqlite3")}
        if output_path.resolve() in protected or (
            output_path.exists() and database.exists() and output_path.samefile(database)
        ):
            _print_error("export path conflicts with the Quality Lab database")
            return 2
    connection = connect(config.db_path, config.timezone)
    try:
        init_db(connection)
        content, _ = render_export(
            connection,
            config.source_id,
            args.format,
            include_deleted=args.include_deleted,
        )
    finally:
        connection.close()
    if output_path is not None:
        try:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            temp = NamedTemporaryFile(dir=output_path.parent, mode="w", encoding="utf-8", newline="", delete=False)
            try:
                with temp:
                    temp.write(content)
                os.replace(temp.name, output_path)
            finally:
                Path(temp.name).unlink(missing_ok=True)
        except OSError as exc:
            _print_error(str(exc))
            return 1
    else:
        sys.stdout.write(content)
        sys.stdout.flush()
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    try:
        config = load_config()
    except ConfigError as exc:
        _print_error(str(exc))
        return 2
    connection = connect(config.db_path, config.timezone)
    try:
        init_db(connection)
    finally:
        connection.close()
    server = create_server(config)
    print(
        f"quality_lab listening on http://{config.host}:{config.port} "
        f"source={config.source_id}",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "sync":
        return _cmd_sync(args)
    if args.command == "export":
        return _cmd_export(args)
    if args.command == "serve":
        return _cmd_serve(args)
    parser.error(f"unknown command: {args.command}")
    return 2
