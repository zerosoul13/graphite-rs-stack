"""Tests for explicit local-image builds, failure gating, and image presence."""

from __future__ import annotations

import importlib.util
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD_SCRIPT = ROOT / "scripts" / "build_local_images.py"
BUILD_SH = ROOT / "scripts" / "build.sh"
UP_SH = ROOT / "scripts" / "up.sh"
COMPOSE_LIB = ROOT / "scripts" / "compose_lib.sh"


def _load_build_module():
    path = BUILD_SCRIPT
    spec = importlib.util.spec_from_file_location("build_local_images", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _compose_build_services(path: Path) -> dict[str, dict[str, object]]:
    """Parse the subset of compose.yaml needed to compare local build targets."""
    services: dict[str, dict[str, object]] = {}
    current: str | None = None
    section: str | None = None
    in_services = False
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.rstrip()
        if line.strip() == "services:":
            in_services = True
            continue
        if not in_services:
            continue
        if line and not line.startswith((" ", "#")):
            break
        match = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
        if match:
            current = match.group(1)
            services[current] = {}
            section = None
            continue
        if current is None:
            continue
        match = re.match(r"^    ([A-Za-z0-9_-]+):\s*(.*)$", line)
        if match:
            key, value = match.group(1), match.group(2).strip()
            section = key
            if value:
                services[current][key] = value.strip("\"'")
            else:
                services[current][key] = {}
            continue
        match = re.match(r"^      ([A-Za-z0-9_-]+):\s*(.*)$", line)
        if match and section and isinstance(services[current].get(section), dict):
            nested = services[current][section]
            assert isinstance(nested, dict)
            nested[match.group(1)] = match.group(2).strip().strip("\"'")
    return {name: spec for name, spec in services.items() if "build" in spec}


class LocalImageSpecTests(unittest.TestCase):
    def test_local_image_specs_match_compose_yaml_build_services(self) -> None:
        module = _load_build_module()
        expected: dict[str, tuple[str, str, str]] = {}
        for service, spec in _compose_build_services(ROOT / "compose.yaml").items():
            build = spec["build"]
            if not isinstance(build, dict):
                build = {"context": str(build)}
            context = posixpath.normpath(str(build.get("context", ".")))
            dockerfile_value = str(build.get("dockerfile", "Dockerfile"))
            dockerfile = posixpath.normpath(posixpath.join(context, dockerfile_value))
            expected[service] = (str(spec["image"]), dockerfile, context)

        actual = {
            spec.service: (spec.image, spec.dockerfile, spec.context)
            for spec in module.LOCAL_IMAGES
        }
        self.assertEqual(expected, actual)
        self.assertTrue(actual)
        for service, (image, _, _) in actual.items():
            self.assertTrue(
                image.startswith("localhost/brownfield/") and image.endswith(":local"),
                f"{service} image must be a local localhost/brownfield tag: {image}",
            )

    def test_resolve_container_engine_maps_compose_commands(self) -> None:
        cases = {
            "podman compose": "podman",
            "podman-compose": "podman",
            "/usr/local/bin/podman-compose": "podman",
            "docker compose": "docker",
            "docker-compose": "docker",
        }
        for command, expected in cases.items():
            result = subprocess.run(
                ["bash", "-c", '. "$1"; resolve_container_engine "$2"', "_", str(COMPOSE_LIB), command],
                capture_output=True,
                text=True,
                check=False,
                env={**os.environ, "CONTAINER_ENGINE": "", "PODMAN": "", "DOCKER": ""},
            )
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual(expected, result.stdout.strip())

    def test_resolve_container_engine_honors_explicit_override(self) -> None:
        result = subprocess.run(
            ["bash", "-c", '. "$1"; resolve_container_engine "podman-compose"', "_", str(COMPOSE_LIB)],
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "CONTAINER_ENGINE": "docker"},
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("docker", result.stdout.strip())

    def test_resolve_container_engine_rejects_unknown_command(self) -> None:
        result = subprocess.run(
            ["bash", "-c", '. "$1"; resolve_container_engine "unknown-compose"', "_", str(COMPOSE_LIB)],
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "CONTAINER_ENGINE": ""},
        )
        self.assertNotEqual(0, result.returncode)
        self.assertIn("CONTAINER_ENGINE", result.stderr)


