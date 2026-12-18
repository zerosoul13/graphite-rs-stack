#!/usr/bin/env bash
# Shared Compose command resolution for the stack scripts.

resolve_compose_cmd() {
  if [ -n "${COMPOSE_CMD:-}" ]; then
    printf '%s\n' "$COMPOSE_CMD"
    return 0
  fi
  if [ -n "${COMPOSE:-}" ]; then
    printf '%s\n' "$COMPOSE"
    return 0
  fi
  if command -v podman >/dev/null 2>&1 && podman compose version >/dev/null 2>&1; then
    printf '%s\n' "podman compose"
    return 0
  fi
  if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    printf '%s\n' "docker compose"
    return 0
  fi
  if command -v podman-compose >/dev/null 2>&1 && podman-compose version >/dev/null 2>&1; then
    printf '%s\n' "podman-compose"
    return 0
  fi
  if command -v docker-compose >/dev/null 2>&1 && docker-compose version >/dev/null 2>&1; then
    printf '%s\n' "docker-compose"
    return 0
  fi
  return 1
}

require_compose_cmd() {
  local cmd
  if cmd="$(resolve_compose_cmd)"; then
    printf '%s\n' "$cmd"
    return 0
  fi
  cat >&2 <<'MSG'
error: no working Compose command found.

Tried, in order:
  podman compose version
  docker compose version
  podman-compose version
  docker-compose version

Install one of:
  - Docker with Compose v2: docker compose (https://docs.docker.com/compose/install/)
  - podman-compose: pip install podman-compose (or apt install podman-compose)
  - Podman 4.9+ with a Compose provider (docker-compose or podman-compose)

Or pass the command explicitly:
  make up COMPOSE="docker compose"
  make up COMPOSE="podman-compose"
MSG
  return 1
}

compose_supports_flag() {
  local cmd="$1"
  local flag="$2"
  shift 2
  local help
  # Word splitting is intentional so cmd can be "podman compose" or "docker compose".
  # shellcheck disable=SC2086
  help="$($cmd "$@" --help 2>&1 || true)"
  case "$help" in
    *"$flag"*) return 0 ;;
    *) return 1 ;;
  esac
}

resolve_container_engine() {
  local compose_cmd="$1"
  local first base
  if [ -n "${CONTAINER_ENGINE:-}" ]; then
    printf '%s\n' "$CONTAINER_ENGINE"
    return 0
  fi
  # Word splitting is intentional so compose_cmd can be "podman compose" or "docker compose".
  # shellcheck disable=SC2086
  set -- $compose_cmd
  first="${1:-}"
  base="$(basename -- "$first")"
  case "$base" in
    podman|podman-compose)
      printf '%s\n' "${PODMAN:-podman}"
      ;;
    docker|docker-compose)
      printf '%s\n' "${DOCKER:-docker}"
      ;;
    *)
      echo "error: cannot tell which container engine backs Compose command '$compose_cmd'; set CONTAINER_ENGINE=podman or CONTAINER_ENGINE=docker" >&2
      return 1
      ;;
  esac
}
