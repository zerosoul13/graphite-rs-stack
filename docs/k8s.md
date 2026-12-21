# Opt-in Kubernetes packaging (BRO-196)

The Podman/Docker Compose path stays the default and is unchanged. Kubernetes
packaging is an opt-in deployment option for all eight stack services:

- `clickhouse` (StatefulSet)
- `ingest`
- `carbon-relay`
- `graphite-api`
- `graphite-web`
- `graphite-web-exporter`
- `prometheus`
- `grafana`

The manifests live in `deploy/k8s/base/`, included by the root
`deploy/kustomization.yaml`. The root generates the Prometheus/Grafana
ConfigMaps directly from the existing `deploy/` files; the base kustomization
generates the stack ConfigMaps from copies under `deploy/k8s/base/config/`
(Kustomize restricts generator file paths to the kustomization root, and
`tests/test_k8s_packaging.py` fails if a copy drifts from its canonical
`deploy/` file; the k8s `002-grafana-user.sh` copy is intentionally the one
exception — it requires `CLICKHOUSE_PASSWORD` and
`CLICKHOUSE_GRAFANA_PASSWORD` from `graphite-secrets` and has no demo fallback).
The namespace is `graphite` (matching
the G2 Argo CD Application, G3 digest values, and G5 platform observability
contract). Optional persistence and NodePort overlays live in `k8s/overlays/`.

The standalone base deploys all eight services. For the Talos + Argo CD GitOps
path, `deploy/k8s/overlays/local` wraps the base and keeps only the six stack
workloads (ClickHouse, ingest, carbon-relay, graphite-api, graphite-web,
graphite-web-exporter): Prometheus and Grafana are owned by the platform
observability layer in `monitoring` (G5), so the local overlay removes the
stack-local Prometheus/Grafana workloads by design. It also maps the local image
names to the public GHCR repositories whose digests G3 publishes.

## Prerequisites

- `kubectl` with Kustomize support and a reachable Kubernetes cluster.
- For the standalone base/overlays, the six locally built images
  (`localhost/brownfield/*:local`) must be present in the cluster's container
  runtime. `make build` builds them with the Compose engine; load them into
  clusters such as kind or k3s with the cluster's normal image-loading command,
  or mirror them to a registry and update the image refs. The
  `deploy/k8s/overlays/local` overlay instead references the GHCR images
  (`ghcr.io/zerosoul13/*`) updated by G3.
- The cluster's default StorageClass is used by the optional persistence
  overlay (no `storageClassName` is hardcoded).

## Commands

```bash
make k8s-render                         # print the base manifests; no cluster mutation
make k8s-secrets                        # create/check local secret values (mode 0600)
make k8s-observability-secret           # mirror ClickHouse Grafana password into monitoring/clickhouse-grafana
make k8s-up                             # create namespace + Secret, apply, wait for rollout
make k8s-up K8S_ARGS="--persist"        # add PVCs for persistent state
make k8s-up K8S_ARGS="--nodeport"       # expose NodePort Services
make k8s-up K8S_ARGS="--persist --nodeport"
make k8s-status
make k8s-port-forward                   # localhost forwards for UI/API/ingest/Prometheus/ClickHouse
make k8s-down                           # delete the applied Kustomize resources
make k8s-down K8S_ARGS="--persist"      # same; PVCs are deleted with the namespace
```

The scripts are also callable directly:

```bash
./scripts/k8s.sh render [--persist] [--nodeport]
./scripts/k8s.sh up [--persist] [--nodeport] [--no-wait] [--timeout 300s]
./scripts/k8s.sh down [--persist] [--nodeport]
./scripts/k8s.sh secrets
./scripts/k8s.sh observability-secret
./scripts/k8s.sh status
./scripts/k8s.sh port-forward
```

Set `KUBECTL` if `kubectl` is not on `PATH`. `K8S_SECRETS_FILE` overrides the
local secrets file path. `MONITORING_NAMESPACE` overrides the target namespace
for `observability-secret` (default `monitoring`).

## Secrets and ConfigMaps

No plaintext Secret is committed. `scripts/k8s.sh up` creates the namespace and
applies a Secret named `graphite-secrets` in namespace `graphite`
from local values:

- Default local file: `deploy/k8s/.local-secrets.env` (mode `0600`, ignored by
  git; override with `K8S_SECRETS_FILE`).
- On first use, usernames default to the stack defaults and passwords plus
  `GRAPHITE_SECRET_KEY` are generated with `secrets.token_hex(24)`.
