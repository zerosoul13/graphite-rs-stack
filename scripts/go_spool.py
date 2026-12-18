#!/usr/bin/env python3
"""Inspect and replay carbon-relay-ng (Go) nsqd diskqueue spool files.

carbon-relay-rs uses its own spool format and refuses to start when a Go spool
still holds points (ADR 0002). This tool reads the Go format:

  <spool_dir>/spool_<route>_<addr>.diskqueue.meta.dat
      <depth>\\n<readFile>,<readPos>\\n<writeFile>,<writePos>\\n
  <spool_dir>/spool_<route>_<addr>.diskqueue.<file:06d>.dat
      repeated: 4-byte big-endian length + that many bytes (the normalized
      Carbon line, without a trailing newline)

Commands:
  inspect DIR [--json] [--strict]
  replay DIR --host HOST --port PORT [--dry-run] [--include-tail]
         [--archive DIR] [--queue NAME] [--batch-lines N] [--delay-ms MS]
         [--json]

Replay is at-least-once: records are re-sent as plaintext Carbon lines with a
trailing newline. The Go spool is left untouched unless --archive is given, and
--archive only runs after every selected queue has been written to the socket.
"""

from __future__ import annotations

import argparse
import json
import re
import socket
import struct
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

SCHEMA = 1
META_SUFFIX = ".diskqueue.meta.dat"
DATA_RE = re.compile(r"^(?P<name>.+)\.diskqueue\.(?P<num>\d{6})\.dat$")
META_RE = re.compile(r"^(?P<name>.+)\.diskqueue\.meta\.dat$")
MAX_RECORD = 64 * 1024 * 1024  # defensive bound; plaintext lines are <= 64 KiB


class SpoolError(Exception):
    pass


class QueueMeta:
    def __init__(self, depth: int, read_file: int, read_pos: int, write_file: int, write_pos: int) -> None:
        self.depth = depth
        self.read_file = read_file
        self.read_pos = read_pos
        self.write_file = write_file
        self.write_pos = write_pos

    def to_dict(self) -> Dict[str, Any]:
        return {
            "depth": self.depth,
            "read_file": self.read_file,
            "read_pos": self.read_pos,
            "write_file": self.write_file,
            "write_pos": self.write_pos,
        }


def safe_queue_name(name: str) -> str:
    if not name or name in (".", "..") or "/" in name or "\\" in name or "\x00" in name:
        raise SpoolError("unsafe queue name {!r}".format(name))
    return name


def parse_meta(text: str, name: str) -> QueueMeta:
    lines = [line.strip() for line in text.splitlines() if line.strip() != ""]
    if len(lines) < 3:
        raise SpoolError("{}: metadata has {} line(s), expected 3".format(name, len(lines)))
    try:
        depth = int(lines[0])
        read_part = lines[1].split(",")
        write_part = lines[2].split(",")
        if len(read_part) != 2 or len(write_part) != 2:
            raise ValueError("expected comma-separated positions")
        return QueueMeta(
            depth,
            int(read_part[0]),
            int(read_part[1]),
            int(write_part[0]),
            int(write_part[1]),
        )
    except ValueError as error:
        raise SpoolError("{}: invalid metadata ({})".format(name, error))


def meta_path(directory: Path, name: str) -> Path:
    return directory / (safe_queue_name(name) + META_SUFFIX)


def data_path(directory: Path, name: str, number: int) -> Path:
    return directory / "{}.diskqueue.{:06d}.dat".format(safe_queue_name(name), number)


def load_meta(directory: Path, name: str) -> QueueMeta:
    path = meta_path(directory, name)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise SpoolError("cannot read {}: {}".format(path, error))
    return parse_meta(text, name)


def discover_queues(directory: Path) -> List[str]:
    if not directory.is_dir():
        raise SpoolError("{} is not a directory".format(directory))
    names: List[str] = []
    for entry in sorted(directory.iterdir()):
        match = META_RE.match(entry.name)
        if match:
            names.append(match.group("name"))
    return names


