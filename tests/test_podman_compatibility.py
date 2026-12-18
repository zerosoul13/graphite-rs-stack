"""Guards for building and running the stack with rootless Podman."""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PREFLIGHT = ROOT / "scripts" / "preflight.py"
DOCKERFILES = sorted(ROOT.glob("docker/**/Dockerfile")) + sorted(
    ROOT.glob("docker/*.Dockerfile")
)
DOCKERFILES += [ROOT / "deploy" / "graphite-web-exporter" / "Dockerfile"]
COMPOSE_FILES = [
    ROOT / "compose.yaml",
    ROOT / "docker" / "clickhouse" / "compose.yaml",
    ROOT / "docker" / "reference" / "graphite-web" / "compose.yaml",
    ROOT / "docker" / "reference" / "legacy-graphite-api" / "compose.yaml",
]


def _compose_services(path: Path) -> dict[str, list[str]]:
    services: dict[str, list[str]] = {}
    current: str | None = None
    in_services = False
    for raw in path.read_text(encoding="utf-8").splitlines():
        if raw.strip() == "services:":
            in_services = True
            continue
        if not in_services:
            continue
        if raw and not raw.startswith((" ", "#")):
            break
        match = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", raw)
        if match:
            current = match.group(1)
            services[current] = []
            continue
        if current is not None:
            services[current].append(raw)
    return services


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
                if not image.startswith(("docker.io/", "localhost/")):
                    problems.append(f"{compose.relative_to(ROOT)}: {image}")
        self.assertEqual([], problems)

    def test_compose_build_services_tag_localhost_images(self) -> None:
        problems = []
        for compose in COMPOSE_FILES:
            for service, lines in _compose_services(compose).items():
                if not any(re.match(r"^\s+build:\s*$", line) for line in lines):
                    continue
                images = [
                    match.group(1).strip("\"'")
                    for line in lines
                    for match in [re.match(r"^\s+image:\s*(\S+)", line)]
                    if match
                ]
                if not images or not all(image.startswith("localhost/") for image in images):
                    problems.append(
                        f"{compose.relative_to(ROOT)}: {service} "
                        f"image={images or 'missing'}"
                    )
        self.assertEqual([], problems)


class PodmanPreflightTests(unittest.TestCase):
    def _run_preflight(self, podman_info: dict, compose_cmd: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory(prefix="podman-preflight-") as tmp:
            fake = Path(tmp) / "podman"
            fake.write_text(
                "#!/usr/bin/env python3\n"
                "import json, sys\n"
                f"print(json.dumps({podman_info!r}))\n",
                encoding="utf-8",
            )
            fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
            env = dict(os.environ)
            env["PATH"] = f"{tmp}{os.pathsep}{env.get('PATH', '')}"
            return subprocess.run(
                [sys.executable, str(PREFLIGHT), compose_cmd],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )

    @staticmethod
    def _info(
        rootless: bool,
        second_id: int | None = None,
        id_map_keys: tuple[str, str] = ("uidmap", "gidmap"),
    ) -> dict:
        uid_map = [{"container_id": 0, "host_id": 1000, "size": 1}]
        gid_map = [{"container_id": 0, "host_id": 1000, "size": 1}]
        if second_id is not None:
            entry = {"container_id": 1, "host_id": second_id, "size": 65536}
            uid_map.append(entry)
            gid_map.append(entry)
        uid_key, gid_key = id_map_keys
        return {
            "host": {
                "security": {"rootless": rootless},
                "idMappings": {uid_key: uid_map, gid_key: gid_map},
            }
        }

    def test_single_id_rootless_mapping_is_rejected_with_fix(self) -> None:
        result = self._run_preflight(self._info(True), "podman-compose")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("crun: setgroups: Invalid argument", result.stderr)
        self.assertIn("usermod --add-subuids", result.stderr)
        self.assertIn("podman system migrate", result.stderr)

    def test_subordinate_id_range_is_accepted(self) -> None:
        result = self._run_preflight(self._info(True, 100000), "podman compose")
        self.assertEqual(0, result.returncode, result.stderr)

    def test_camel_case_id_map_keys_are_also_accepted(self) -> None:
        info = self._info(True, 100000, id_map_keys=("uidMap", "gidMap"))
        result = self._run_preflight(info, "podman compose")
        self.assertEqual(0, result.returncode, result.stderr)

    def test_rootful_podman_is_not_blocked(self) -> None:
        result = self._run_preflight(self._info(False), "podman-compose")
        self.assertEqual(0, result.returncode, result.stderr)

    def test_docker_compose_is_not_inspected(self) -> None:
        result = self._run_preflight(self._info(True), "docker compose")
        self.assertEqual(0, result.returncode, result.stderr)

    def test_cni_network_backend_warns_about_service_dns(self) -> None:
        info = self._info(True, 100000)
        info["host"]["networkBackend"] = "cni"
        result = self._run_preflight(info, "podman-compose")
        self.assertEqual(0, result.returncode)
        self.assertIn("CNI network backend", result.stderr)
        self.assertIn("netavark", result.stderr)
        self.assertIn("failed to lookup address information", result.stderr)

    def test_netavark_backend_emits_no_dns_warning(self) -> None:
        info = self._info(True, 100000)
        info["host"]["networkBackend"] = "netavark"
        result = self._run_preflight(info, "podman-compose")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertNotIn("warning:", result.stderr)


if __name__ == "__main__":
    unittest.main()
