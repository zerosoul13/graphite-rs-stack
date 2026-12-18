"""Tests for Compose teardown compatibility in scripts/down.sh."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOWN_SH = ROOT / "scripts" / "down.sh"


class ComposeDownTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="compose-down-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.sysbin = self.tmp / "sysbin"
        self.sysbin.mkdir()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        for name in ("bash", "cat", "dirname", "env"):
            target = shutil.which(name)
            if target is None:
                self.fail(f"required host tool not found: {name}")
            (self.sysbin / name).symlink_to(target)

    def _podman_compose(self, down_help: str) -> None:
        path = self.bin / "podman-compose"
        path.write_text(
            "#!/usr/bin/env bash\n"
            'if [ "${1:-}" = version ]; then\n'
            '  echo "podman-compose version 1.0.3"\n'
            "  exit 0\n"
            "fi\n"
            'if [ "${1:-}" = down ] && [ "${2:-}" = --help ]; then\n'
            f"  printf '%s\\n' {down_help!r}\n"
            "  exit 0\n"
            "fi\n"
            'echo "podman-compose $*"\n',
            encoding="utf-8",
        )
        path.chmod(0o755)

    def _run(self, *args: str):
        env = {
            "HOME": str(self.tmp),
            "PATH": ":".join(str(self.tmp / d) for d in ("bin", "sysbin")),
        }
        return subprocess.run(
            [str(DOWN_SH), *args],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_old_podman_compose_omits_unsupported_remove_orphans(self) -> None:
        self._podman_compose("usage: podman-compose down [-v]")
        result = self._run()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("podman-compose -f compose.yaml down\n", result.stdout)

    def test_remove_orphans_is_passed_when_help_lists_it(self) -> None:
        self._podman_compose("usage: podman-compose down [-v] [--remove-orphans]")
        result = self._run()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(
            "podman-compose -f compose.yaml down --remove-orphans\n", result.stdout
        )

    def test_volumes_flag_is_preserved(self) -> None:
        self._podman_compose("usage: podman-compose down [-v]")
        result = self._run("--volumes")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("podman-compose -f compose.yaml down -v\n", result.stdout)


if __name__ == "__main__":
    unittest.main()