def queue_data_files(directory: Path, name: str) -> List[Path]:
    prefix = safe_queue_name(name) + ".diskqueue."
    found: List[Tuple[int, Path]] = []
    for entry in sorted(directory.iterdir()):
        if not entry.name.startswith(prefix):
            continue
        suffix = entry.name[len(prefix) :]
        if suffix == "meta.dat" or suffix.endswith(".meta.dat"):
            continue
        if suffix.endswith(".dat"):
            stem = suffix[: -len(".dat")]
            if stem.isdigit():
                found.append((int(stem), entry))
                continue
        # Preserve .bad files or other artifacts for archive, but not as live data.
        found.append((-1, entry))
    return [path for _, path in sorted(found, key=lambda item: (item[0] < 0, item[0], item[1].name))]


def decode_records(
    data: bytes, file_path: Path, start: int, end: int, queue: str
) -> Iterable[Tuple[int, int, bytes]]:
    pos = start
    while pos < end:
        if end - pos < 4:
            raise SpoolError(
                "{}: truncated record length prefix at byte {} ({} byte(s) left)".format(
                    file_path, pos, end - pos
                )
            )
        (length,) = struct.unpack(">i", data[pos : pos + 4])
        if length < 0 or length > MAX_RECORD:
            raise SpoolError(
                "{}: invalid record length {} at byte {}".format(file_path, length, pos)
            )
        record_end = pos + 4 + length
        if record_end > end:
            raise SpoolError(
                "{}: truncated record at byte {}: declares {} byte(s), {} available".format(
                    file_path, pos, length, max(0, end - pos - 4)
                )
            )
        yield pos, record_end, data[pos + 4 : record_end]
        pos = record_end


def iter_queue_records(
    directory: Path,
    name: str,
    meta: QueueMeta,
    include_tail: bool = False,
) -> Iterable[Tuple[int, int, bytes]]:
    if meta.depth < 0:
        raise SpoolError("{}: negative metadata depth {}".format(name, meta.depth))
    if meta.read_file > meta.write_file or (
        meta.read_file == meta.write_file and meta.read_pos > meta.write_pos
    ):
        raise SpoolError(
            "{}: metadata read position is past write position ({},{} -> {},{})".format(
                name, meta.read_file, meta.read_pos, meta.write_file, meta.write_pos
            )
        )
    for number in range(meta.read_file, meta.write_file + 1):
        path = data_path(directory, name, number)
        if not path.exists():
            if number == meta.write_file and meta.write_pos == 0:
                break
            raise SpoolError("{}: missing data file {}".format(name, path))
        data = path.read_bytes()
        start = meta.read_pos if number == meta.read_file else 0
        if number == meta.write_file:
            end = meta.write_pos
            if end > len(data):
                raise SpoolError(
                    "{}: metadata write position {} is past end of {} ({} byte(s))".format(
                        name, end, path, len(data)
                    )
                )
        else:
            end = len(data)
        if start > len(data):
            raise SpoolError(
                "{}: metadata read position {} is past end of {} ({} byte(s))".format(
                    name, start, path, len(data)
                )
            )
        if start > end:
            raise SpoolError(
                "{}: metadata read position {} is past write position {} in {}".format(
                    name, start, end, path
                )
            )
        for _pos, _end, record in decode_records(data, path, start, end, name):
            yield number, _pos, record
    if include_tail:
        path = data_path(directory, name, meta.write_file)
        if path.exists():
            data = path.read_bytes()
            pos = meta.write_pos
            while pos < len(data):
                if len(data) - pos < 4:
                    break
                (length,) = struct.unpack(">i", data[pos : pos + 4])
                if length < 0 or length > MAX_RECORD or pos + 4 + length > len(data):
                    break
                yield meta.write_file, pos, data[pos + 4 : pos + 4 + length]
                pos += 4 + length


