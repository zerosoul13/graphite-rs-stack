#!/usr/bin/env bash
set -euo pipefail

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
cd "$ROOT"

# shellcheck source=scripts/compose_lib.sh
. "$ROOT/scripts/compose_lib.sh"

COMPOSE_CMD="$(require_compose_cmd)"
ENGINE="$(resolve_container_engine "$COMPOSE_CMD")"
echo "Building local images with: $ENGINE"
exec python3 scripts/build_local_images.py --engine "$ENGINE"
