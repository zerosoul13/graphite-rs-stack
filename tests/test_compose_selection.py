"""Tests for Compose command auto-detection in scripts/compose.sh."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE_SH = ROOT / "scripts" / "compose.sh"


class ComposeSelectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="compose-select-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.sysbin = self.tmp / "sysbin"
        self.sysbin.mkdir()
        for name in ("bash", "cat", "dirname", "env"):
            target = shutil.which(name)
            if target is None:
                self.fail(f"required host tool not found: {name}")
            (self.sysbin / name).symlink_to(target)

    def _tool(self, directory: str, name: str, body: str) -> None:
        bin_dir = self.tmp / directory
        bin_dir.mkdir(exist_ok=True)
        path = bin_dir / name
        path.write_text("#!/usr/bin/env bash\n" + body + "\n")
        path.chmod(0o755)

    def _old_podman(self) -> None:
        self._tool(
            "old-podman",
            "podman",
            'if [ "${1:-}" = compose ]; then\n'
            '  echo "Error: unknown shorthand flag: \'f\' in -f" >&2\n'
            "  exit 125\n"
            "fi\n"
            'echo "podman $*"',
        )

    def _working_podman(self) -> None:
        self._tool(
            "podman",
            "podman",
            'if [ "${1:-}" = compose ] && [ "${2:-}" = version ]; then\n'
            '  echo "podman compose version 5.0.0"\n'
            "  exit 0\n"
            "fi\n"
            'echo "podman $*"',
        )

    def _working_docker(self) -> None:
        self._tool(
            "docker",
            "docker",
            'if [ "${1:-}" = compose ] && [ "${2:-}" = version ]; then\n'
            '  echo "Docker Compose version v2.29.0"\n'
            "  exit 0\n"
            "fi\n"
            'echo "docker $*"',
        )

    def _run(self, path_dirs: list[str], extra_env: dict[str, str] | None = None):
        env = {
            "HOME": str(self.tmp),
            "PATH": ":".join(str(self.tmp / d) for d in path_dirs + ["sysbin"]),
        }
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [str(COMPOSE_SH), "-f", "compose.yaml", "ps"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_prefers_podman_compose_when_it_works(self) -> None:
        self._working_podman()
        self._working_docker()
        result = self._run(["podman", "docker"])
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("podman compose -f compose.yaml ps\n", result.stdout)

    def test_old_podman_falls_back_to_docker_compose(self) -> None:
        self._old_podman()
        self._working_docker()
        result = self._run(["old-podman", "docker"])
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("docker compose -f compose.yaml ps\n", result.stdout)

    def test_old_podman_falls_back_to_podman_compose_binary(self) -> None:
        self._old_podman()
        self._tool(
            "podman-compose",
            "podman-compose",
            'if [ "${1:-}" = version ]; then\n'
            '  echo "podman-compose version 1.3.0"\n'
            "  exit 0\n"
            "fi\n"
            'echo "podman-compose $*"',
        )
        result = self._run(["old-podman", "podman-compose"])
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("podman-compose -f compose.yaml ps\n", result.stdout)

    def test_falls_back_to_docker_compose_v1(self) -> None:
        self._old_podman()
        self._tool(
            "docker-compose",
            "docker-compose",
            'if [ "${1:-}" = version ]; then\n'
            '  echo "Docker Compose version v2.29.0"\n'
            "  exit 0\n"
            "fi\n"
            'echo "docker-compose $*"',
        )
        result = self._run(["old-podman", "docker-compose"])
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("docker-compose -f compose.yaml ps\n", result.stdout)

    def test_explicit_override_is_honored(self) -> None:
        self._working_podman()
        self._working_docker()
        result = self._run(
            ["podman", "docker"], extra_env={"COMPOSE": "docker compose"}
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("docker compose -f compose.yaml ps\n", result.stdout)

    def test_no_working_compose_prints_guidance(self) -> None:
        self._old_podman()
        result = self._run(["old-podman"])
        self.assertEqual(1, result.returncode)
        self.assertEqual("", result.stdout)
        self.assertIn("no working Compose command found", result.stderr)
        self.assertIn('make up COMPOSE="docker compose"', result.stderr)
        self.assertIn('make up COMPOSE="podman-compose"', result.stderr)


if __name__ == "__main__":
    unittest.main()
