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
  echo "Starting the Brownfield Graphite stack with: $COMPOSE_CMD"
  # Word splitting is intentional so COMPOSE_CMD can be "podman compose" or "docker compose".
  # shellcheck disable=SC2086
  $COMPOSE_CMD $COMPOSE_FILES up -d --build
fi

python3 scripts/ready.py
python3 scripts/seed.py
