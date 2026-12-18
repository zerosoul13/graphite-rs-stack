"""Tests for Compose selection and teardown in the conformance lifecycle."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from conformance.lifecycle import LifecycleSession, resolve_compose_command


class LifecycleComposeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="lifecycle-compose-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.log = self.tmp / "calls.log"
        if shutil.which("bash") is None:
            self.fail("required host tool not found: bash")

    def _target(self) -> SimpleNamespace:
        return SimpleNamespace(
            root=self.tmp,
            lifecycle={
                "compose_path": Path("compose.yaml"),
                "compose_command": None,
                "down_timeout_seconds": 30,
            },
        )

    def _tool(self, name: str, down_help: str) -> Path:
        path = self.bin / name
        bash = shutil.which("bash")
        path.write_text(
            f"#!{bash}\n"
            'if [ "${1:-}" = version ]; then\n'
            '  echo "podman-compose version 1.0.3"\n'
            "  exit 0\n"
            "fi\n"
            'if [ "${3:-}" = down ] && [ "${4:-}" = --help ]; then\n'
            f"  printf '%s\\n' {down_help!r}\n"
            "  exit 0\n"
            "fi\n"
            f"printf '%s\\n' \"$*\" >> {str(self.log)!r}\n",
            encoding="utf-8",
        )
        path.chmod(0o755)
        return path

    def test_resolve_compose_command_falls_back_to_podman_compose(self) -> None:
        self._tool("podman-compose", "usage: podman-compose down [-v]")
        with mock.patch.dict(os.environ, {"PATH": str(self.bin)}):
            self.assertEqual(["podman-compose"], resolve_compose_command(self._target()))

    def _run_stop(self, down_help: str) -> list[str]:
        tool = self._tool("podman-compose", down_help)
        session = LifecycleSession(self._target())
        session.compose_command = [str(tool)]
        session.started = True
        self.assertIsNone(session.stop())
        return self.log.read_text(encoding="utf-8").splitlines()

    def test_stop_omits_unsupported_remove_orphans(self) -> None:
        self.assertEqual(
            ["-f compose.yaml down -v"],
            self._run_stop("usage: podman-compose down [-v]"),
        )

    def test_stop_adds_remove_orphans_when_supported(self) -> None:
        self.assertEqual(
            ["-f compose.yaml down -v --remove-orphans"],
            self._run_stop("usage: podman-compose down [-v] [--remove-orphans]"),
        )


if __name__ == "__main__":
    unittest.main()
