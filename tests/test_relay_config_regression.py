"""Unit checks for the BRO-48 destination config-parity image regression."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_module():
    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    path = ROOT / "scripts" / "relay_config_regression.py"
    spec = importlib.util.spec_from_file_location("relay_config_regression", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class RelayConfigRegressionTests(unittest.TestCase):
    def test_dockerfile_pin_matches_proof_wall_relay_pin(self) -> None:
        module = _load_module()
        dockerfile = (ROOT / "docker" / "carbon-relay.Dockerfile").read_text(
            encoding="utf-8"
        )
        pins = module.PIN_RE.findall(dockerfile)
        self.assertEqual(len(pins), 2)
        self.assertEqual(set(pins), {pins[0]})
        pin = module.read_dockerfile_pin(ROOT / "docker" / "carbon-relay.Dockerfile")
        self.assertEqual(pin, pins[0])
        self.assertRegex(pin, r"^[0-9a-f]{40}$")
        manifest = json.loads((ROOT / "docs" / "proof-wall.json").read_text(encoding="utf-8"))
        relay = next(item for item in manifest["components"] if item["id"] == "relay")
        self.assertEqual(relay["code_pin"]["value"], pin)
        self.assertIn(
            'LABEL org.opencontainers.image.source="https://github.com/zerosoul13/carbon-relay-rs" org.opencontainers.image.revision="${CARBON_RELAY_REF}"',
            dockerfile,
        )

    def test_read_dockerfile_pin_rejects_missing_pin(self) -> None:
        module = _load_module()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "Dockerfile"
            path.write_text("FROM scratch\nARG OTHER=1\n", encoding="utf-8")
            self.assertIsNone(module.read_dockerfile_pin(path))

    def test_cases_cover_bro48_edges(self) -> None:
        module = _load_module()
        by_option = {case.option: case for case in module.CASES}
        expected = {
            "": True,
            "prefix=": False,
            "notPrefix=": False,
            "sub=": False,
            "notSub=": False,
            "regex=": False,
            "notRegex=": False,
            "flush=0": True,
            "iobuf=0": True,
            "connbuf=0": True,
            "spoolbuf=0": True,
            "spoolmaxbytesperfile=0": True,
            "spoolsyncevery=0": True,
            "spoolsyncperiod=0": True,
            "spoolsleep=0": True,
            "unspoolsleep=0": True,
            "reconn=0": False,
        }
        self.assertEqual({option: case.expected_accepted for option, case in by_option.items()}, expected)
        self.assertEqual(len(module.CASES), len(expected))
        self.assertEqual(len({case.case_id for case in module.CASES}), len(expected))

    def test_render_config_places_destination_option(self) -> None:
        module = _load_module()
        reference = next(case for case in module.CASES if case.case_id == "reference")
        config = module.render_config(reference)
        self.assertIn('destinations = ["127.0.0.1:9"]', config)
        self.assertIn('listen_addr = "0.0.0.0:2003"', config)
        prefix = next(
            case for case in module.CASES if case.case_id == "empty-matcher-prefix"
        )
        self.assertIn(
            'destinations = ["127.0.0.1:9 prefix="]', module.render_config(prefix)
        )
        reconn = next(case for case in module.CASES if case.case_id == "reconn-zero")
        self.assertIn(
            'destinations = ["127.0.0.1:9 reconn=0"]', module.render_config(reconn)
        )

    def test_image_revision_reads_docker_and_podman_inspect_shapes(self) -> None:
        module = _load_module()
        original_run = module._run
        revision = "c" * 40
        try:
            for payload in (
                [{"Config": {"Labels": {"org.opencontainers.image.revision": revision}}}],
                [{"Labels": {"org.opencontainers.image.revision": revision}}],
            ):
                module._run = lambda *args, payload=payload, **kwargs: module.subprocess.CompletedProcess(
                    args=[], returncode=0, stdout=json.dumps(payload), stderr=""
                )
                self.assertEqual(module.image_revision(["podman"], "img"), (revision, None))
            module._run = lambda *args, **kwargs: module.subprocess.CompletedProcess(
                args=[], returncode=0, stdout=json.dumps([{"Config": {"Labels": {}}}]), stderr=""
            )
            self.assertEqual(module.image_revision(["docker"], "img"), (None, None))
            module._run = lambda *args, **kwargs: module.subprocess.CompletedProcess(
                args=[], returncode=1, stdout="", stderr="No such image"
            )
            observed, error = module.image_revision(["docker"], "img")
            self.assertIsNone(observed)
            self.assertIn("No such image", error or "")
        finally:
            module._run = original_run

    def test_resolve_engine_honors_explicit_and_env(self) -> None:
        module = _load_module()
        self.assertEqual(module.resolve_engine("podman"), ["podman"])
        previous = os.environ.get("CONTAINER_ENGINE")
        os.environ["CONTAINER_ENGINE"] = "podman --root /tmp/root"
        try:
            self.assertEqual(
                module.resolve_engine(None), ["podman", "--root", "/tmp/root"]
            )
        finally:
            if previous is None:
                os.environ.pop("CONTAINER_ENGINE", None)
            else:
                os.environ["CONTAINER_ENGINE"] = previous

    def test_container_run_command_mounts_config_and_publishes_port(self) -> None:
        module = _load_module()
        command = module.container_run_command(
            ["docker"],
            "relay-cfg-reg-test",
            Path("/tmp/work/relay.ini"),
            "localhost/brownfield/carbon-relay:local",
            32123,
        )
        self.assertEqual(command[:3], ["docker", "run", "--detach"])
        self.assertIn("--name", command)
        index = command.index("--publish")
        self.assertEqual(command[index + 1], "127.0.0.1:32123:2003")
        index = command.index("--volume")
        self.assertEqual(
            command[index + 1], "/tmp/work/relay.ini:/etc/carbon-relay-ng.ini:ro"
        )
        self.assertEqual(command[-1], "localhost/brownfield/carbon-relay:local")

    def test_evaluate_accepts_matching_observations(self) -> None:
        module = _load_module()
        accepted_case = next(case for case in module.CASES if case.case_id == "zero-flush")
        rejected_case = next(
            case for case in module.CASES if case.case_id == "empty-matcher-prefix"
        )
        accepted = module.evaluate_config_case(
            accepted_case,
            {
                "outcome": "running",
                "exit_code": None,
                "port_reachable": True,
                "log_tail": [],
            },
        )
        self.assertEqual(accepted["status"], "passed")
        self.assertTrue(accepted["actual"]["accepted"])
        rejected = module.evaluate_config_case(
            rejected_case,
            {
                "outcome": "exited",
                "exit_code": 1,
                "port_reachable": False,
                "log_tail": ["prefix needs a non-empty value"],
            },
        )
        self.assertEqual(rejected["status"], "passed")
        self.assertFalse(rejected["actual"]["accepted"])

    def test_evaluate_rejects_old_pin_behavior(self) -> None:
        module = _load_module()
        empty_case = next(
            case for case in module.CASES if case.case_id == "empty-matcher-prefix"
        )
        # A pre-BRO-48 image accepted `prefix=` and stayed running.
        old_empty = module.evaluate_config_case(
            empty_case,
            {
                "outcome": "running",
                "exit_code": None,
                "port_reachable": True,
                "log_tail": [],
            },
        )
        self.assertEqual(old_empty["status"], "failed")
        zero_case = next(case for case in module.CASES if case.case_id == "zero-flush")
        # A pre-BRO-48 image rejected `flush=0` and exited.
        old_zero = module.evaluate_config_case(
            zero_case,
            {
                "outcome": "exited",
                "exit_code": 1,
                "port_reachable": False,
                "log_tail": ["flush needs a positive number, got \"0\""],
            },
        )
        self.assertEqual(old_zero["status"], "failed")
        # reconn=0 exiting zero or staying up is not a fail-fast rejection.
        reconn_case = next(case for case in module.CASES if case.case_id == "reconn-zero")
        zero_exit = module.evaluate_config_case(
            reconn_case,
            {
                "outcome": "exited",
                "exit_code": 0,
                "port_reachable": False,
                "log_tail": [],
            },
        )
        self.assertEqual(zero_exit["status"], "failed")
        still_up = module.evaluate_config_case(
            reconn_case,
            {
                "outcome": "running",
                "exit_code": None,
                "port_reachable": True,
                "log_tail": [],
            },
        )
        self.assertEqual(still_up["status"], "failed")

    def test_evaluate_fails_cleanly_on_engine_errors(self) -> None:
        module = _load_module()
        accepted_case = next(case for case in module.CASES if case.case_id == "reference")
        rejected_case = next(
            case for case in module.CASES if case.case_id == "empty-matcher-sub"
        )
        error_observation = {
            "outcome": "start_error",
            "exit_code": None,
            "port_reachable": False,
            "log_tail": [],
            "error": "image not found",
        }
        self.assertEqual(
            module.evaluate_config_case(accepted_case, error_observation)["status"],
            "failed",
        )
        self.assertEqual(
            module.evaluate_config_case(rejected_case, error_observation)["status"],
            "failed",
        )

    def test_execute_regression_reports_revision_and_every_case(self) -> None:
        module = _load_module()
        original_revision = module.image_revision
        original_case = module.run_config_case
        try:
            module.image_revision = lambda engine, image: ("a" * 40, None)

            def fake_case(engine, image, case, startup_timeout):
                if case.expected_accepted:
                    return {
                        "outcome": "running",
                        "exit_code": None,
                        "port_reachable": True,
                        "log_tail": [],
                    }
                return {
                    "outcome": "exited",
                    "exit_code": 1,
                    "port_reachable": False,
                    "log_tail": ["config error"],
                }

            module.run_config_case = fake_case
            checks, context = module.execute_regression(
                ["docker"], module.DEFAULT_IMAGE, "a" * 40, 1.0
            )
        finally:
            module.image_revision = original_revision
            module.run_config_case = original_case
        self.assertEqual(len(checks), len(module.CASES) + 1)
        self.assertEqual([c for c in checks if c["status"] != "passed"], [])
        self.assertEqual(context["expected_revision"], "a" * 40)
        self.assertEqual(context["observed_revision"], "a" * 40)

    def test_execute_regression_flags_revision_and_behavior_failures(self) -> None:
        module = _load_module()
        original_revision = module.image_revision
        original_case = module.run_config_case
        try:
            module.image_revision = lambda engine, image: ("b" * 40, None)

            def fake_case(engine, image, case, startup_timeout):
                if case.case_id == "empty-matcher-prefix":
                    return {
                        "outcome": "running",
                        "exit_code": None,
                        "port_reachable": True,
                        "log_tail": [],
                    }
                if case.expected_accepted:
                    return {
                        "outcome": "running",
                        "exit_code": None,
                        "port_reachable": True,
                        "log_tail": [],
                    }
                return {
                    "outcome": "exited",
                    "exit_code": 1,
                    "port_reachable": False,
                    "log_tail": [],
                }

            module.run_config_case = fake_case
            checks, _ = module.execute_regression(
                ["docker"], module.DEFAULT_IMAGE, "a" * 40, 1.0
            )
        finally:
            module.image_revision = original_revision
            module.run_config_case = original_case
        failed = {check["id"] for check in checks if check["status"] == "failed"}
        self.assertEqual(failed, {"image-revision", "config:empty-matcher-prefix"})

    def test_finish_writes_report_and_exit_code(self) -> None:
        module = _load_module()
        checks = [
            module._check("ok", "ok check", True, 1, 1, "fine"),
            module._check("bad", "bad check", False, 1, 2, "wrong"),
        ]
        context = {
            "image": module.DEFAULT_IMAGE,
            "engine": "docker",
            "expected_revision": "a" * 40,
            "observed_revision": "b" * 40,
        }
        with tempfile.TemporaryDirectory() as directory:
            report_path = Path(directory) / "reports" / "relay-config-regression.json"
            args = module.argparse.Namespace(
                report=report_path, json=False, startup_timeout=1.0
            )
            import contextlib
            import io

            captured = io.StringIO()
            with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(io.StringIO()):
                status = module._finish(checks, context, args)
            payload = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(status, 1)
        self.assertEqual(payload["summary"], {"total": 2, "passed": 1, "failed": 1})
        self.assertEqual(payload["checks"][1]["id"], "bad")
        self.assertIn("Summary: 1 passed, 1 failed (2 total)", captured.getvalue())


if __name__ == "__main__":
    unittest.main()