- Supply explicit local values through environment variables named after the
  keys (`CLICKHOUSE_USER`, `CLICKHOUSE_PASSWORD`, `CLICKHOUSE_GRAFANA_USER`,
  `CLICKHOUSE_GRAFANA_PASSWORD`, `GRAFANA_ADMIN_USER`,
  `GRAFANA_ADMIN_PASSWORD`, `GRAPHITE_SECRET_KEY`) or edit the local file.
- The values are never printed. The rendered manifests reference the Secret by
  key via `secretKeyRef`.

For an Argo CD GitOps path, pre-create the same `graphite-secrets` Secret in
`graphite` from your secret manager before syncing; the rendered
manifests do not depend on the local file at render time.

The ClickHouse init ConfigMap also creates the read-only `grafana` ClickHouse
user (`CLICKHOUSE_GRAFANA_USER`, default `grafana`) with
`CLICKHOUSE_GRAFANA_PASSWORD`. The G5 platform Grafana in `monitoring` reads
that password from Secret `clickhouse-grafana` key `password` in namespace
`monitoring` and uses datasource host `clickhouse.graphite.svc.cluster.local:8123`.
After the monitoring namespace exists, mirror the local password without
printing it with `make k8s-observability-secret` (or
`./scripts/k8s.sh observability-secret`), which creates/updates
`monitoring/clickhouse-grafana` from `CLICKHOUSE_GRAFANA_PASSWORD`. Keep
`CLICKHOUSE_GRAFANA_USER=grafana` to match the platform Grafana configuration.

ConfigMaps are generated at Kustomize build time from the Compose config files:

- `clickhouse-init`: `deploy/clickhouse/init/001-schema.sql`, `002-grafana-user.sh` (copied under `deploy/k8s/base/config/`)
- `clickhouse-config`: `deploy/clickhouse/config.d/*.xml` (copied under `deploy/k8s/base/config/`)
- `go-carbon-config`: `deploy/go-carbon/go-carbon.conf`, `storage-schemas.conf`, `storage-aggregation.conf` (copied under `deploy/k8s/base/config/`)
- `carbon-relay-config`: `deploy/carbon-relay/relay.ini` (copied under `deploy/k8s/base/config/`)
- `graphite-config`: `deploy/graphite/local_settings.py`, `graphTemplates.conf`, `dashboard.conf` (copied under `deploy/k8s/base/config/`)
- `prometheus-config`: `deploy/prometheus/prometheus.yml`, `alerts.yml` (generated by root `deploy/kustomization.yaml`)
- `grafana-provisioning`: `deploy/grafana/provisioning/**` (generated by root)
- `grafana-dashboards`: `deploy/grafana/dashboards/*.json` (generated by root)

## Services, probes, and resource requests

All Services are `ClusterIP` in the base overlay. Probe endpoints reuse the
existing health endpoints:

| Service | Ports | Probes |
| --- | --- | --- |
| `clickhouse` | `8123` HTTP, `9363` metrics | readiness: `clickhouse-client ... SELECT 1`; liveness/startup: `GET /ping` |
| `ingest` | `2003` TCP/UDP, `2004` TCP pickle, `9100` metrics | readiness/startup: `/readyz`; liveness: `/metrics` |
| `carbon-relay` | `2003` TCP, `9110` metrics | readiness/startup: `/readyz`; liveness: `/health` |
| `graphite-api` | `8080` HTTP, `9112` metrics | readiness/startup: `/readyz`; liveness: `/metrics` |
| `graphite-web` | `8000` internal HTTP | readiness/startup: `/metrics/find?format=json&query=*`; liveness: `/version` |
| `graphite-web-exporter` | `8000` proxy, `9113` metrics | readiness: proxied `/version`; liveness/startup: `/healthz` |
| `prometheus` | `9090` HTTP | readiness/startup: `/-/ready`; liveness: `/-/healthy` |
| `grafana` | `3000` HTTP | readiness/liveness/startup: `/api/health` |

Each container has modest CPU/memory requests and limits. ClickHouse uses a
single-replica StatefulSet; stateful Deployments use `Recreate` so optional
ReadWriteOnce PVCs are not mounted by two pods at once.

G5 Alloy service discovery expects the exact Service names and metrics ports
above: `ingest:9100`, `carbon-relay:9110`, `graphite-api:9112`,
`graphite-web-exporter:9113`, and `clickhouse:9363`. No scrape annotations are
needed; other Service ports are allowed.

