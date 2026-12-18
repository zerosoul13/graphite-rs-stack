#!/usr/bin/env bash
set -euo pipefail

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
cd "$ROOT"

VOLUMES=0
for arg in "$@"; do
  case "$arg" in
    --volumes) VOLUMES=1 ;;
    *)
      echo "usage: $0 [--volumes]" >&2
      exit 2
      ;;
  esac
done

# shellcheck source=scripts/compose_lib.sh
. "$ROOT/scripts/compose_lib.sh"

COMPOSE_CMD="$(require_compose_cmd)"
COMPOSE_FILES="${COMPOSE_FILES:--f compose.yaml}"

DOWN_ARGS=(down)
if compose_supports_flag "$COMPOSE_CMD" --remove-orphans down; then
  DOWN_ARGS+=(--remove-orphans)
fi
if [ "$VOLUMES" -eq 1 ]; then
  DOWN_ARGS+=(-v)
fi

# Word splitting is intentional so COMPOSE_CMD can be "podman compose" or "docker compose".
# shellcheck disable=SC2086
$COMPOSE_CMD $COMPOSE_FILES "${DOWN_ARGS[@]}"
