#!/usr/bin/env python3
"""Count stored Whisper points for a metric prefix inside a window.

Runs inside the pinned baseline graphite-web image (which ships Whisper 1.1.10)
for Compose runs, or under any Python with the `whisper` package for native runs.
The baseline go-carbon config disables hash-filenames, so metric names map
directly to `<root>/<metric with dots as directories>.wsp`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

try:
    import whisper  # type: ignore
except ImportError as error:  # pragma: no cover - environment error path
    whisper = None  # type: ignore
    _WHISPER_IMPORT_ERROR: Exception | None = error
else:
    _WHISPER_IMPORT_ERROR = None


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--prefix", required=True)
    parser.add_argument("--start", type=int, default=None)
    parser.add_argument("--end", type=int, default=None)
    parser.add_argument(
        "--clean",
        action="store_true",
        help="delete Whisper files whose metric starts with --prefix and exit",
    )
    parser.add_argument(
        "--series-limit",
        type=int,
        default=200,
        help="cap per-series detail rows in JSON output",
    )
    args = parser.parse_args(argv)
    if not args.clean and (args.start is None or args.end is None):
        parser.error("--start and --end are required unless --clean is used")
    return args


def metric_from_path(root: Path, path: Path) -> str:
    relative = path.resolve().relative_to(root.resolve())
    text = relative.as_posix()
    if text.endswith(".wsp"):
        text = text[: -len(".wsp")]
    return text.replace("/", ".")


def count_file(path: Path, start: int, end: int) -> int:
    # Whisper.fetch treats the from boundary exclusively (Graphite (from, until]
    # semantics), so pad the fetch range and apply the exact window filter below.
    padding = 3600
    try:
        result = whisper.fetch(str(path), start - padding, end + padding)
    except Exception as error:  # noqa: BLE001 - report corrupt/unreadable files
        raise RuntimeError(f"{path}: {error}") from error
    # whisper <=1.1.x returns ((from, until, step), values); newer releases
    # return (from, until, step, values).
    if len(result) == 4:
        from_time, until_time, step, values = result
    elif len(result) == 2:
        time_info, values = result
        from_time, until_time, step = time_info
    else:
        raise RuntimeError(f"{path}: unexpected whisper.fetch result shape")
    if not step:
        return 0
    count = 0
    timestamp = from_time
    for value in values:
        if start <= timestamp < end and value is not None:
            count += 1
        timestamp += step
    return count


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    root = args.root
    if not root.is_dir():
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": f"Whisper root does not exist: {root}",
                }
            )
        )
        return 1

    # Narrow the walk to the directory implied by the metric prefix when it has
    # at least one dot; fall back to a full walk otherwise.
    prefix = args.prefix
    base_dir = root
    if "." in prefix:
        path_prefix = prefix.rstrip(".").replace(".", "/")
        candidate = root / path_prefix
        if candidate.is_dir():
            base_dir = candidate
        elif candidate.parent.is_dir():
            base_dir = candidate.parent
    paths: list[Path] = []
    for path in sorted(base_dir.rglob("*.wsp")):
        try:
            metric = metric_from_path(root, path)
        except ValueError:
            continue
        if metric.startswith(prefix):
            paths.append(path)

    if not args.clean and whisper is None:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": f"whisper package is not importable: {_WHISPER_IMPORT_ERROR}",
                }
            )
        )
        return 2

    if args.clean:
        removed: list[str] = []
        errors: list[str] = []
        for path in paths:
            try:
                metric = metric_from_path(root, path)
                path.unlink()
                removed.append(metric)
            except OSError as error:
                errors.append(f"{path}: {error}")
        print(
            json.dumps(
                {
                    "ok": not errors,
                    "clean": True,
                    "root": str(root),
                    "prefix": prefix,
                    "removed_files": len(removed),
                    "removed_series": removed[: args.series_limit],
                    "errors": errors,
                },
                sort_keys=True,
            )
        )
        return 0 if not errors else 1

    assert args.start is not None and args.end is not None
    per_series: dict[str, int] = {}
    total = 0
    errors: list[str] = []
    for path in paths:
        metric = metric_from_path(root, path)
        try:
            count = count_file(path, args.start, args.end)
        except RuntimeError as error:
            errors.append(str(error))
            continue
        per_series[metric] = count
        total += count

    limited = {
        metric: count
        for metric, count in list(sorted(per_series.items()))[: args.series_limit]
    }
    payload = {
        "ok": not errors,
        "root": str(root),
        "prefix": prefix,
        "start": args.start,
        "end": args.end,
        "files": len(paths),
        "series": len(per_series),
        "points": total,
        "per_series": limited,
        "series_truncated": max(0, len(per_series) - len(limited)),
        "errors": errors,
    }
    print(json.dumps(payload, sort_keys=True))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
