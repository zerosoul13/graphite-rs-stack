"""Guards for building and running the stack with rootless Podman."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILES = sorted(ROOT.glob("docker/**/Dockerfile")) + sorted(
    ROOT.glob("docker/*.Dockerfile")
)
DOCKERFILES += [ROOT / "deploy" / "graphite-web-exporter" / "Dockerfile"]
COMPOSE_FILES = [ROOT / "compose.yaml", ROOT / "docker" / "clickhouse" / "compose.yaml"]


class PodmanCompatibilityTests(unittest.TestCase):
    def test_dockerfile_base_images_are_fully_qualified(self) -> None:
        problems = []
        for dockerfile in DOCKERFILES:
            for line in dockerfile.read_text(encoding="utf-8").splitlines():
                match = re.match(r"\s*FROM\s+(\S+)", line, re.IGNORECASE)
                if match and not match.group(1).startswith("docker.io/"):
                    problems.append(f"{dockerfile.relative_to(ROOT)}: {line.strip()}")
        self.assertEqual([], problems)

    def test_apt_gets_disable_sandbox_user_for_rootless_podman(self) -> None:
        problems = []
        for dockerfile in DOCKERFILES:
            for line in dockerfile.read_text(encoding="utf-8").splitlines():
                if "apt-get" in line and "APT::Sandbox::User=root" not in line:
                    problems.append(f"{dockerfile.relative_to(ROOT)}: {line.strip()}")
        self.assertEqual([], problems)

    def test_compose_images_are_fully_qualified(self) -> None:
        problems = []
        for compose in COMPOSE_FILES:
            for line in compose.read_text(encoding="utf-8").splitlines():
                match = re.match(r"\s*image:\s*(\S+)", line)
                if not match:
                    continue
                image = match.group(1).strip("\"'")
                if not image.startswith(("docker.io/", "brownfield/")):
                    problems.append(f"{compose.relative_to(ROOT)}: {image}")
        self.assertEqual([], problems)


if __name__ == "__main__":
    unittest.main()
