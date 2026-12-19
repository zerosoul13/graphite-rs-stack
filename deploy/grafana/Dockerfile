FROM docker.io/grafana/grafana:13.3.3

USER root

# Pin the ClickHouse datasource plugin to a version compatible with
# Grafana >= 11.6 (this image pins 13.3.3). Installing at build time avoids a
# runtime plugin download on every container start. Keep this version in sync
# with scripts/clickhouse_dashboard_smoke.py and the dashboard target metadata.
ARG CLICKHOUSE_PLUGIN_VERSION=4.26.0

# Install outside /var/lib/grafana so the optional persistent grafana-data
# volume cannot hide the plugin on existing volumes.
RUN mkdir -p /usr/share/grafana/plugins \
 && grafana cli --pluginsDir /usr/share/grafana/plugins plugins install \
      grafana-clickhouse-datasource "${CLICKHOUSE_PLUGIN_VERSION}" \
 && test -f /usr/share/grafana/plugins/grafana-clickhouse-datasource/plugin.json \
 && grep -q "\"version\": \"${CLICKHOUSE_PLUGIN_VERSION}\"" \
      /usr/share/grafana/plugins/grafana-clickhouse-datasource/plugin.json \
 && chmod -R a+rX /usr/share/grafana/plugins

ENV GF_PATHS_PLUGINS=/usr/share/grafana/plugins

USER 472
