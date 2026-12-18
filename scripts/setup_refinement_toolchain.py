#!/usr/bin/env python3
"""Materialize the pinned Lean implementation-refinement toolchain (BRO-47).

Downloads and verifies the pinned Aeneas release (which bundles the matching
Charon binaries), checks the pinned Rust nightly used by Charon, and prepares
the Lean 4.37.1-compatible Aeneas Lean backend package at proofs/aeneas-lean
plus the frozen Lake dependencies in proofs/lean.

The cache directory is controlled by REFINEMENT_TOOLCHAIN_DIR (default
``~/.cache/graphite-rs-stack/refinement``); CI caches it between runs.

Usage::

    python3 scripts/setup_refinement_toolchain.py
    python3 scripts/setup_refinement_toolchain.py --translation-only
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PINS = ROOT / "proofs" / "lean" / "refinement-toolchain.json"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run(cmd, cwd=None, env=None, check=True, capture=False):
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=env,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.STDOUT if capture else None,
        text=True,
    )
    if check and proc.returncode != 0:
        output = (proc.stdout or "").strip()
        raise SystemExit(
            f"command failed ({proc.returncode}): {' '.join(str(c) for c in cmd)}"
            + (f"\n{output}" if output else "")
        )
    return proc


def cache_dir() -> Path:
    override = os.environ.get("REFINEMENT_TOOLCHAIN_DIR")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".cache" / "graphite-rs-stack" / "refinement"


def verify_binaries(aeneas_dir: Path, pins: dict) -> None:
    aeneas = aeneas_dir / "aeneas"
    charon = aeneas_dir / "charon"
    driver = aeneas_dir / "charon-driver"
    for path, expected, label in (
        (aeneas, pins["aeneas"]["binary_sha256"], "aeneas binary"),
        (charon, pins["charon"]["binary_sha256"], "charon binary"),
        (driver, pins["charon"]["driver_binary_sha256"], "charon-driver binary"),
    ):
        if not path.is_file():
            raise SystemExit(f"missing {label}: {path}")
        actual = sha256_file(path)
        if actual != expected:
            raise SystemExit(
                f"{label} sha256 mismatch: got {actual}, pinned {expected}"
            )
    version = run([str(aeneas), "-version"], capture=True).stdout.strip()
    if pins["aeneas"]["release"] not in version:
        raise SystemExit(
            f"aeneas version mismatch: got {version!r}, pinned {pins['aeneas']['release']!r}"
        )
    charon_version = run([str(charon), "version"], capture=True).stdout.strip()
    if pins["charon"]["commit"] not in charon_version:
        raise SystemExit(
            f"charon version mismatch: got {charon_version!r}, "
            f"pinned commit {pins['charon']['commit']!r}"
        )


def ensure_aeneas(pins: dict) -> Path:
    if platform.system() != "Linux":
        raise SystemExit(f"unsupported platform {platform.system()}; pinned asset is Linux x86_64")
    if platform.machine() not in ("x86_64", "amd64"):
        raise SystemExit(
            f"unsupported architecture {platform.machine()}; pinned asset is Linux x86_64"
        )
    root = cache_dir()
    aeneas_dir = root / f"aeneas-{pins['aeneas']['release']}"
    marker = aeneas_dir / ".verified-sha256"
    if aeneas_dir.is_dir() and marker.is_file():
        if marker.read_text().strip() == pins["aeneas"]["asset_sha256"]:
            try:
                verify_binaries(aeneas_dir, pins)
                return aeneas_dir
            except SystemExit:
                pass
    root.mkdir(parents=True, exist_ok=True)
    asset = root / pins["aeneas"]["asset"]
    if not asset.is_file() or sha256_file(asset) != pins["aeneas"]["asset_sha256"]:
        print(f"downloading {pins['aeneas']['asset_url']}")
        with urllib.request.urlopen(pins["aeneas"]["asset_url"], timeout=180) as response, asset.open(
            "wb"
        ) as handle:
            shutil.copyfileobj(response, handle)
    digest = sha256_file(asset)
    if digest != pins["aeneas"]["asset_sha256"]:
        raise SystemExit(
            f"Aeneas asset sha256 mismatch: got {digest}, pinned {pins['aeneas']['asset_sha256']}"
        )
    staging = Path(tempfile.mkdtemp(prefix="aeneas-extract-", dir=str(root)))
    try:
        run(["tar", "-xzf", str(asset), "-C", str(staging)])
        verify_binaries(staging, pins)
        if aeneas_dir.exists():
            shutil.rmtree(aeneas_dir)
        staging.rename(aeneas_dir)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    # The release ships a Lean 4.36 prebuilt backend; keep only the source we
    # repackage for Lean 4.37.1.
    backend_lake = aeneas_dir / "backends" / "lean" / ".lake"
    if backend_lake.exists():
        shutil.rmtree(backend_lake, ignore_errors=True)
    marker.write_text(pins["aeneas"]["asset_sha256"] + "\n")
    return aeneas_dir


def ensure_rust_nightly(pins: dict) -> None:
    channel = pins["rust_nightly"]
    rustup = shutil.which("rustup")
    if rustup is None:
        cargo_bin = Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo")) / "bin" / "rustup"
        if cargo_bin.is_file():
            rustup = str(cargo_bin)
        else:
            raise SystemExit(
                "rustup not found; install rustup and run this script again "
                "(Charon requires the pinned Rust nightly with rustc-dev)"
            )
    listing = run([rustup, "toolchain", "list"], capture=True, check=False).stdout
    if not any(line.startswith(channel) for line in listing.splitlines()):
        print(f"installing Rust {channel} with rustc-dev components")
        components = []
        for component in pins["rust_toolchain_components"]:
            components += ["--component", component]
        run(
            [
                rustup,
                "toolchain",
                "install",
                channel,
                "--profile",
                "minimal",
                *components,
            ]
        )


def prepare_lean_backend(stack: Path, aeneas_dir: Path, pins: dict) -> Path:
    backend_dest = stack / "proofs" / "aeneas-lean"
    patch_path = stack / pins["lean_backend"]["compatibility_patch"]
    patch_sha = sha256_file(patch_path)
    marker = backend_dest / ".bro47-prepared"
    if (
        backend_dest.is_dir()
        and marker.is_file()
        and marker.read_text().strip() == patch_sha
    ):
        return backend_dest
    source = aeneas_dir / "backends" / "lean"
    if not source.is_dir():
        raise SystemExit(f"Aeneas Lean backend source missing: {source}")
    if backend_dest.exists():
        shutil.rmtree(backend_dest)
    shutil.copytree(
        source,
        backend_dest,
        ignore=shutil.ignore_patterns(".lake", "lake-manifest.json", "lean-toolchain"),
    )
    run(["git", "apply", "-p1", "--unsafe-paths", str(patch_path)], cwd=backend_dest)
    (backend_dest / "lean-toolchain").write_text(pins["lean_toolchain"] + "\n")
    marker.write_text(patch_sha + "\n")
    return backend_dest


def ensure_lake_deps(stack: Path, pins: dict) -> None:
    proof_dir = stack / "proofs" / "lean"
    lake = shutil.which("lake")
    if lake is None:
        raise SystemExit(
            "lake not found; install elan and Lean "
            f"{pins['lean_toolchain']} (proofs/lean/lean-toolchain)"
        )
    version = run([lake, "--version"], cwd=proof_dir, capture=True).stdout.strip()
    if "4.37.1" not in version:
        raise SystemExit(
            f"lake version mismatch: {version!r}; expected Lean 4.37.1 "
            "(run `elan toolchain install leanprover/lean4:v4.37.1`)"
        )
    mathlib = proof_dir / ".lake" / "packages" / "mathlib"
    if not mathlib.is_dir():
        print("materializing frozen Lake dependencies (mathlib cache)")
        run([lake, "update"], cwd=proof_dir)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--translation-only",
        action="store_true",
        help="only install/verify Charon+Aeneas and Rust nightly; skip Lean backend/lake setup",
    )
    parser.add_argument(
        "--lean-only",
        action="store_true",
        help="only prepare the Lean backend and Lake dependencies; skip Rust nightly check",
    )
    parser.add_argument("--stack-dir", type=Path, default=ROOT)
    args = parser.parse_args()

    if args.translation_only and args.lean_only:
        raise SystemExit("--translation-only and --lean-only are mutually exclusive")
    pins = json.loads(PINS.read_text(encoding="utf-8"))
    aeneas_dir = ensure_aeneas(pins)
    if not args.lean_only:
        ensure_rust_nightly(pins)
        print(
            f"verified Aeneas {pins['aeneas']['release']} ({pins['aeneas']['commit'][:8]}), "
            f"Charon {pins['charon']['version']} ({pins['charon']['commit'][:8]}), "
            f"Rust {pins['rust_nightly']} at {aeneas_dir}"
        )
    if args.translation_only:
        return 0
    backend = prepare_lean_backend(args.stack_dir, aeneas_dir, pins)
    ensure_lake_deps(args.stack_dir, pins)
    print(
        f"prepared {backend.relative_to(args.stack_dir)} with Lean "
        f"{pins['lean_toolchain']} and mathlib {pins['lean_backend']['mathlib']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
