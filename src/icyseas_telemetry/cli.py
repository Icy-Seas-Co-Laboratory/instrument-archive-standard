"""The small local command-line interface; queries share the Python service."""
from __future__ import annotations

import argparse
import base64
import json
from pathlib import Path
import sqlite3
import sys
from typing import Any

from .archive import Archive
from . import defaults


def _json(value: Any) -> str:
    def default(item: Any):
        if isinstance(item, bytes):
            return {"encoding": "base64", "data": base64.b64encode(item).decode("ascii")}
        raise TypeError(f"Cannot serialize {type(item).__name__}")
    return json.dumps(value, default=default, indent=2, allow_nan=False)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(prog="tas", description="Portable Icy Seas scientific telemetry archives")
    result.add_argument("--version", action="version", version="TAS 0.2.0")
    commands = result.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="Create archive from a validated TOML configuration")
    init.add_argument("archive", type=Path)
    init.add_argument("--config", required=True, type=Path)
    init.add_argument('--storage-layout', choices=['compact', 'legacy'], help='Defaults to the TOML archive version: 0.2 compact, 0.1 legacy')
    compact = commands.add_parser('compact', help='Create a verified archival snapshot; preserve input archive')
    compact.add_argument('archive', type=Path)
    compact.add_argument('--output', required=True, type=Path)
    compact.add_argument('--format', dest='segment_format', choices=['sqlite', 'parquet'], default='parquet')
    compact.add_argument('--retention', choices=['source-reference', 'inline'], default='source-reference')
    compact.add_argument('--source-root', type=Path, help='Copy and hash all original files, including non-observation metadata')
    compact.add_argument('--physical-line-ordinals', action='store_true', help='Source provenance ordinals are physical start lines (verified DPI CSV mapping)')
    groups = compact.add_mutually_exclusive_group()
    groups.add_argument('--row-group-seconds', type=float, help='Event-time row-group interval in seconds (default: 300)')
    groups.add_argument('--row-group-size', type=int, help='Use a fixed row count instead of a time interval')
    compact.add_argument('--compression-level', type=int, default=defaults.COMPRESSION_LEVEL,
                         help='Zstandard compression level (default: 3)')
    ingest = commands.add_parser("ingest", help="Import a source file using the configured stream parser")
    ingest.add_argument("archive", type=Path)
    ingest.add_argument("source", type=Path)
    ingest.add_argument("--stream", required=True)
    ingest.add_argument("--retain-original", action="store_true")
    ingest.add_argument("--sidecar", type=Path, help="CSV columns ordinal,event_time; ordinals are 1-based")
    append = commands.add_parser("append", help="Append JSONL record envelopes from stdin or a file")
    append.add_argument("archive", type=Path)
    append.add_argument("--input", type=Path)
    for name, description in (("seal", "Finalize all active segments"), ("inspect", "Summarize instruments and coverage"),
                              ("channels", "List channel metadata and policies"), ("validate", "Check structure, revisions, provenance and checksums"),
                              ("rebuild-index", "Rebuild the disposable SQLite catalog")):
        commands.add_parser(name, help=description).add_argument("archive", type=Path)
    query = commands.add_parser("query", help="Query observations, raw records, synchronized values or a uniform series")
    query.add_argument("archive", type=Path)
    query.add_argument("--channel", action="append", dest="channels")
    query.add_argument("--stream")
    query.add_argument("--start")
    query.add_argument("--end")
    query.add_argument("--at", dest="timestamp")
    query.add_argument("--latest", action="store_true")
    query.add_argument("--as-of")
    query.add_argument("--step-seconds", type=float)
    query.add_argument("--time-basis", choices=["event", "receive"], default="event")
    query.add_argument("--limit", type=int, default=1000)
    query.add_argument("--offset", type=int, default=0)
    serve = commands.add_parser("serve", help="Serve a read-only FastAPI interface")
    serve.add_argument("archive", type=Path)
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8008)
    explorer = commands.add_parser("explorer", help="Serve the local TAS Explorer management and scientific API")
    explorer.add_argument("--archive-root", type=Path, required=True)
    explorer.add_argument("--import-root", type=Path, required=True)
    explorer.add_argument("--state-root", type=Path, required=True)
    explorer.add_argument("--host", default="127.0.0.1")
    explorer.add_argument("--port", type=int, default=8008)
    demo = commands.add_parser("demo", help="Create and seal deterministic synthetic ISIIS-DPI data")
    demo.add_argument("--output", required=True, type=Path)
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "explorer":
            import uvicorn
            from .explorer_management import create_explorer_app
            uvicorn.run(create_explorer_app(args.archive_root, args.import_root, args.state_root),
                        host=args.host, port=args.port)
            return 0
        if args.command == "demo":
            from .demo import create_demo
            archive = create_demo(args.output)
            print(_json({"archive": str(archive.root), "validation": archive.validate()}))
            return 0
        if args.command == "init":
            archive = Archive.create(args.archive, args.config, storage_layout=args.storage_layout)
            print(_json({"archive": str(archive.root)}))
            return 0
        archive = Archive.open(args.archive)
        if args.command == 'compact':
            value = archive.compact(args.output, segment_format=args.segment_format, retention=args.retention,
                source_root=args.source_root, physical_line_ordinals=args.physical_line_ordinals,
                row_group_size=args.row_group_size, row_group_seconds=args.row_group_seconds,
                compression_level=args.compression_level)
        elif args.command == "ingest":
            with archive.writer() as writer:
                value = writer.ingest(args.stream, args.source, retain_original=args.retain_original, sidecar=args.sidecar)
        elif args.command == "append":
            file = args.input.open() if args.input else sys.stdin
            count = 0
            try:
                with archive.writer() as writer:
                    for number, line in enumerate(file, 1):
                        if line.strip():
                            try:
                                writer.append_envelope(json.loads(line))
                            except (ValueError, KeyError, TypeError) as exc:
                                raise ValueError(f"Envelope line {number}: {exc}") from exc
                            count += 1
            finally:
                if args.input:
                    file.close()
            value = {"appended": count}
        elif args.command == "seal":
            archive.seal()
            value = {"sealed": True}
        elif args.command == "inspect":
            from .storage import segment_info, segment_paths
            segments = [segment_info(archive.root, path) for path in segment_paths(archive.root)]
            value = {**archive.archive_info(), "segments": segments, "record_count": sum(s["record_count"] for s in segments),
                     "sample_count": sum(s["sample_count"] for s in segments)}
        elif args.command == "channels":
            value = archive.channels()
        elif args.command == "validate":
            value = archive.validate()
            print(_json(value))
            return 0 if value["valid"] else 1
        elif args.command == "rebuild-index":
            value = {"segments_indexed": archive.rebuild_index()}
        elif args.command == "serve":
            import uvicorn
            from .api import create_app
            uvicorn.run(create_app(archive.root), host=args.host, port=args.port)
            return 0
        else:
            if args.step_seconds is not None:
                if args.start is None or args.end is None:
                    raise ValueError("Series requires --start and --end")
                value = archive.series(args.start, args.end, args.step_seconds, args.channels)
            elif args.timestamp:
                value = archive.at(args.timestamp, args.channels)
            elif args.latest:
                if not args.channels or len(args.channels) != 1:
                    raise ValueError("--latest requires one --channel")
                value = archive.latest(args.channels[0], args.as_of)
            elif args.channels:
                if len(args.channels) != 1:
                    raise ValueError("Observation queries require one channel; use --at or --step-seconds for synchronization")
                value = archive.observations(args.channels[0], args.start, args.end, args.time_basis, args.limit, args.offset)
            else:
                value = archive.records(args.stream, args.start, args.end, args.time_basis, args.limit, args.offset)
        print(_json(value))
        return 0
    except (ValueError, KeyError, TypeError, OSError, sqlite3.DatabaseError) as exc:
        print(f"tas: {exc}", file=sys.stderr)
        return 1
