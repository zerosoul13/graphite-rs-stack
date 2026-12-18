from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import socket
import struct
import tempfile
import unittest
from pathlib import Path

from tests.helpers import TcpSink

ROOT = Path(__file__).resolve().parents[1]


def _load_spool_module():
    path = ROOT / "scripts" / "go_spool.py"
    spec = importlib.util.spec_from_file_location("go_spool", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SPOOL = _load_spool_module()
QUEUE = "spool_storage_sink_2003"


def encode(record: bytes) -> bytes:
    return struct.pack(">i", len(record)) + record


def write_meta(directory: Path, name: str, depth: int, read_file: int, read_pos: int, write_file: int, write_pos: int) -> None:
    (directory / (name + ".diskqueue.meta.dat")).write_text(
        "{}\n{},{}\n{},{}\n".format(depth, read_file, read_pos, write_file, write_pos),
        encoding="utf-8",
    )


def write_queue(
    directory: Path,
    name: str,
    records,
    read_file: int = 0,
    read_pos: int = 0,
    write_file: int = 0,
    write_pos=None,
    depth=None,
) -> None:
    payload = b"".join(encode(record) for record in records)
    if write_pos is None:
        write_pos = len(payload)
    if depth is None:
        depth = len(records)
    (directory / "{}.diskqueue.{:06d}.dat".format(name, write_file)).write_bytes(payload)
    write_meta(directory, name, depth, read_file, read_pos, write_file, write_pos)


class GoSpoolInspectTests(unittest.TestCase):
    def test_inspect_reports_depth_records_and_rust_refusal(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            records = [b"a.b 1 1700000000", b"a.c 2 1700000060"]
            write_queue(path, QUEUE, records)
            result = SPOOL.inspect_directory(path)
        self.assertEqual(len(result["queues"]), 1)
        queue = result["queues"][0]
        self.assertEqual(queue["meta"]["depth"], 2)
        self.assertEqual(queue["readable_records"], 2)
        self.assertTrue(queue["metadata_matches_records"])
        self.assertTrue(queue["consistent"])
        self.assertTrue(queue["rust_refuses_start"])
        self.assertTrue(result["any_rust_refuses_start"])

    def test_empty_directory_is_consistent_and_does_not_block_start(self):
        with tempfile.TemporaryDirectory() as directory:
            result = SPOOL.inspect_directory(Path(directory))
        self.assertEqual(result["queues"], [])
        self.assertTrue(result["all_consistent"])
        self.assertFalse(result["any_rust_refuses_start"])

    def test_multi_file_queue_starts_at_read_cursor(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            first = [b"m.0 0 1700000000", b"m.1 1 1700000060", b"m.2 2 1700000120"]
            second = [b"m.3 3 1700000180", b"m.4 4 1700000240"]
            first_bytes = b"".join(encode(r) for r in first)
            second_bytes = b"".join(encode(r) for r in second)
            (path / (QUEUE + ".diskqueue.000000.dat")).write_bytes(first_bytes)
            (path / (QUEUE + ".diskqueue.000001.dat")).write_bytes(second_bytes)
            read_pos = len(encode(first[0])) + len(encode(first[1]))
            write_meta(path, QUEUE, 3, 0, read_pos, 1, len(second_bytes))
            records = [rec for _f, _p, rec in SPOOL.iter_queue_records(path, QUEUE, SPOOL.load_meta(path, QUEUE))]
        self.assertEqual(records, [b"m.2 2 1700000120", b"m.3 3 1700000180", b"m.4 4 1700000240"])

    def test_depth_mismatch_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            write_queue(path, QUEUE, [b"a.b 1 1700000000"], depth=5)
            result = SPOOL.inspect_directory(path)
        queue = result["queues"][0]
        self.assertFalse(queue["metadata_matches_records"])
        self.assertFalse(queue["consistent"])
        self.assertTrue(any("depth is 5" in warning for warning in queue["warnings"]))

    def test_crash_tail_is_reported_and_not_silently_replayed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            indexed = [b"a.b 1 1700000000", b"a.c 2 1700000060"]
            complete_tail = encode(b"a.d 3 1700000120")
            partial = b"\x00\x00\x00\x10abc"
            data = b"".join(encode(r) for r in indexed) + complete_tail + partial
            (path / (QUEUE + ".diskqueue.000000.dat")).write_bytes(data)
            end = len(encode(indexed[0]) + encode(indexed[1]))
            write_meta(path, QUEUE, 2, 0, 0, 0, end)
            inspected = SPOOL.inspect_directory(path)
            tail = inspected["queues"][0]["tail"]
            self.assertEqual(tail["complete_records"], 1)
            self.assertEqual(tail["trailing_bytes"] - tail["complete_bytes"], len(partial))
            output = io.StringIO()
            error_output = io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error_output):
                result = SPOOL.main(["replay", str(path), "--dry-run", "--json"])
            self.assertNotEqual(result, 0)
            self.assertIn("--include-tail", error_output.getvalue())

    def test_truncated_record_is_an_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / (QUEUE + ".diskqueue.000000.dat")).write_bytes(b"\x00\x00\x00\x20short")
            write_meta(path, QUEUE, 1, 0, 0, 0, 4 + 5)
            output = io.StringIO()
            error_output = io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error_output):
                result = SPOOL.main(["inspect", str(path), "--json"])
        self.assertEqual(result, 1)

    def test_strict_inspect_fails_on_crash_tail(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            complete = encode(b"a.b 1 1700000000")
            extra = encode(b"a.c 2 1700000060")
            (path / (QUEUE + ".diskqueue.000000.dat")).write_bytes(complete + extra)
            write_meta(path, QUEUE, 1, 0, 0, 0, len(complete))
            with contextlib.redirect_stdout(io.StringIO()):
                code = SPOOL.main(["inspect", str(path), "--strict"])
            self.assertEqual(code, 1)


class GoSpoolReplayTests(unittest.TestCase):
    def test_replay_sends_lines_and_archive_clears_go_spool(self):
        sink = TcpSink()
        try:
            with tempfile.TemporaryDirectory() as directory:
                base = Path(directory)
                spool_dir = base / "spool"
                archive_dir = base / "archive"
                spool_dir.mkdir()
                records = [b"a.b 1 1700000000", b"a.c 2 1700000060"]
                write_queue(spool_dir, QUEUE, records)
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    code = SPOOL.main(
                        [
                            "replay",
                            str(spool_dir),
                            "--host",
                            "127.0.0.1",
                            "--port",
                            str(sink.port),
                            "--archive",
                            str(archive_dir),
                            "--batch-lines",
                            "1",
                            "--json",
                        ]
                    )
                self.assertEqual(code, 0, output.getvalue())
                payload = json.loads(output.getvalue())
                self.assertEqual(payload["records"], 2)
                self.assertEqual(payload["lines"], 2)
                self.assertFalse(payload["dry_run"])
                self.assertFalse((spool_dir / (QUEUE + ".diskqueue.meta.dat")).exists())
                self.assertEqual(SPOOL.discover_queues(spool_dir), [])
                manifest = next(archive_dir.glob("archive-manifest-*.json"))
                manifest_data = json.loads(manifest.read_text(encoding="utf-8"))
                self.assertEqual(manifest_data["queues"][0]["records_replayed"], 2)
                self.assertTrue((archive_dir / (QUEUE + ".diskqueue.meta.dat")).exists())
        finally:
            sink.close()
        self.assertEqual(sink.messages, [b"a.b 1 1700000000\na.c 2 1700000060\n"])

    def test_dry_run_does_not_connect_or_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            archive_dir = base / "archive"
            write_queue(base, QUEUE, [b"a.b 1 1700000000"])
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = SPOOL.main(["replay", str(base), "--dry-run", "--archive", str(archive_dir), "--json"])
            self.assertEqual(code, 0)
            payload = json.loads(output.getvalue())
            self.assertEqual(payload["records"], 1)
            self.assertTrue(payload["dry_run"])
            self.assertEqual(payload["archived_files"], [])
            self.assertFalse(archive_dir.exists())
            self.assertEqual(SPOOL.discover_queues(base), [QUEUE])

    def test_include_tail_replays_complete_crash_tail_only(self):
        sink = TcpSink()
        try:
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory)
                indexed = [b"a.b 1 1700000000"]
                extra = encode(b"a.c 2 1700000060")
                partial = b"\x00\x00\x00\x10abc"
                data = b"".join(encode(r) for r in indexed) + extra + partial
                (path / (QUEUE + ".diskqueue.000000.dat")).write_bytes(data)
                write_meta(path, QUEUE, 1, 0, 0, 0, len(encode(indexed[0])))
                with contextlib.redirect_stdout(io.StringIO()):
                    code = SPOOL.main(
                        [
                            "replay",
                            str(path),
                            "--host",
                            "127.0.0.1",
                            "--port",
                            str(sink.port),
                            "--include-tail",
                        ]
                    )
                self.assertEqual(code, 0)
        finally:
            sink.close()
        self.assertEqual(sink.messages, [b"a.b 1 1700000000\na.c 2 1700000060\n"])

    def test_replay_refuses_depth_mismatch_and_connection_failure_keeps_spool(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            write_queue(path, QUEUE, [b"a.b 1 1700000000"], depth=3)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(SPOOL.main(["replay", str(path), "--dry-run"]), 1)

        sink = TcpSink()
        port = sink.port
        sink.close()
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            archive_dir = base / "archive"
            write_queue(base, QUEUE, [b"a.b 1 1700000000"])
            with contextlib.redirect_stderr(io.StringIO()):
                code = SPOOL.main(
                    [
                        "replay",
                        str(base),
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(port),
                        "--archive",
                        str(archive_dir),
                    ]
                )
            self.assertEqual(code, 1)
            self.assertFalse(archive_dir.exists())
            self.assertEqual(SPOOL.discover_queues(base), [QUEUE])

    def test_inspect_cli_json_for_clean_queue(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            write_queue(path, QUEUE, [b"a.b 1 1700000000"])
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = SPOOL.main(["inspect", str(path), "--json"])
            self.assertEqual(code, 0)
            payload = json.loads(output.getvalue())
            self.assertEqual(payload["queues"][0]["meta"]["depth"], 1)
            self.assertTrue(payload["queues"][0]["rust_refuses_start"])

    def test_queue_filter_and_unknown_queue(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            write_queue(path, QUEUE, [b"a.b 1 1700000000"])
            write_queue(path, "spool_other_x_2003", [b"x.y 1 1700000000"])
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = SPOOL.main(["replay", str(path), "--queue", QUEUE, "--dry-run", "--json"])
            self.assertEqual(code, 0)
            self.assertEqual([q["name"] for q in json.loads(output.getvalue())["queues"]], [QUEUE])
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(SPOOL.main(["replay", str(path), "--queue", "missing", "--dry-run"]), 1)


if __name__ == "__main__":
    unittest.main()
