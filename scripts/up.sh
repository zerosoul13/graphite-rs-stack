#!/usr/bin/env bash
set -euo pipefail

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
cd "$ROOT"

WAIT_ONLY=0
for arg in "$@"; do
  case "$arg" in
    --wait-only) WAIT_ONLY=1 ;;
    *)
      echo "usage: $0 [--wait-only]" >&2
      exit 2
      ;;
  esac
done

# shellcheck source=scripts/compose_lib.sh
. "$ROOT/scripts/compose_lib.sh"

COMPOSE_FILES="${COMPOSE_FILES:--f compose.yaml}"

if [ "$WAIT_ONLY" -eq 0 ]; then
  COMPOSE_CMD="$(require_compose_cmd)"
  python3 scripts/preflight.py "$COMPOSE_CMD"
  ENGINE="$(resolve_container_engine "$COMPOSE_CMD")"
  echo "Building local images with: $ENGINE"
  # podman-compose 1.0.6 swallows `podman build` failures during `up`; build
  # explicitly with strict exit-code and image-presence checks first.
  python3 scripts/build_local_images.py --engine "$ENGINE"
  echo "Starting the Brownfield Graphite stack with: $COMPOSE_CMD"
  UP_ARGS=(up -d)
  if compose_supports_flag "$COMPOSE_CMD" --no-build up; then
    UP_ARGS+=(--no-build)
  fi
  # Word splitting is intentional so COMPOSE_CMD can be "podman compose" or "docker compose".
  # shellcheck disable=SC2086
  $COMPOSE_CMD $COMPOSE_FILES "${UP_ARGS[@]}"
fi

python3 scripts/ready.py
python3 scripts/seed.py