def tail_info(directory: Path, name: str, meta: QueueMeta) -> Dict[str, Any]:
    path = data_path(directory, name, meta.write_file)
    result = {
        "path": str(path),
        "complete_records": 0,
        "complete_bytes": 0,
        "trailing_bytes": 0,
        "error": None,
    }
    if not path.exists():
        return result
    data = path.read_bytes()
    start = meta.write_pos
    if start > len(data):
        result["error"] = "metadata write position {} is past end of file ({} bytes)".format(
            start, len(data)
        )
        result["trailing_bytes"] = 0
        return result
    result["trailing_bytes"] = len(data) - start
    pos = start
    while pos < len(data):
        if len(data) - pos < 4:
            break
        (length,) = struct.unpack(">i", data[pos : pos + 4])
        if length < 0 or length > MAX_RECORD or pos + 4 + length > len(data):
            break
        result["complete_records"] += 1
        result["complete_bytes"] += 4 + length
        pos += 4 + length
    return result


def inspect_queue(directory: Path, name: str) -> Dict[str, Any]:
    meta = load_meta(directory, name)
    records = 0
    record_bytes = 0
    for _file, _pos, record in iter_queue_records(directory, name, meta, include_tail=False):
        records += 1
        record_bytes += len(record)
    tail = tail_info(directory, name, meta)
    warnings: List[str] = []
    if records != meta.depth:
        warnings.append(
            "metadata depth is {} but {} complete record(s) lie between read and write positions".format(
                meta.depth, records
            )
        )
    if tail["error"]:
        warnings.append(tail["error"])
    if tail["complete_records"]:
        warnings.append(
            "{} complete unindexed record(s) after writePos ({} bytes); use replay --include-tail to recover".format(
                tail["complete_records"], tail["complete_bytes"]
            )
        )
    if tail["trailing_bytes"] > tail["complete_bytes"]:
        warnings.append(
            "{} trailing byte(s) after writePos are not a complete record".format(
                tail["trailing_bytes"] - tail["complete_bytes"]
            )
        )
    return {
        "name": name,
        "files": [str(path) for path in queue_data_files(directory, name)],
        "meta": meta.to_dict(),
        "readable_records": records,
        "record_bytes": record_bytes,
        "metadata_matches_records": records == meta.depth,
        "tail": tail,
        "warnings": warnings,
        "consistent": records == meta.depth and tail["error"] is None and tail["complete_records"] == 0,
        "rust_refuses_start": meta.depth != 0,
    }


def inspect_directory(directory: Path) -> Dict[str, Any]:
    queues = [inspect_queue(directory, name) for name in discover_queues(directory)]
    warnings: List[str] = []
    known = set()
    for queue in queues:
        known.add(queue["name"])
    for entry in sorted(directory.iterdir()):
        if entry.name.endswith(".diskqueue.meta.dat"):
            continue
        if DATA_RE.match(entry.name):
            match = DATA_RE.match(entry.name)
            assert match is not None
            if match.group("name") not in known:
                warnings.append(
                    "orphan data file {} has no matching metadata file".format(entry.name)
                )
        elif entry.name.endswith(".bad"):
            warnings.append("Go relay marked {} as bad; inspect before archiving".format(entry.name))
    return {
        "schema": SCHEMA,
        "directory": str(directory),
        "queues": queues,
        "orphan_warnings": warnings,
        "any_rust_refuses_start": any(queue["rust_refuses_start"] for queue in queues),
        "all_consistent": all(queue["consistent"] for queue in queues),
    }


def render_inspect(result: Dict[str, Any]) -> str:
    lines: List[str] = []
    lines.append("Go spool directory: {}".format(result["directory"]))
    if not result["queues"]:
        lines.append("  no Go spool queues found")
    for queue in result["queues"]:
        meta = queue["meta"]
        lines.append(
            "  {}: depth={} readable={} bytes={} read={},{} write={},{}".format(
                queue["name"],
                meta["depth"],
                queue["readable_records"],
                queue["record_bytes"],
                meta["read_file"],
                meta["read_pos"],
                meta["write_file"],
                meta["write_pos"],
            )
        )
        lines.append(
            "    rust refuses start: {}; metadata matches records: {}".format(
                "yes" if queue["rust_refuses_start"] else "no",
                "yes" if queue["metadata_matches_records"] else "no",
            )
        )
        for warning in queue["warnings"]:
            lines.append("    warning: {}".format(warning))
    for warning in result["orphan_warnings"]:
        lines.append("  warning: {}".format(warning))
    return "\n".join(lines)


