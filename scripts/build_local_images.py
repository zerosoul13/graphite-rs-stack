#!/usr/bin/env python3
"""Build every locally-built stack image with explicit exit-code gating.

podman-compose 1.0.6 does not stop when ``podman build`` fails: during
``up`` it logs the non-zero exit code and carries on to ``podman run``, which
then fails with a misleading ``Trying to pull localhost/...`` error because the
locally tagged image was never created. Build each image with the container
engine directly, stop at the first failure with the image name and real build
output, and verify every expected ``localhost/brownfield/*:local`` tag exists
before Compose is allowed to start containers.
"""

from __future__ import annotations

import argparse
import collections
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

ROOT = Path(__file__).resolve().parents[1]
RUN_DIR = ROOT / ".run"
TAIL_LINES = 80


@dataclass(frozen=True)
class LocalImage:
    service: str
    image: str
    dockerfile: str
    context: str

    def build_command(self, engine: str) -> list[str]:
        return [
            engine,
            "build",
            "-f",
            self.dockerfile,
            "-t",
            self.image,
            self.context,
        ]

    def inspect_command(self, engine: str) -> list[str]:
        return [engine, "image", "inspect", self.image]


# Keep in sync with the services that declare ``build:`` in compose.yaml.
# tests/test_up_build_gating.py asserts this table matches compose.yaml.
LOCAL_IMAGES: tuple[LocalImage, ...] = (
    LocalImage(
        service="ingest",
        image="localhost/brownfield/go-carbon-rs:local",
        dockerfile="docker/go-carbon-rs.Dockerfile",
        context=".",
    ),
    LocalImage(
        service="carbon-relay",
        image="localhost/brownfield/carbon-relay:local",
        dockerfile="docker/carbon-relay.Dockerfile",
        context=".",
    ),
    LocalImage(
        service="graphite-api",
        image="localhost/brownfield/graphite-api:local",
        dockerfile="docker/graphite-api.Dockerfile",
        context=".",
    ),
    LocalImage(
        service="graphite-web",
        image="localhost/brownfield/graphite-web:local",
        dockerfile="docker/graphite-web.Dockerfile",
        context=".",
    ),
    LocalImage(
        service="graphite-web-exporter",
        image="localhost/brownfield/graphite-web-exporter:local",
        dockerfile="deploy/graphite-web-exporter/Dockerfile",
        context="deploy/graphite-web-exporter",
    ),
    LocalImage(
        service="grafana",
        image="localhost/brownfield/grafana:local",
        dockerfile="deploy/grafana/Dockerfile",
        context="deploy/grafana",
    ),
)


def _tail_lines(path: Path, limit: int) -> list[str]:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            return list(collections.deque(handle, maxlen=limit))
    except OSError:
        return []


def _build_hints(output: str) -> list[str]:
    hints: list[str] = []
    lowered = output.lower()
    if "setgroups" in lowered or "setegid" in lowered:
        hints.append(
            "rootless Podman could not drop privileges inside the build; check the "
            "rootless subordinate UID/GID mapping (preflight runs before builds)."
        )
    if "setgroups" not in lowered and any(
        marker in lowered
        for marker in (
            "storage",
            "lchown",
            "layer not found",
            "not owned by you",
        )
    ):
        hints.append(
            "if Podman storage is stale after a subordinate ID-map change, reset it "
            "with `podman system reset -f` and re-run `make up`."
        )
    if "short-name" in lowered or "did not resolve to an alias" in lowered:
        hints.append(
            "check `/etc/containers/registries.conf` unqualified-search settings; "
            "all stack references should already be fully qualified."
        )
    return hints


def _build_one(engine: str, spec: LocalImage) -> tuple[int, list[str], Path | None]:
    command = spec.build_command(engine)
    print(f"==> Building {spec.image} ({spec.service})", flush=True)
    print(f"    {' '.join(command)}", flush=True)
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        errors="replace",
        dir=RUN_DIR,
        prefix=f"build-{spec.service}-",
        suffix=".log",
        delete=False,
    )
    log_path = Path(handle.name)
    try:
        with handle:
            process = subprocess.Popen(
                command,
                cwd=str(ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
            assert process.stdout is not None
            for line in process.stdout:
                sys.stdout.write(line)
                sys.stdout.flush()
                handle.write(line)
            returncode = process.wait()
    except OSError as error:
        handle.close()
        log_path.unlink(missing_ok=True)
        message = f"error: could not run container engine `{engine}`: {error}"
        print(message, file=sys.stderr, flush=True)
        return 127, [message], None

    if returncode == 0:
        log_path.unlink(missing_ok=True)
        print(f"==> Built {spec.image}", flush=True)
        return 0, [], None

    saved_log = RUN_DIR / f"build-{spec.service}.log"
    try:
        log_path.replace(saved_log)
    except OSError:
        saved_log = log_path
    tail = _tail_lines(saved_log, TAIL_LINES)
    hints = _build_hints("".join(tail))
    lines = [
        f"error: build failed for service '{spec.service}' ({spec.image})",
        f"  command: {' '.join(command)}",
        f"  exit status: {returncode}",
        f"  full build log: {saved_log.relative_to(ROOT)}",
        f"--- last {TAIL_LINES} lines of build output ---",
        *(line.rstrip("\n") for line in tail),
        "--- end of build output ---",
        *hints,
        "error: aborting before starting any containers; fix the build error above and re-run `make up`.",
    ]
    for line in lines:
        print(line, file=sys.stderr, flush=True)
    return returncode, lines, saved_log


def _missing_images(engine: str, specs: Sequence[LocalImage]) -> list[tuple[LocalImage, str]]:
    missing: list[tuple[LocalImage, str]] = []
    for spec in specs:
        try:
            result = subprocess.run(
                spec.inspect_command(engine),
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                errors="replace",
                check=False,
            )
        except OSError as error:
            missing.append((spec, str(error)))
            continue
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip().splitlines()
            missing.append((spec, detail[0] if detail else "image not present"))
    return missing


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--engine",
        default=None,
        help="container engine command to run builds with (default: $CONTAINER_ENGINE or podman)",
    )
    args = parser.parse_args(argv)
    engine = args.engine or os.environ.get("CONTAINER_ENGINE", "podman")
    if not engine.strip():
        print("error: container engine command is empty", file=sys.stderr)
        return 2

    for spec in LOCAL_IMAGES:
        returncode, _, _ = _build_one(engine, spec)
        if returncode != 0:
            return returncode if 1 <= returncode <= 255 else 1

    missing = _missing_images(engine, LOCAL_IMAGES)
    if missing:
        for spec, detail in missing:
            print(
                f"error: expected local image missing after build: {spec.image} "
                f"(service '{spec.service}'): {detail}",
                file=sys.stderr,
                flush=True,
            )
            print(
                f"  command: {' '.join(spec.inspect_command(engine))}",
                file=sys.stderr,
                flush=True,
            )
        print(
            "error: refusing to start containers because expected local images are "
            "missing; Compose would try to pull them from a registry.",
            file=sys.stderr,
            flush=True,
        )
        return 1

    print(
        f"All {len(LOCAL_IMAGES)} local images are present: "
        + ", ".join(spec.image for spec in LOCAL_IMAGES),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