class _FakeTooling:
    """Fake container engine / compose / python shim for end-to-end script tests."""

    def __init__(self, test_case: unittest.TestCase) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="build-gating-"))
        test_case.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.engine = self.bin / "podman"
        self.engine_log = self.tmp / "engine.log"
        self.engine_state = self.tmp / "engine-state.json"
        self.compose = self.bin / "podman-compose"
        self.compose_log = self.tmp / "compose.log"
        self.stage_log = self.tmp / "stage.log"
        self.home = self.tmp / "home"
        self.home.mkdir()
        self._write_engine()
        self._write_compose()
        self._write_python_shim()
        for name in ("bash", "basename", "dirname", "cat", "env", "sh"):
            target = shutil.which(name)
            if target is None:
                raise AssertionError(f"required host tool not found: {name}")
            link = self.bin / name
            if not link.exists():
                link.symlink_to(target)
        self.set_state({})

    def _write_engine(self) -> None:
        self.engine.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "args = sys.argv[1:]\n"
            "log = Path(os.environ['FAKE_ENGINE_LOG'])\n"
            "with log.open('a', encoding='utf-8') as handle:\n"
            "    handle.write(json.dumps(args) + '\\n')\n"
            "state = json.loads(Path(os.environ['FAKE_ENGINE_STATE']).read_text(encoding='utf-8'))\n"
            "if args[:1] == ['info']:\n"
            "    mapping = [{'container_id': 0, 'host_id': 1000, 'size': 1},\n"
            "               {'container_id': 1, 'host_id': 100000, 'size': 65536}]\n"
            "    print(json.dumps({'host': {'security': {'rootless': True},\n"
            "        'idMappings': {'uidmap': mapping, 'gidmap': mapping}}}))\n"
            "    sys.exit(0)\n"
            "if args[:2] == ['image', 'inspect']:\n"
            "    image = args[2]\n"
            "    if image in state.get('missing_images', []):\n"
            "        print(f'Error: image {image} not known', file=sys.stderr)\n"
            "        sys.exit(1)\n"
            "    print('[]')\n"
            "    sys.exit(0)\n"
            "if args[:1] == ['build']:\n"
            "    image = args[args.index('-t') + 1]\n"
            "    failure = state.get('fail_builds', {}).get(image)\n"
            "    if failure:\n"
            "        sys.stdout.write(failure.get('stdout', ''))\n"
            "        sys.stderr.write(failure.get('stderr', ''))\n"
            "        sys.exit(int(failure.get('returncode', 125)))\n"
            "    print(f'SUCCESS fake build {image}')\n"
            "    sys.exit(0)\n"
            "sys.exit(0)\n",
            encoding="utf-8",
        )
        self.engine.chmod(0o755)

    def _write_compose(self) -> None:
        self.compose.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "args = sys.argv[1:]\n"
            "if args[:1] == ['version']:\n"
            "    print('podman-compose version: 1.0.6')\n"
            "    print('podman version 4.3.1')\n"
            "    sys.exit(0)\n"
            "if 'up' in args and '--help' in args:\n"
            "    print('usage: podman-compose up [-d] [--no-build]')\n"
            "    sys.exit(0)\n"
            "log = Path(os.environ['FAKE_COMPOSE_LOG'])\n"
            "with log.open('a', encoding='utf-8') as handle:\n"
            "    handle.write(json.dumps(args) + '\\n')\n"
            "sys.exit(int(os.environ.get('FAKE_COMPOSE_UP_RC', '0')))\n",
            encoding="utf-8",
        )
        self.compose.chmod(0o755)

    def _write_python_shim(self) -> None:
        shim = self.bin / "python3"
        shim.write_text(
            "#!/usr/bin/env bash\n"
            f'real_python="{sys.executable}"\n'
            'case "${1:-}" in\n'
            '  scripts/ready.py) echo "ready.py $*" >> "$FAKE_STAGE_LOG"; exit 0 ;;\n'
            '  scripts/seed.py) echo "seed.py $*" >> "$FAKE_STAGE_LOG"; exit 0 ;;\n'
            '  *) exec "$real_python" "$@" ;;\n'
            "esac\n",
            encoding="utf-8",
        )
        shim.chmod(0o755)

    def set_state(self, state: dict) -> None:
        self.engine_state.write_text(json.dumps(state), encoding="utf-8")

    def env(self, **extra: str) -> dict[str, str]:
        env = {
            "HOME": str(self.home),
            "PATH": f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}",
            "COMPOSE_CMD": "podman-compose",
            "COMPOSE_FILES": "-f compose.yaml",
            "FAKE_ENGINE_LOG": str(self.engine_log),
            "FAKE_ENGINE_STATE": str(self.engine_state),
            "FAKE_COMPOSE_LOG": str(self.compose_log),
            "FAKE_STAGE_LOG": str(self.stage_log),
            "READY_TIMEOUT_SECONDS": "1",
        }
        env.update(extra)
        return env

    def engine_calls(self) -> list[list[str]]:
        if not self.engine_log.exists():
            return []
        return [
            json.loads(line)
            for line in self.engine_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def compose_calls(self) -> list[list[str]]:
        if not self.compose_log.exists():
            return []
        return [
            json.loads(line)
            for line in self.compose_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def stage_calls(self) -> list[str]:
        if not self.stage_log.exists():
            return []
        return self.stage_log.read_text(encoding="utf-8").splitlines()


class BuildLocalImagesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.module = _load_build_module()
        self.specs = self.module.LOCAL_IMAGES
        self.tools = _FakeTooling(self)

    def _run(self) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(BUILD_SCRIPT), "--engine", str(self.tools.engine)],
            cwd=ROOT,
            env=self.tools.env(),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def test_build_failure_stops_immediately_with_image_and_real_error(self) -> None:
        first = self.specs[0]
        failure = {
            "stdout": "STEP 1/4: FROM docker.io/library/rust:1.100.1-bookworm\n",
            "stderr": "E: setgroups 65534 failed\nError: building at STEP \"RUN apt-get ...\": exit status 100\n",
            "returncode": 125,
        }
        self.tools.set_state({"fail_builds": {first.image: failure}})
        logged = ROOT / ".run" / f"build-{first.service}.log"
        self.addCleanup(logged.unlink, missing_ok=True)

        result = self._run()

        self.assertEqual(125, result.returncode)
        for fragment in (
            f"service '{first.service}'",
            first.image,
            "exit status: 125",
            "E: setgroups 65534 failed",
            "aborting before starting any containers",
            f".run/build-{first.service}.log",
        ):
            self.assertIn(fragment, result.stderr)
        calls = self.tools.engine_calls()
        self.assertEqual(1, len(calls), calls)
        self.assertEqual(first.build_command(str(self.tools.engine))[1:], calls[0])
        self.assertFalse(
            any(call[:2] == ["image", "inspect"] for call in calls),
            "must not inspect images after a failed build",
        )
        self.assertTrue(logged.is_file())
        self.assertIn("E: setgroups 65534 failed", logged.read_text(encoding="utf-8"))

    def test_successful_builds_verify_every_local_image(self) -> None:
        result = self._run()

        self.assertEqual(0, result.returncode, result.stderr)
        calls = self.tools.engine_calls()
        expected = []
        for spec in self.specs:
            expected.append(spec.build_command(str(self.tools.engine))[1:])
        for spec in self.specs:
            expected.append(spec.inspect_command(str(self.tools.engine))[1:])
        self.assertEqual(expected, calls)
        for spec in self.specs:
            self.assertIn(spec.image, result.stdout)
        self.assertIn(
            f"All {len(self.specs)} local images are present", result.stdout
        )

    def test_missing_image_after_successful_build_is_fatal(self) -> None:
        missing = self.specs[2]
        self.tools.set_state({"missing_images": [missing.image]})

        result = self._run()

        self.assertNotEqual(0, result.returncode)
        self.assertIn("expected local image missing after build", result.stderr)
        self.assertIn(missing.image, result.stderr)
        self.assertIn(f"service '{missing.service}'", result.stderr)
        self.assertIn("refusing to start containers", result.stderr)
        calls = self.tools.engine_calls()
        self.assertEqual(len(self.specs) * 2, len(calls))
        self.assertEqual(
            self.specs[-1].inspect_command(str(self.tools.engine))[1:],
            calls[-1],
        )


class UpBuildGatingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.module = _load_build_module()
        self.specs = self.module.LOCAL_IMAGES
        self.tools = _FakeTooling(self)

    def _run_up(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [str(UP_SH), *args],
            cwd=ROOT,
            env=self.tools.env(),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def test_failed_build_aborts_before_compose_up_and_readiness(self) -> None:
        first = self.specs[0]
        self.tools.set_state(
            {
                "fail_builds": {
                    first.image: {
                        "stderr": "Error: short-name \"rust:1.100.1-bookworm\" did not resolve\n",
                        "returncode": 125,
                    }
                }
            }
        )
        logged = ROOT / ".run" / f"build-{first.service}.log"
        self.addCleanup(logged.unlink, missing_ok=True)

        result = self._run_up()

        self.assertEqual(125, result.returncode)
        self.assertIn(first.image, result.stderr)
        self.assertIn("did not resolve", result.stderr)
        self.assertIn("aborting before starting any containers", result.stderr)
        self.assertEqual([], self.tools.compose_calls())
        self.assertEqual([], self.tools.stage_calls())

    def test_missing_local_image_after_build_aborts_before_compose_up(self) -> None:
        missing = self.specs[3]
        self.tools.set_state({"missing_images": [missing.image]})

        result = self._run_up()

        self.assertNotEqual(0, result.returncode)
        self.assertIn(missing.image, result.stderr)
        self.assertIn("refusing to start containers", result.stderr)
        self.assertEqual([], self.tools.compose_calls())
        self.assertEqual([], self.tools.stage_calls())

    def test_successful_up_builds_then_starts_without_rebuilding(self) -> None:
        result = self._run_up()

        self.assertEqual(0, result.returncode, result.stderr)
        calls = [
            call for call in self.tools.engine_calls() if call[:1] != ["info"]
        ]
        expected = []
        for spec in self.specs:
            expected.append(spec.build_command(str(self.tools.engine))[1:])
        for spec in self.specs:
            expected.append(spec.inspect_command(str(self.tools.engine))[1:])
        self.assertEqual(expected, calls)
        self.assertEqual(
            [["-f", "compose.yaml", "up", "-d", "--no-build"]],
            self.tools.compose_calls(),
        )
        self.assertEqual(
            ["ready.py scripts/ready.py", "seed.py scripts/seed.py"],
            self.tools.stage_calls(),
        )
        self.assertIn("Starting the Brownfield Graphite stack with: podman-compose", result.stdout)

    def test_compose_up_falls_back_when_no_build_flag_is_unsupported(self) -> None:
        self.tools.compose.write_text(
            self.tools.compose.read_text(encoding="utf-8").replace(
                "usage: podman-compose up [-d] [--no-build]",
                "usage: podman-compose up [-d]",
            ),
            encoding="utf-8",
        )
        self.tools.compose.chmod(0o755)

        result = self._run_up()

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(
            [["-f", "compose.yaml", "up", "-d"]],
            self.tools.compose_calls(),
        )
        self.assertEqual(2, len(self.tools.stage_calls()))

    def test_wait_only_skips_builds_and_up(self) -> None:
        result = self._run_up("--wait-only")

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([], self.tools.engine_calls())
        self.assertEqual([], self.tools.compose_calls())
        self.assertEqual(2, len(self.tools.stage_calls()))


class MakeBuildTargetTests(unittest.TestCase):
    def test_make_build_uses_explicit_builder(self) -> None:
        tools = _FakeTooling(self)
        first = _load_build_module().LOCAL_IMAGES[0]
        tools.set_state(
            {"fail_builds": {first.image: {"stderr": "boom\n", "returncode": 7}}}
        )
        logged = ROOT / ".run" / f"build-{first.service}.log"
        self.addCleanup(logged.unlink, missing_ok=True)
        result = subprocess.run(
            [str(BUILD_SH)],
            cwd=ROOT,
            env=tools.env(),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(7, result.returncode)
        self.assertIn(first.image, result.stderr)
        self.assertIn("boom", result.stderr)


if __name__ == "__main__":
    unittest.main()