def rewrite_record(record: bytes) -> bytes:
    return record if record.endswith(b"\n") else record + b"\n"


def replay_queue(
    directory: Path,
    name: str,
    host: str,
    port: int,
    batch_lines: int,
    delay_ms: float,
    include_tail: bool,
    dry_run: bool,
) -> Dict[str, Any]:
    meta = load_meta(directory, name)
    indexed: List[Tuple[int, int, bytes]] = []
    for file_num, pos, record in iter_queue_records(directory, name, meta, include_tail=False):
        indexed.append((file_num, pos, record))
    if len(indexed) != meta.depth:
        raise SpoolError(
            "{}: metadata depth is {} but {} complete record(s) were read; run inspect first".format(
                name, meta.depth, len(indexed)
            )
        )
    tail = tail_info(directory, name, meta)
    if tail["error"]:
        raise SpoolError("{}: {}".format(name, tail["error"]))
    if tail["complete_records"] and not include_tail:
        raise SpoolError(
            "{}: {} complete unindexed record(s) follow writePos; use --include-tail to replay them or inspect first".format(
                name, tail["complete_records"]
            )
        )
    records: List[bytes] = [record for _file, _pos, record in indexed]
    if include_tail:
        path = data_path(directory, name, meta.write_file)
        if path.exists():
            data = path.read_bytes()
            tail_end = meta.write_pos + tail["complete_bytes"]
            for _pos, _end, record in decode_records(
                data, path, meta.write_pos, tail_end, name
            ):
                records.append(record)

    bytes_to_send = sum(len(rewrite_record(record)) for record in records)
    if dry_run:
        return {
            "name": name,
            "records": len(records),
            "lines": len(records),
            "bytes": bytes_to_send,
            "sent": False,
            "dry_run": True,
        }
    if not records:
        return {
            "name": name,
            "records": 0,
            "lines": 0,
            "bytes": 0,
            "sent": True,
            "dry_run": False,
        }
    try:
        with socket.create_connection((host, port), timeout=30.0) as connection:
            batch: List[bytes] = []
            sent_lines = 0
            for record in records:
                batch.append(rewrite_record(record))
                if len(batch) >= batch_lines:
                    connection.sendall(b"".join(batch))
                    sent_lines += len(batch)
                    batch = []
                    if delay_ms > 0:
                        time.sleep(delay_ms / 1000.0)
            if batch:
                connection.sendall(b"".join(batch))
                sent_lines += len(batch)
            try:
                connection.shutdown(socket.SHUT_WR)
            except OSError:
                pass
    except OSError as error:
        raise SpoolError("{}: replay to {}:{} failed: {}".format(name, host, port, error))
    return {
        "name": name,
        "records": len(records),
        "lines": sent_lines,
        "bytes": bytes_to_send,
        "sent": True,
        "dry_run": False,
    }