The Prometheus ConfigMap is the existing stack config. In the standalone base
the seven contract scrape jobs (`prometheus`, `carbon-relay-rs`,
`go-carbon-rs`, `graphite-api-rs`, `clickhouse`, `graphite-web`, `grafana`)
resolve inside the namespace. Grafana Alloy and Alertmanager are not part of
the eight-service G4 k8s set, so the existing `alloy` scrape job and
`alertmanager:9093` target have no backing pod in the standalone package. In
the `deploy/k8s/overlays/local` GitOps overlay the stack-local Prometheus and
Grafana workloads are removed; platform Alloy scrapes the five stack Services
above into platform Prometheus in `monitoring`, and platform Grafana renders
the stack dashboards.

## Argo CD GitOps overlay

`deploy/k8s/overlays/local` is the kustomize path consumed by the G2
`graphite-stack` Argo CD Application:

- namespace `graphite` (`CreateNamespace=true`)
- pre-created Secret `graphite-secrets` (Argo CD does not create it)
- no stack-local Prometheus, Grafana, or Alloy workloads (G5 platform owns the
  single k8s observability layer)
- `images.env` (G3 digest ledger) is loaded into ConfigMap `gitops-images`,
  and kustomize `replacements` set each stack Deployment image from its latest
  `ghcr.io/zerosoul13/*@sha256:...` value; G3's existing CI digest commits to
  `deploy/k8s/overlays/local/images.env` therefore roll pods on Argo CD sync
- G5 platform Grafana endpoints assume the `graphite` namespace:
  `http://graphite-web-exporter.graphite.svc.cluster.local:8000` and
  `clickhouse.graphite.svc.cluster.local:8123` (user `grafana`, password from
  `monitoring/clickhouse-grafana` key `password`)

## Optional persistence

`--persist` adds six PVCs and replaces the base `emptyDir` mounts:

| PVC | Size | Mount |
| --- | --- | --- |
| `clickhouse-data` | `10Gi` | `/var/lib/clickhouse` |
| `clickhouse-logs` | `1Gi` | `/var/log/clickhouse-server` |
| `carbon-relay-spool` | `1Gi` | `/var/spool/carbon-relay-ng` |
| `graphite-web-data` | `1Gi` | `/var/lib/graphite` |
| `prometheus-data` | `5Gi` | `/prometheus` |
| `grafana-data` | `2Gi` | `/var/lib/grafana` |

`ingest` keeps its `/var/lib/graphite` directory on `emptyDir`; ClickHouse is its
durable store, matching `compose.persist.yaml`.

## Port-forward and NodePort access

`make k8s-port-forward` starts localhost forwards for:

| Local port | Service |
| --- | --- |
| `3000` | `grafana` |
| `8080` | `graphite-api` |
| `8000` | `graphite-web-exporter` (proxied graphite-web) |
| `2003` TCP | `carbon-relay` (plaintext ingress, forwards to `ingest:2003`) |
| `2004` TCP | `ingest` (pickle) |
| `9090` | `prometheus` |
| `8123` | `clickhouse` |

`--nodeport` switches Services to `NodePort` with:

| Service | NodePort | Service port |
| --- | --- | --- |
| `grafana` | `30300` | `3000` |
| `graphite-api` | `30080` | `8080` |
| `graphite-web-exporter` | `30000` | `8000` |
| `carbon-relay` | `30203` | `2003` TCP |
| `ingest` | `30213` / `30204` / `30215` | `2003` TCP / `2004` TCP / `2003` UDP |
| `prometheus` | `30090` | `9090` |
| `clickhouse` | `30123` | `8123` |

## Post-deploy smoke checks

With `make k8s-port-forward` running:

```bash
curl -fsS http://127.0.0.1:8123/ping
curl -fsS http://127.0.0.1:8080/readyz
curl -fsS 'http://127.0.0.1:8000/metrics/find?format=json&query=*'
curl -fsS http://127.0.0.1:9090/-/ready
curl -fsS http://127.0.0.1:9090/api/v1/targets
```

Ingest a point and query it back:

```bash
printf 'k8s.smoke 1 %s\n' "$(date +%s)" | nc 127.0.0.1 2003
curl -fsS 'http://127.0.0.1:8080/render?target=k8s.smoke&format=json&from=-5min'
```

The Compose quickstart remains `make demo`; none of the Compose files or targets
were changed by this Kubernetes packaging.
