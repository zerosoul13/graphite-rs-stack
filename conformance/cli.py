"""Command-line interface for the golden-signal conformance suite."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from . import __version__
from .errors import GoldenError
from .runner import describe_selection, run_suite


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m conformance",
        description="Run Brownfield's golden-signal conformance suite against a target stack.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser("run", help="run selected signals and write a JSON report")
    _add_selection_arguments(run_parser)
    run_parser.add_argument(
        "--report",
        type=Path,
        default=Path("reports/report.json"),
        help="path for the machine-readable JSON report (default: reports/report.json)",
    )
    run_parser.add_argument(
        "--no-lifecycle",
        action="store_true",
        help="do not start/stop the target's managed Compose stack",
    )
    run_parser.add_argument(
        "--quiet",
        action="store_true",
        help="suppress per-signal output and print only the summary",
    )
    run_parser.add_argument(
        "--json",
        action="store_true",
        help="print the report JSON to stdout after writing it",
    )

    list_parser = subparsers.add_parser(
        "list", help="show which signals apply to a target before running"
    )
    _add_selection_arguments(list_parser)
    list_parser.add_argument("--json", action="store_true", help="emit JSON instead of text")
    return parser


def _add_selection_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--target", type=Path, required=True, help="target configuration JSON")
    parser.add_argument(
        "--signals",
        type=Path,
        default=Path("signals"),
        help="directory containing signal fixture directories (default: signals)",
    )
    parser.add_argument(
        "--only",
        action="append",
        metavar="ID[,ID...]",
        help="run only the named signal(s); may be repeated",
    )
    parser.add_argument(
        "--tag",
        action="append",
        metavar="TAG",
        help="run signals carrying this tag; may be repeated (matches any tag)",
    )


def _print_selection(items: List[dict]) -> None:
    for item in items:
        status = item["status"].upper()
        detail = f" — {item['reason']}" if item.get("reason") else ""
        print(f"{status:10} {item['id']}: {item['title']}{detail}")


def _print_run_results(report: dict, report_path: Path) -> None:
    for signal in report["signals"]:
        status = signal["status"].upper()
        if signal["status"] == "passed":
            print(f"PASS  {signal['id']} ({signal['duration_ms']} ms)")
        elif signal["status"] == "skipped":
            print(f"SKIP  {signal['id']}: {signal.get('reason', 'not applicable')}")
        elif signal["status"] == "failed":
            print(f"FAIL  {signal['id']} ({signal['duration_ms']} ms)")
            for observation in signal.get("observations", []):
                if observation["status"] == "failed":
                    print(
                        f"      {observation['id']}: "
                        f"{len(observation.get('diffs', []))} diff(s)"
                    )
        else:
            detail = signal.get("error") or "observation error"
            print(f"ERROR {signal['id']}: {detail}")
    summary = report["summary"]
    print(
        "Summary: {passed} passed, {failed} failed, {errored} errored, "
        "{skipped} skipped ({total} total)".format(**summary)
    )
    print(f"Report: {report_path}")


def _run_command(args: argparse.Namespace) -> int:
    report_path: Path = args.report
    report, exit_code = run_suite(
        target_path=args.target.resolve(),
        signals_dir=args.signals,
        report_path=report_path,
        only=args.only,
        tags=args.tag,
        no_lifecycle=args.no_lifecycle,
    )
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    elif not args.quiet:
        _print_run_results(report, report_path)
    else:
        print(json.dumps(report["summary"], sort_keys=True))
    return exit_code


def _list_command(args: argparse.Namespace) -> int:
    items = describe_selection(
        target_path=args.target.resolve(),
        signals_dir=args.signals,
        only=args.only,
        tags=args.tag,
    )
    if args.json:
        print(json.dumps(items, indent=2, ensure_ascii=False))
    else:
        _print_selection(items)
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            return _run_command(args)
        if args.command == "list":
            return _list_command(args)
        parser.error(f"unknown command: {args.command}")
    except GoldenError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