def archive_queues(directory: Path, archive_dir: Path, names: List[str], host: str, port: int, counts: Dict[str, int]) -> List[str]:
    archive_dir.mkdir(parents=True, exist_ok=True)
    moved: List[str] = []
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    manifest_path = archive_dir / "archive-manifest-{}.json".format(stamp)
    suffix = 1
    while manifest_path.exists():
        suffix += 1
        manifest_path = archive_dir / "archive-manifest-{}-{}.json".format(stamp, suffix)
    manifest: Dict[str, Any] = {
        "schema": SCHEMA,
        "archived_at": stamp,
        "source_directory": str(directory),
        "replay_target": "{}:{}".format(host, port) if host else None,
        "queues": [],
    }
    for name in names:
        paths = [meta_path(directory, name)] + queue_data_files(directory, name)
        queue_entry: Dict[str, Any] = {
            "name": name,
            "records_replayed": counts.get(name, 0),
            "files": [],
        }
        for source in paths:
            if not source.exists():
                continue
            target = archive_dir / source.name
            counter = 1
            while target.exists():
                target = archive_dir / (source.name + ".{}".format(counter))
                counter += 1
            source.rename(target)
            moved.append(target.name)
            queue_entry["files"].append(target.name)
        manifest["queues"].append(queue_entry)
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return moved


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect and replay Go carbon-relay-ng spool queues.")
    subparsers = parser.add_subparsers(dest="command", required=True)
    inspect_parser = subparsers.add_parser("inspect", help="inspect queue metadata and record counts")
    inspect_parser.add_argument("directory")
    inspect_parser.add_argument("--json", action="store_true")
    inspect_parser.add_argument("--strict", action="store_true", help="exit 1 on warnings or mismatches")
    replay_parser = subparsers.add_parser("replay", help="replay queued lines to a Carbon plaintext endpoint")
    replay_parser.add_argument("directory")
    replay_parser.add_argument("--host", default="")
    replay_parser.add_argument("--port", type=int, default=0)
    replay_parser.add_argument("--queue", action="append", default=[], help="queue name to replay (repeatable)")
    replay_parser.add_argument("--include-tail", action="store_true", help="also replay complete records after writePos")
    replay_parser.add_argument("--archive", help="move replayed Go spool files to this directory after success")
    replay_parser.add_argument("--batch-lines", type=int, default=500)
    replay_parser.add_argument("--delay-ms", type=float, default=0.0)
    replay_parser.add_argument("--dry-run", action="store_true")
    replay_parser.add_argument("--json", action="store_true")
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        directory = Path(args.directory)
        if args.command == "inspect":
            result = inspect_directory(directory)
            if args.json:
                print(json.dumps(result, indent=2, sort_keys=True))
            else:
                print(render_inspect(result))
            if args.strict and (not result["all_consistent"] or result["orphan_warnings"]):
                return 1
            return 0
        if not args.dry_run and (not args.host or args.port <= 0):
            parser.error("replay requires --host and --port unless --dry-run is set")
        if args.batch_lines < 1:
            parser.error("--batch-lines must be at least 1")
        names = discover_queues(directory)
        if args.queue:
            unknown = [name for name in args.queue if name not in names]
            if unknown:
                raise SpoolError("unknown queue(s): {}".format(", ".join(unknown)))
            names = [name for name in names if name in args.queue]
        results: List[Dict[str, Any]] = []
        # Validate and count every selected queue before sending so corrupt input
        # cannot leave a partially-replayed, partially-archived directory.
        for name in names:
            results.append(
                replay_queue(
                    directory,
                    name,
                    args.host,
                    args.port,
                    args.batch_lines,
                    args.delay_ms,
                    args.include_tail,
                    dry_run=True,
                )
            )
        if not args.dry_run:
            results = []
            for name in names:
                results.append(
                    replay_queue(
                        directory,
                        name,
                        args.host,
                        args.port,
                        args.batch_lines,
                        args.delay_ms,
                        args.include_tail,
                        dry_run=False,
                    )
                )
            archived: List[str] = []
            if args.archive:
                counts = {item["name"]: item["records"] for item in results}
                archived = archive_queues(
                    directory, Path(args.archive), names, args.host, args.port, counts
                )
        else:
            archived = []
        payload = {
            "schema": SCHEMA,
            "directory": str(directory),
            "target": "{}:{}".format(args.host, args.port) if args.host else None,
            "dry_run": args.dry_run,
            "queues": results,
            "records": sum(item["records"] for item in results),
            "lines": sum(item["lines"] for item in results),
            "bytes": sum(item["bytes"] for item in results),
            "archived_files": archived,
        }
        if args.json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            action = "would replay" if args.dry_run else "replayed"
            print(
                "{} {} record(s) ({} bytes) from {} queue(s) to {}".format(
                    action,
                    payload["records"],
                    payload["bytes"],
                    len(results),
                    payload["target"] or "(dry run)",
                )
            )
            for item in results:
                print("  {}: {} record(s)".format(item["name"], item["records"]))
            if archived:
                print("archived {} file(s) to {}".format(len(archived), args.archive))
        return 0
    except SpoolError as error:
        print("go_spool: {}".format(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
