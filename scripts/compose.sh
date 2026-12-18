#!/usr/bin/env bash
set -euo pipefail

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
cd "$ROOT"

# shellcheck source=scripts/compose_lib.sh
. "$ROOT/scripts/compose_lib.sh"

COMPOSE_CMD="$(require_compose_cmd)"
# Word splitting is intentional so COMPOSE_CMD can be "podman compose" or "docker compose".
# shellcheck disable=SC2086
exec $COMPOSE_CMD "$@"
