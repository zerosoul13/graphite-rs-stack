#!/usr/bin/env python3
"""Translate the pinned pure Rust refinement cores to Lean and check for drift.

Runs the pinned Charon/Aeneas toolchain over each translation entry in
``proofs/lean/refinement-toolchain.json``, compares the generated Lean files
with the checked-in copies under ``proofs/lean/``, and verifies the refinement
manifest's Rust source hashes. Exits non-zero on translation failure or drift.

Usage::

    python3 scripts/translate_refinement.py --component-dir ../go-carbon-rs
    python3 scripts/translate_refinement.py --component-dir ../go-carbon-rs --write
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PINS = ROOT / "proofs" / "lean" / "refinement-toolchain.json"
MANIFEST = ROOT / "proofs" / "lean" / "refinement-manifest.json"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run(cmd, cwd=None, env=None, capture=True):
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=env,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.STDOUT if capture else None,
        text=True,
    )
    if proc.returncode != 0:
        output = (proc.stdout or "").strip()
        if output:
            print(output, file=sys.stderr)
        raise SystemExit(f"command failed ({proc.returncode}): {' '.join(str(c) for c in cmd)}")
    return proc


def toolchain_dir() -> Path:
    override = os.environ.get("REFINEMENT_TOOLCHAIN_DIR")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".cache" / "graphite-rs-stack" / "refinement"


def find_aeneas_dir(pins: dict) -> Path:
    root = toolchain_dir()
    candidates = [root / f"aeneas-{pins['aeneas']['release']}"]
    if (root / "aeneas").is_file():
        candidates.append(root)
    for candidate in candidates:
        if (candidate / "aeneas").is_file() and (candidate / "charon").is_file():
            return candidate
    raise SystemExit(
        "pinned Aeneas/Charon binaries not found; run "
        "`python3 scripts/setup_refinement_toolchain.py --translation-only` first"
    )


def verify_tools(aeneas_dir: Path, pins: dict) -> tuple[Path, Path]:
    aeneas = aeneas_dir / "aeneas"
    charon = aeneas_dir / "charon"
    for path, expected, label in (
        (aeneas, pins["aeneas"]["binary_sha256"], "aeneas"),
        (charon, pins["charon"]["binary_sha256"], "charon"),
    ):
        actual = sha256_file(path)
        if actual != expected:
            raise SystemExit(
                f"{label} sha256 mismatch: got {actual}, pinned {expected}"
            )
    version = run([str(aeneas), "-version"]).stdout.strip()
    if pins["aeneas"]["release"] not in version:
        raise SystemExit(f"aeneas version mismatch: {version!r}")
    charon_version = run([str(charon), "version"]).stdout.strip()
    if pins["charon"]["commit"] not in charon_version:
        raise SystemExit(f"charon version mismatch: {charon_version!r}")
    return aeneas, charon


def check_manifest_sources(component_dir: Path, entry: dict) -> None:
    if not MANIFEST.is_file():
        raise SystemExit(f"missing refinement manifest: {MANIFEST}")
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    component = entry["component"]
    clause = entry["clause"]
    manifest_entry = (
        manifest.get("components", {})
        .get(component, {})
        .get("clauses", {})
        .get(clause)
    )
    if not isinstance(manifest_entry, dict):
        raise SystemExit(
            f"refinement-manifest.json has no entry for {component} {clause}"
        )
    source_files = manifest_entry.get("source_files")
    if not isinstance(source_files, dict) or not source_files:
        raise SystemExit(f"manifest entry {component} {clause} has no source_files")
    for rel_path, expected in sorted(source_files.items()):
        path = component_dir / rel_path
        if not path.is_file():
            raise SystemExit(f"manifest source file missing: {rel_path}")
        actual = sha256_file(path)
        if actual != expected:
            raise SystemExit(
                f"manifest source hash drifted for {component} {clause}: "
                f"{rel_path} got {actual}, manifest {expected}"
            )


def translate_entry(
    entry: dict,
    component_dir: Path,
    stack: Path,
    aeneas: Path,
    charon: Path,
    pins: dict,
    write: bool,
) -> None:
    crate_dir = component_dir / entry["crate_dir"]
    if not (crate_dir / "Cargo.toml").is_file():
        raise SystemExit(f"translation crate missing: {crate_dir}")
    crate_name = entry["crate_name"]
    subdir = Path(entry["lean_subdir"].replace("/", os.sep))
    expected_generated = [
        Path(rel).relative_to(entry["lean_subdir"])
        for rel in entry["generated_files"]
    ]
    with tempfile.TemporaryDirectory(prefix="bro47-translate-") as tmp_name:
        tmp = Path(tmp_name)
        llbc_dir = tmp / "llbc"
        llbc_dir.mkdir()
        env = os.environ.copy()
        env["RUSTUP_TOOLCHAIN"] = pins["rust_nightly"]
        env["CARGO_TARGET_DIR"] = str(tmp / "target")
        run(
            [
                str(charon),
                "cargo",
                "--preset=aeneas",
                "--dest",
                str(llbc_dir),
            ],
            cwd=crate_dir,
            env=env,
        )
        llbc = llbc_dir / f"{crate_name}.llbc"
        if not llbc.is_file():
            raise SystemExit(f"Charon did not produce {llbc}")
        lean_dir = tmp / "lean"
        lean_dir.mkdir()
        run(
            [
                str(aeneas),
                "-backend",
                "lean",
                "-split-files",
                "-subdir",
                entry["lean_subdir"],
                "-dest",
                str(lean_dir),
                "-namespace",
                entry["lean_namespace"],
                str(llbc),
            ]
        )
        generated_root = lean_dir / subdir
        generated_files = sorted(
            p.relative_to(generated_root) for p in generated_root.rglob("*.lean")
        )
        template_files = [p for p in generated_files if p.name.endswith("_Template.lean")]
        actual_generated = [p for p in generated_files if p not in template_files]
        if sorted(actual_generated) != sorted(expected_generated):
            raise SystemExit(
                f"generated Lean file set changed for {entry['component']} {entry['clause']}: "
                f"got {[str(p) for p in actual_generated]}, expected "
                f"{[str(p) for p in expected_generated]}"
            )
        template = next(
            (generated_root / p for p in template_files), None
        )
        external_models = entry.get("external_model_files", [])
        external_text = ""
        for rel in external_models:
            model_path = stack / "proofs" / "lean" / rel
            if not model_path.is_file():
                raise SystemExit(f"hand-written external model missing: {model_path}")
            external_text += model_path.read_text(encoding="utf-8") + "\n"
        if template is not None:
            template_text = template.read_text(encoding="utf-8")
            for name in re.findall(
                r"^\s*(?:axiom|def)\s+([A-Za-z0-9_'.]+)", template_text, re.MULTILINE
            ):
                if not re.search(
                    rf"^\s*(?:axiom|def)\s+{re.escape(name)}\b", external_text, re.MULTILINE
                ):
                    raise SystemExit(
                        f"external model does not define {name} for "
                        f"{entry['component']} {entry['clause']}"
                    )
        for rel in expected_generated:
            generated_path = generated_root / rel
            checked_in = stack / "proofs" / "lean" / entry["lean_subdir"] / rel
            generated_text = generated_path.read_text(encoding="utf-8")
            if write:
                checked_in.parent.mkdir(parents=True, exist_ok=True)
                checked_in.write_text(generated_text, encoding="utf-8")
                print(f"wrote {checked_in.relative_to(stack)}")
                continue
            if not checked_in.is_file():
                raise SystemExit(
                    f"checked-in generated Lean missing: {checked_in.relative_to(stack)}"
                )
            checked_text = checked_in.read_text(encoding="utf-8")
            if generated_text != checked_text:
                diff = "".join(
                    difflib.unified_diff(
                        checked_text.splitlines(keepends=True),
                        generated_text.splitlines(keepends=True),
                        fromfile=f"checked-in/{rel.as_posix()}",
                        tofile=f"regenerated/{rel.as_posix()}",
                    )
                )
                print(diff, file=sys.stderr)
                raise SystemExit(
                    f"generated Lean drifted for {entry['component']} {entry['clause']}: "
                    f"{rel.as_posix()}"
                )
            print(f"ok: {checked_in.relative_to(stack)} matches pinned translation")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--component-dir",
        action="append",
        default=[],
        type=Path,
        help="path to a component checkout (e.g. ../go-carbon-rs); repeatable",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="update checked-in generated Lean instead of checking for drift",
    )
    parser.add_argument("--stack-dir", type=Path, default=ROOT)
    args = parser.parse_args()

    pins = json.loads(PINS.read_text(encoding="utf-8"))
    aeneas_dir = find_aeneas_dir(pins)
    aeneas, charon = verify_tools(aeneas_dir, pins)
    component_dirs = {p.resolve() for p in args.component_dir}
    if not component_dirs:
        raise SystemExit("pass --component-dir pointing at the affected component checkout")
    for entry in pins["translations"]:
        candidates = [p for p in component_dirs if (p / entry["crate_dir"]).is_dir()]
        if not candidates:
            raise SystemExit(
                f"no --component-dir contains {entry['crate_dir']} for "
                f"{entry['component']} {entry['clause']}"
            )
        component_dir = candidates[0]
        check_manifest_sources(component_dir, entry)
        translate_entry(
            entry,
            component_dir,
            args.stack_dir,
            aeneas,
            charon,
            pins,
            args.write,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
