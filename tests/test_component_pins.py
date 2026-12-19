from __future__ import annotations

import importlib.util
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "component_pins"


def _load_module():
    path = ROOT / "scripts" / "check_component_pins.py"
    spec = importlib.util.spec_from_file_location("check_component_pins", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _create_repo(path: Path, commits: int) -> list[str]:
    path.mkdir(parents=True)
    _git(path, "init", "-q")
    _git(path, "symbolic-ref", "HEAD", "refs/heads/main")
    _git(path, "config", "user.name", "Fixture Bot")
    _git(path, "config", "user.email", "fixture@example.invalid")
    shas = []
    for index in range(commits):
        (path / "history.txt").write_text(
            "".join(f"line {number}\n" for number in range(index + 1)),
            encoding="utf-8",
        )
        _git(path, "add", "history.txt")
        _git(path, "commit", "-q", "-m", f"fixture commit {index + 1}")
        shas.append(_git(path, "rev-parse", "HEAD"))
    return shas


def _write_root(root: Path, pins: dict[str, tuple[str, str | None]], reviewed_ref: str = "main") -> None:
    """Write a minimal component-pins policy and Dockerfiles under root.

    pins maps component name -> (commit, repo-or-None). Component names are
    graphite-api-rs, carbon-relay-rs, or go-carbon-rs.
    """
    repo_map = {
        "graphite-api-rs": ("docker/graphite-api.Dockerfile", "GRAPHITE_API_REF"),
        "carbon-relay-rs": ("docker/carbon-relay.Dockerfile", "CARBON_RELAY_REF"),
        "go-carbon-rs": ("docker/go-carbon-rs.Dockerfile", "GO_CARBON_RS_REF"),
    }
    (root / "docker").mkdir(parents=True)
    components = {}
    for name, (pin, repo_override) in pins.items():
        dockerfile, arg = repo_map[name]
        repo = repo_override or f"zerosoul13/{name}"
        components[name] = {
            "repo": f"zerosoul13/{name}",
            "dockerfile": dockerfile,
            "arg": arg,
            "reviewed_ref": reviewed_ref,
        }
        (root / dockerfile).write_text(
            "FROM rust\n"
            f"ARG {arg}={pin}\n"
            f"RUN git clone https://github.com/{repo}.git /src \\\n"
            f' && git checkout --detach "${{{arg}}}"\n',
            encoding="utf-8",
        )
    (root / "component-pins.json").write_text(
        json.dumps({"schema": 1, "components": components}, indent=2) + "\n",
        encoding="utf-8",
    )


class ComponentPinGateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load_module()

    def test_def001_def003_stale_fixture_is_discovered(self) -> None:
        entries, errors = self.mod.discover_dockerfile_pins(FIXTURES / "def001_003")
        self.assertEqual(errors, [])
        pins = {entry["arg"]: entry["pin"] for entry in entries}
        self.assertEqual(
            pins["GRAPHITE_API_REF"],
            "6d6d829b330051f73b4758966e71ad6b199f9474",
        )
        self.assertEqual(
            pins["CARBON_RELAY_REF"],
            "7911c981661b61afc435d70534a07199432699c9",
        )
        self.assertEqual(
            {entry["repo"] for entry in entries},
            {"zerosoul13/graphite-api-rs", "zerosoul13/carbon-relay-rs"},
        )

    def test_def001_def003_stale_fixture_fails_gate(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "fixture"
            shutil.copytree(FIXTURES / "def001_003", root)
            repos = {
                "graphite-api-rs": _create_repo(Path(directory) / "graphite-api-rs", 2),
                "carbon-relay-rs": _create_repo(Path(directory) / "carbon-relay-rs", 2),
            }
            report = self.mod.run_checks(
                root=root,
                repo_paths={name: Path(directory) / name for name in repos},
            )
            self.assertEqual(report["status"], "failed")
            self.assertEqual(len(report["checks"]), 2)
            self.assertTrue(
                all(check["status"] != "fresh" for check in report["checks"]),
                report["checks"],
            )
            self.assertTrue(
                any("does not resolve to a commit" in error for error in report["errors"]),
                report["errors"],
            )

    def test_stale_pin_behind_reviewed_main_fails_with_clear_message(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            graph_commits = _create_repo(base / "repos" / "graphite-api-rs", 16)
            relay_commits = _create_repo(base / "repos" / "carbon-relay-rs", 16)
            root = base / "root"
            _write_root(
                root,
                {
                    "graphite-api-rs": (graph_commits[0], None),
                    "carbon-relay-rs": (relay_commits[0], None),
                },
            )
            report_path = base / "reports" / "component-pins.json"
            stdout = io.StringIO()
            stderr = io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = self.mod.main(
                    [
                        "--root",
                        str(root),
                        "--repo",
                        f"graphite-api-rs={base / 'repos' / 'graphite-api-rs'}",
                        "--repo",
                        f"carbon-relay-rs={base / 'repos' / 'carbon-relay-rs'}",
                        "--json-report",
                        str(report_path),
                        "--offline",
                    ]
                )
            self.assertEqual(code, 1)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "failed")
            by_name = {check["component"]: check for check in report["checks"]}
            for name, commits in (
                ("graphite-api-rs", graph_commits),
                ("carbon-relay-rs", relay_commits),
            ):
                check = by_name[name]
                self.assertEqual(check["status"], "stale")
                self.assertEqual(check["commits_behind"], 15)
                self.assertEqual(check["reviewed_commit"], commits[-1])
                self.assertIn("stale pin", check["detail"])
                self.assertIn("15 commit(s) behind reviewed main", check["detail"])
            self.assertIn("stale pin", stdout.getvalue())
            self.assertIn("component pin freshness check failed", stderr.getvalue())

    def test_fresh_pin_passes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            commits = _create_repo(base / "repos" / "graphite-api-rs", 3)
            root = base / "root"
            _write_root(root, {"graphite-api-rs": (commits[-1], None)})
            report = self.mod.run_checks(
                root=root,
                repo_paths={"graphite-api-rs": base / "repos" / "graphite-api-rs"},
                offline=True,
            )
            self.assertEqual(report["status"], "ok", report["errors"])
            self.assertEqual(report["checks"][0]["status"], "fresh")
            self.assertEqual(report["checks"][0]["commits_behind"], 0)
            self.assertEqual(report["errors"], [])
            self.assertEqual(
                self.mod.main(
                    [
                        "--root",
                        str(root),
                        "--repo",
                        f"graphite-api-rs={base / 'repos' / 'graphite-api-rs'}",
                        "--offline",
                        "--quiet",
                    ]
                ),
                0,
            )

    def test_not_ancestor_pin_fails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            repo = base / "repos" / "graphite-api-rs"
            commits = _create_repo(repo, 2)
            _git(repo, "checkout", "-q", "-b", "side", commits[0])
            (repo / "side.txt").write_text("side\n", encoding="utf-8")
            _git(repo, "add", "side.txt")
            _git(repo, "commit", "-q", "-m", "side commit")
            side = _git(repo, "rev-parse", "HEAD")
            _git(repo, "checkout", "-q", "main")
            root = base / "root"
            _write_root(root, {"graphite-api-rs": (side, None)})
            report = self.mod.run_checks(
                root=root,
                repo_paths={"graphite-api-rs": repo},
                offline=True,
            )
            self.assertEqual(report["status"], "failed")
            check = report["checks"][0]
            self.assertEqual(check["status"], "not_ancestor")
            self.assertIn("is not an ancestor of reviewed main", check["detail"])
            self.assertEqual(check["reviewed_commit"], commits[-1])

    def test_release_tag_reviewed_ref(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            repo = base / "repos" / "graphite-api-rs"
            commits = _create_repo(repo, 3)
            _git(repo, "tag", "v1.2.3", commits[1])
            # Pin equal to the reviewed release tag passes even though main advanced.
            root = base / "root_fresh"
            _write_root(
                root,
                {"graphite-api-rs": (commits[1], None)},
                reviewed_ref="v1.2.3",
            )
            report = self.mod.run_checks(
                root=root,
                repo_paths={"graphite-api-rs": repo},
                offline=True,
            )
            self.assertEqual(report["status"], "ok", report["errors"])
            self.assertEqual(report["checks"][0]["reviewed_commit"], commits[1])
            # A pin behind the reviewed tag fails.
            root = base / "root_stale"
            _write_root(
                root,
                {"graphite-api-rs": (commits[0], None)},
                reviewed_ref="v1.2.3",
            )
            report = self.mod.run_checks(
                root=root,
                repo_paths={"graphite-api-rs": repo},
                offline=True,
            )
            self.assertEqual(report["status"], "failed")
            self.assertEqual(report["checks"][0]["status"], "stale")
            self.assertEqual(report["checks"][0]["commits_behind"], 1)

    def test_uncovered_component_pin_fails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            commits = _create_repo(base / "repos" / "graphite-api-rs", 1)
            root = base / "root"
            _write_root(root, {"graphite-api-rs": (commits[-1], None)})
            (root / "docker" / "extra.Dockerfile").write_text(
                "FROM rust\n"
                "ARG EXTRA_REF=" + "1" * 40 + "\n"
                "RUN git clone https://github.com/zerosoul13/extra.git /src\n",
                encoding="utf-8",
            )
            report = self.mod.run_checks(
                root=root,
                repo_paths={"graphite-api-rs": base / "repos" / "graphite-api-rs"},
                offline=True,
            )
            self.assertEqual(report["status"], "failed")
            self.assertTrue(
                any("uncovered component pin" in error for error in report["errors"]),
                report["errors"],
            )
            self.assertTrue(
                any("EXTRA_REF" in error for error in report["errors"]),
                report["errors"],
            )

    def test_policy_repo_mismatch_fails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            commits = _create_repo(base / "repos" / "graphite-api-rs", 1)
            root = base / "root"
            _write_root(
                root,
                {"graphite-api-rs": (commits[-1], "someone-else/graphite-api-rs")},
            )
            report = self.mod.run_checks(
                root=root,
                repo_paths={"graphite-api-rs": base / "repos" / "graphite-api-rs"},
                offline=True,
            )
            self.assertEqual(report["status"], "failed")
            self.assertIn("policy expects", report["checks"][0]["detail"])

    def test_repository_policy_covers_every_dockerfile_pin(self) -> None:
        entries, errors = self.mod.discover_dockerfile_pins(ROOT)
        self.assertEqual(errors, [])
        discovered = {(entry["dockerfile"], entry["arg"]): entry for entry in entries}
        policy = self.mod.load_policy(ROOT / "component-pins.json")
        policy_keys = {
            (entry["dockerfile"], entry["arg"])
            for entry in policy["components"].values()
        }
        self.assertEqual(set(discovered), policy_keys)
        self.assertEqual(
            {entry["arg"] for entry in entries},
            {"CARBON_RELAY_REF", "GO_CARBON_RS_REF", "GRAPHITE_API_REF"},
        )
        for entry in entries:
            self.assertRegex(entry["pin"], r"^[0-9a-f]{40}$")
            self.assertEqual(entry["repo"], policy["components"][
                next(
                    name
                    for name, item in policy["components"].items()
                    if item["dockerfile"] == entry["dockerfile"]
                    and item["arg"] == entry["arg"]
                )
            ]["repo"])

    def test_policy_matches_release_gate_stack_pins(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "release_gate", ROOT / "scripts" / "release_gate.py"
        )
        assert spec is not None and spec.loader is not None
        release_gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(release_gate)
        policy = self.mod.load_policy(ROOT / "component-pins.json")
        policy_pins = {
            (
                name,
                entry["dockerfile"],
                entry["arg"],
            )
            for name, entry in policy["components"].items()
        }
        self.assertEqual(policy_pins, set(release_gate.STACK_PINS))


if __name__ == "__main__":
    unittest.main()
