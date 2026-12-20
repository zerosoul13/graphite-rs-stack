#!/usr/bin/env bash
# Create or update the least-privilege read-only Grafana ClickHouse user.
#
# Kubernetes copy of deploy/clickhouse/init/002-grafana-user.sh. The official
# ClickHouse image entrypoint runs every file in /docker-entrypoint-initdb.d on
# each start because CLICKHOUSE_ALWAYS_RUN_INITDB_SCRIPTS=1, so this script is
# idempotent and also applies the user to existing persistent volumes without
# recreating data. Unlike the Compose copy it has no demo password fallbacks:
# the Kubernetes StatefulSet always supplies both passwords from graphite-secrets.
set -euo pipefail

GRAFANA_USER="${CLICKHOUSE_GRAFANA_USER:-grafana}"
GRAFANA_PASSWORD="${CLICKHOUSE_GRAFANA_PASSWORD:?CLICKHOUSE_GRAFANA_PASSWORD must be set}"
ADMIN_USER="${CLICKHOUSE_USER:-brownfield}"
ADMIN_PASSWORD="${CLICKHOUSE_PASSWORD:?CLICKHOUSE_PASSWORD must be set}"

if [[ ! "$GRAFANA_USER" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]; then
  echo "error: CLICKHOUSE_GRAFANA_USER must be a simple SQL identifier, got: $GRAFANA_USER" >&2
  exit 1
fi
if [[ -z "$GRAFANA_PASSWORD" ]]; then
  echo "error: CLICKHOUSE_GRAFANA_PASSWORD must not be empty" >&2
  exit 1
fi

# ClickHouse string literals accept backslash escapes for \\ and \'.
ESCAPED_PASSWORD="${GRAFANA_PASSWORD//\\/\\\\}"
ESCAPED_PASSWORD="${ESCAPED_PASSWORD//\'/\\\'}"

clickhouse-client \
  --host 127.0.0.1 \
  --user "$ADMIN_USER" \
  --password "$ADMIN_PASSWORD" \
  --multiquery <<SQL
CREATE USER IF NOT EXISTS \`${GRAFANA_USER}\` IDENTIFIED WITH sha256_password BY '${ESCAPED_PASSWORD}';
ALTER USER \`${GRAFANA_USER}\` IDENTIFIED WITH sha256_password BY '${ESCAPED_PASSWORD}';
GRANT SELECT ON graphite.* TO \`${GRAFANA_USER}\`;
GRANT SELECT ON system.parts TO \`${GRAFANA_USER}\`;
GRANT SELECT ON system.tables TO \`${GRAFANA_USER}\`;
SQL
