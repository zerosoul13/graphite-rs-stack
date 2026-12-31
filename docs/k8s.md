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
  or mirror them to a registry and update the image refs. On a local Talos
  cluster, the default `make k8s-up` performs the build/push/mirror flow
  automatically (see [Local image flow on Talos](#local-image-flow-on-talos-default-make-k8s-up)).
  The `deploy/k8s/overlays/local` overlay instead references the GHCR images
  (`ghcr.io/zerosoul13/*`) updated by G3.
- A Talos cluster supports either the default local-registry image flow or the
  GHCR-backed `deploy/k8s/overlays/local` overlay (`--talos` / Argo CD); see
  [Talos deployment path](#talos-deployment-path-supported).
- The cluster's default StorageClass is used by the optional persistence
  overlay (no `storageClassName` is hardcoded). The supported Talos path uses
  only `emptyDir` and needs no StorageClass.

## Commands

```bash
make k8s-render                         # print the base manifests; no cluster mutation
make k8s-secrets                        # create/check local secret values (mode 0600)
make k8s-observability-secret           # mirror ClickHouse Grafana password into monitoring/clickhouse-grafana
make k8s-up                             # create namespace + Secret, apply, wait for rollout
make k8s-up K8S_ARGS="--persist"        # add PVCs for persistent state
make k8s-up K8S_ARGS="--nodeport"       # expose NodePort Services
make k8s-up K8S_ARGS="--persist --nodeport"
make k8s-up K8S_ARGS="--talos"          # Talos: apply deploy/k8s/overlays/local (GHCR images)
make k8s-status
make k8s-port-forward                   # localhost forwards for UI/API/ingest/Prometheus/ClickHouse
make k8s-down                           # delete the applied Kustomize resources
make k8s-down K8S_ARGS="--persist"      # same; PVCs are deleted with the namespace
make k8s-down K8S_ARGS="--talos"        # Talos: delete the same overlay
```

The scripts are also callable directly:

```bash
./scripts/k8s.sh render [--persist] [--nodeport] [--talos]
./scripts/k8s.sh up [--persist] [--nodeport] [--talos] [--no-wait] [--timeout 300s]
./scripts/k8s.sh down [--persist] [--nodeport] [--talos]
./scripts/k8s.sh secrets
./scripts/k8s.sh observability-secret
./scripts/k8s.sh status
./scripts/k8s.sh port-forward
```

Set `KUBECTL` if `kubectl` is not on `PATH`. `K8S_SECRETS_FILE` overrides the
local secrets file path. `MONITORING_NAMESPACE` overrides the target namespace
for `observability-secret` (default `monitoring`). `K8S_SKIP_PREFLIGHT=1`
skips the cluster node-readiness check before `up`.

## Local image flow on Talos (default `make k8s-up`)

On a local Talos cluster the default `make k8s-up`/`./scripts/k8s.sh up`
prepares the standalone base's `localhost/brownfield/*:local` images without
manual steps:

1. Builds the six local images with `scripts/build_local_images.py` using
   `K8S_IMAGE_ENGINE` (falling back to `CONTAINER_ENGINE`, then `docker` or
   `podman`).
2. Starts or reuses a local Docker registry container named
   `graphite-rs-stack-registry` (`K8S_REGISTRY_CONTAINER`), image
   `docker.io/library/registry:2` (`K8S_REGISTRY_IMAGE`), published on
   `0.0.0.0:<port>` (prefers port 5000, otherwise an ephemeral port;
   `K8S_REGISTRY_PORT` overrides). The registry runtime uses
   `K8S_REGISTRY_ENGINE` (falling back to `DOCKER`, then `docker`).
3. Tags and pushes each image to
   `localhost:<port>/brownfield/<name>:local`; the registry holds them under
   `brownfield/<name>`.
4. Resolves the host gateway of the Talos Docker network by inspecting the
   Talos node containers with Docker (for example `10.5.0.1`), or uses
   `K8S_REGISTRY_HOST` when explicitly set.
5. Patches every Talos node's machine configuration with
   `talosctl --nodes <InternalIP> patch machineconfig --mode=no-reboot` to add
   `machine.registries.mirrors.localhost.endpoints:
   ["http://<gateway>:<port>"]`. The mirror is applied immediately by the Talos
   CRI registry controller; the patch is skipped when the endpoint is already
   present, so reruns are idempotent. `TALOSCTL`, `TALOS_CONTEXT`, and
   `TALOS_ENDPOINTS` select the CLI/config/endpoints.
6. Applies the standalone base manifests with their existing
   `localhost/brownfield/*:local` image names and `imagePullPolicy: IfNotPresent`,
   restarts any Deployments whose pods are already stuck in
   `ImagePullBackOff`/`ErrImagePull` from an earlier failed run, then waits for
   the eight rollouts (with pods/events diagnostics on failure).

The flow activates automatically when the cluster looks like Talos (a node name
or `status.nodeInfo.osImage` contains `talos`); force or disable detection with
`K8S_LOCAL_IMAGE_FLOW=1`/`0`. `K8S_SKIP_IMAGE_BUILD=1` reuses existing local
images, and `K8S_SKIP_IMAGE_PUSH=1` skips tag/push. Failures stop before
manifests are applied with the failed command and remediation; rollout failures
still print `kubectl get pods -o wide` and recent events.

## Talos deployment path (supported)

Talos nodes cannot pull `localhost/brownfield/*:local` from the host directly.
Two direct paths work: the default local-registry flow above (all eight base
workloads with locally built images) and the GHCR overlay below (six stack
workloads with platform Prometheus/Grafana):

- **GHCR image requirements (`--talos` / Argo CD):** the six stack images come
  from public GHCR (`ghcr.io/zerosoul13/*` at the digests in
  `deploy/k8s/overlays/local/images.env`) and ClickHouse pulls
  `docker.io/clickhouse/clickhouse-server:26.3.78.119`. Nodes need outbound
  access to `ghcr.io` and `docker.io`; no `make build` or node image loading is
  required.
- **Storage requirements:** `emptyDir` only. No StorageClass or PVC is required
  or created. ClickHouse and all other state are ephemeral and lost when a pod
  is replaced (matching the local demo cluster limits). `--persist` uses the
  standalone base overlay, which needs a default StorageClass and locally
  loaded images; it is rejected when combined with `--talos`.
- **Workloads:** six stack workloads (ClickHouse StatefulSet plus ingest,
  carbon-relay, graphite-api, graphite-web, graphite-web-exporter Deployments).
  Platform Prometheus/Grafana in `monitoring` are owned by
  `talos-observability-stack`.
- **PodSecurity:** every workload is restricted-PodSecurity compliant — pod-level
  `runAsNonRoot: true`, explicit non-root `runAsUser`/`runAsGroup`/`fsGroup`
  matching the image user (101 ClickHouse, 10001 stack Rust/graphite-web, 65534
  exporter/Prometheus, 472 Grafana), `seccompProfile: RuntimeDefault`, and
  container-level `allowPrivilegeEscalation: false` with
  `capabilities.drop: [ALL]`. The namespace manifest does not set PSA labels;
  Talos's default `restricted` warnings are clear and the workloads also pass
  if the namespace enforces `restricted`.
- **Node sizing:** each local Talos Docker node needs at least 8 GiB RAM and
  4 CPUs. Talos reads the WSL host's memory and advertises it to Kubernetes
  (~29 GiB), while Docker caps each node container; with the old 2 GiB container
  defaults the scheduler oversubscribed the single untainted worker (26 pods,
  including ClickHouse's 2Gi limit, platform monitoring, Argo CD, and
  kube-system), probes timed out cluster-wide, and ClickHouse never finished
  starting. `talos-observability-stack` defaults to
  `--memory 8192 --memory-workers 8192 --cpus 4 --cpus-workers 4`
  (`TALOS_MEMORY`, `TALOS_MEMORY_WORKERS`, `TALOS_CPUS`,
  `TALOS_CPUS_WORKERS` override them). An existing smaller cluster must be
  recreated (`make destroy-infra && make deploy-infra`) because sizing is fixed
  at creation.
- **Deploy options:**
  1. **Argo CD GitOps (recommended):** from `talos-observability-stack`, run
     `make bootstrap`, pre-create `graphite-secrets` in `graphite` (and
     optionally `monitoring/clickhouse-grafana` via
     `make k8s-observability-secret`), then `make gitops-bootstrap`. The
     `graphite-stack` Application syncs `deploy/k8s/overlays/local`. Create the
     Secret before the first sync: `graphite-stack` does not create it, and
     pods stay in `CreateContainerConfigError` until it exists.
  2. **Direct apply of the same overlay:** from `graphite-rs-stack`, run
     `make k8s-up K8S_ARGS="--talos"`, then `make k8s-status`; tear down with
     `make k8s-down K8S_ARGS="--talos"`. This path creates the namespace and
     `graphite-secrets` before applying manifests.
- **Recreating the cluster wipes everything:** from `talos-observability-stack`,
  `make destroy-infra && make deploy-infra` destroys the cluster (observability
  stack, Argo CD, Graphite stack, and all `emptyDir` data) and creates only an
  empty cluster. After it, bring the platform observability layer back with
  `make bootstrap` (reuses the healthy cluster and deploys
  Prometheus/Loki/Grafana/Alloy) or `make deploy-observability`, then deploy the
  Graphite stack with `make k8s-up K8S_ARGS="--talos"` (or re-run
  `make gitops-bootstrap` and pre-create `graphite-secrets`). The Argo CD
  `graphite-stack` Application tracks `main`, so a manifest fix that exists only
  on a branch is not deployed until it is merged; verify `main` contains the
  current manifests or use the direct `--talos` path from the branch.
- **Startup order and dependencies:** wait for `clickhouse-0` to become Ready
  before expecting the surrounding services. `ingest` retries until ClickHouse
  accepts connections, `carbon-relay` and `graphite-api` fail startup/readiness
  probes while ClickHouse is unavailable, and `graphite-web-exporter` reports
  502 until `graphite-web` is up. These clear once ClickHouse is Ready.
  `graphite-web` mounts a dedicated `emptyDir` at
  `/var/lib/graphite/log/webapp` for its log directory (the base data volume
  would otherwise shadow the image's pre-created directory).

Before applying, `up` checks for cluster nodes in `Ready != True` and fails
fast with remediation instead of waiting for a rollout timeout. It also warns
about pods still `Terminating` in `graphite`. If a rollout still fails, it
prints `kubectl get pods -o wide` and the latest namespace events.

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

## Troubleshooting

### `kubectl` times out (`dial tcp 10.5.0.2:6443: i/o timeout`): Kubernetes API unreachable

If `kubectl get pods`/`kubectl get nodes` (and therefore `make k8s-up`) fails
with an i/o timeout to the control-plane IP after recreating the local Talos
cluster, the cluster's Kubernetes API is not reachable from the host — no
Graphite stack is deployed yet and queries cannot answer. `talosctl kubeconfig`
writes the control-plane Docker bridge IP (`https://10.5.0.2:6443`) as the
server; on WSL2 with Docker Desktop that bridge IP may not be routable from the
WSL distro even when the cluster is healthy. Confirm the containers are up and
which endpoints exist:

```bash
docker ps -a --filter name=talos-local
docker port talos-local-controlplane-1 6443/tcp
docker inspect --format '{{.Name}} memory={{.HostConfig.Memory}} nanocpus={{.HostConfig.NanoCpus}}' \
  talos-local-controlplane-1 talos-local-worker-1
docker stats --no-stream talos-local-controlplane-1 talos-local-worker-1
kubectl config current-context
kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}{"\n"}'
```

Then, in `talos-observability-stack` on a revision with the endpoint-validation
fix, re-export kubeconfig:

```bash
make kubeconfig
kubectl get nodes -o wide
```

`make kubeconfig` verifies the API with `/readyz`; if the configured node IP is
unreachable it switches the kubeconfig cluster server to the Docker-published
localhost port (`https://127.0.0.1:<mapped-6443>`) and exits non-zero with
`docker ps`, container-resource, and `talosctl health` diagnostics if neither
endpoint answers. `make k8s-up` now also fails fast with these hints when
`kubectl get nodes` cannot reach the API.

If the containers are missing/stopped, or `make deploy-infra` did not reach
`Talos Cluster Ready!`, check the host memory/CPU available to Docker/WSL2
(each node requests 8192 MiB / 4 CPUs by default; lower `TALOS_MEMORY` /
`TALOS_CPUS` or raise `.wslconfig` limits) and recreate with
`make destroy-infra && make deploy-infra`. Remember `make destroy-infra` wipes
both stacks and all ClickHouse data; after the API is reachable again, redeploy
`make bootstrap` (platform observability) and `make k8s-up K8S_ARGS="--talos"`
(Graphite stack).

### Rollout times out; replacements Pending and old pods Terminating

Check cluster node health first:

```bash
kubectl get nodes -o wide
kubectl get pods -n graphite -o wide
kubectl get events -n graphite --sort-by=.lastTimestamp | tail -40
kubectl -n graphite describe pod <pending-or-terminating-pod>
kubectl get namespace graphite --show-labels
```

A node that is not `Ready` gets the `node.kubernetes.io/not-ready:NoSchedule`
taint, so replacement pods stay `Pending`, while old pods on that node stay
`Terminating` because the node cannot confirm deletion. A StatefulSet such as
`clickhouse` does not create a new pod while its old pod object is still
Terminating, so `rollout status statefulset/clickhouse` times out even though no
new ClickHouse pod is listed. `scripts/k8s.py up` now fails fast with this
diagnosis when a node is not `Ready` (bypass with `K8S_SKIP_PREFLIGHT=1`) and
prints pods/events when any rollout fails.

For the local Talos Docker cluster, inspect the node containers
(`docker ps -a --filter name=talos-local`) and check why a worker is NotReady
with `talosctl -n <worker-ip> health`, `talosctl -n <worker-ip> logs kubelet`,
and `talosctl -n <worker-ip> dmesg`. Restart/recreate the cluster from
`talos-observability-stack` (`make deploy-infra`, or `make destroy-infra` then
`make deploy-infra` / `make bootstrap`), then re-export kubeconfig
(`make kubeconfig`, which validates API reachability and falls back to the
Docker-published localhost port) before re-running
`make k8s-up K8S_ARGS="--talos"`.
If the node is `Ready` and a pod is still stuck Terminating, inspect its
finalizers/events with `kubectl -n graphite describe pod <name>`; only delete it
with `--force --grace-period=0` after confirming the old pod/container is gone,
because a forced delete of a live pod can cause duplicate instances.

### Pods restart with probe timeouts; ClickHouse never becomes Ready

Symptoms: `context deadline exceeded` readiness/liveness probes across many
pods (including `monitoring`, `argocd`, and `kube-system`), `exit 143` restarts,
and `clickhouse-0` `Running` but `0/1` for many minutes while still in its
init script. This is node memory/CPU starvation, not a workload bug: the local
Talos node containers are too small. Check the container limits:

```bash
docker inspect --format '{{.Name}} memory={{.HostConfig.Memory}} nanocpus={{.HostConfig.NanoCpus}}' \
  talos-local-controlplane-1 talos-local-worker-1
docker stats --no-stream talos-local-worker-1
kubectl get nodes -o wide
```

`deploy-talos-native.sh` in `talos-observability-stack` previously used
`talosctl` defaults (`--memory 2048 --memory-workers 2048 --cpus 2.0`), while
Kubernetes advertises the WSL host's memory (~29 GiB), so the scheduler packed
the whole platform and stack onto the single untainted worker. Recreate the
cluster with the current defaults (`--memory 8192 --memory-workers 8192 --cpus
4 --cpus-workers 4`, overridable via `TALOS_MEMORY`, `TALOS_MEMORY_WORKERS`,
`TALOS_CPUS`, `TALOS_CPUS_WORKERS`) and make sure Docker/WSL2 has enough
memory/CPU for both nodes:

```bash
# in talos-observability-stack
make destroy-infra && make deploy-infra
make kubeconfig
kubectl get nodes -o wide
```

If `kubectl get nodes` times out on `10.5.0.2:6443`, see
[`kubectl` times out (`dial tcp 10.5.0.2:6443: i/o timeout`)](#kubectl-times-out-dial-tcp-105026443-io-timeout-kubernetes-api-unreachable):
`make kubeconfig` validates reachability and falls back to the Docker-published
`127.0.0.1:<mapped-6443>` endpoint.

Then bring the platform observability layer back with `make bootstrap`
(reuses the healthy cluster) or `make deploy-observability`, and re-run
`make k8s-up K8S_ARGS="--talos"` from `graphite-rs-stack`.

### Recreated cluster: queries return empty results or nothing answers

`make destroy-infra` deletes the whole cluster, including the platform
observability stack (Prometheus/Loki/Grafana/Alloy), Argo CD, the Graphite
stack, and all ClickHouse data (`emptyDir`). `make deploy-infra` creates only a
bare cluster; it does not redeploy either stack. If queries or Grafana
dashboards do not answer after recreating the cluster, check what is deployed:

```bash
kubectl get nodes -o wide
kubectl get pods -A -o wide
```

Then redeploy both layers:

```bash
# in talos-observability-stack (reuses the existing healthy cluster)
make bootstrap                 # or: make deploy-observability

# in graphite-rs-stack (branch with the current manifests)
make k8s-up K8S_ARGS="--talos"
make k8s-status
```

A fresh ClickHouse has no rows, so the seeded `golden.*` metrics used by the
Grafana dashboards stay empty until data is ingested. With
`make k8s-port-forward` running in another terminal, verify the query path:

```bash
curl -fsS http://127.0.0.1:8123/ping
curl -fsS http://127.0.0.1:8080/readyz
curl -fsS 'http://127.0.0.1:8000/metrics/find?format=json&query=*'
printf 'k8s.smoke 1 %s\n' "$(date +%s)" | nc 127.0.0.1 2003
curl -fsS 'http://127.0.0.1:8080/render?target=k8s.smoke&format=json&from=-5min'
```

To repopulate the Grafana golden fixtures through the same port-forwards:

```bash
export CLICKHOUSE_PASSWORD="$(sed -n 's/^CLICKHOUSE_PASSWORD=//p' deploy/k8s/.local-secrets.env)"
python3 scripts/seed.py
```

If `make k8s-up` has not been run (or the Argo CD `graphite-stack` Application
is not installed), no Graphite pods exist and every Graphite query fails. On
the Argo CD path, confirm the Application is `Synced`/`Healthy` and remember it
tracks `main`, not an unmerged branch.

### `graphite-web` CrashLoopBackOff: `No such file or directory: '/var/lib/graphite/log/webapp/info.log'`

The base data `emptyDir` mounted at `/var/lib/graphite` hid the log directory
baked into the image, so Django/gunicorn could not open
`/var/lib/graphite/log/webapp/info.log` and CrashLooped independently of
ClickHouse. The manifest now mounts a separate `emptyDir` at
`/var/lib/graphite/log/webapp` (in both the base and the `--persist` overlay).
Confirm the pod shows that mount:

```bash
kubectl -n graphite get deployment graphite-web -o jsonpath='{range .spec.template.spec.volumes[*]}{.name}{"\n"}{end}'
kubectl -n graphite describe pod -l app.kubernetes.io/name=graphite-web
```

### Pods `CreateContainerConfigError`: `secret "graphite-secrets" not found`

On a fresh cluster, Argo CD syncs `deploy/k8s/overlays/local` without creating
the Secret. Pre-create `graphite-secrets` in namespace `graphite` before the
first sync (see [Secrets and ConfigMaps](#secrets-and-configmaps) and the
Bootstrap section of [`docs/deploy/talos-gitops.md`](deploy/talos-gitops.md)).
The direct `make k8s-up K8S_ARGS="--talos"` path creates it automatically.

### `ImagePullBackOff` on Talos nodes (`localhost/brownfield/*:local`)

Talos nodes cannot see images in the host Docker daemon. The default
`make k8s-up` now builds the images, pushes them to the local registry container
`graphite-rs-stack-registry`, and patches each node's `localhost` registry
mirror; check the registry, mirror config, and logs:

```bash
docker ps --filter name=graphite-rs-stack-registry
docker port graphite-rs-stack-registry 5000/tcp
docker logs --tail 50 graphite-rs-stack-registry
talosctl -n <worker-internal-ip> get machineconfig -o yaml
kubectl -n graphite describe pod <pod-in-backoff>
```

Common causes and fixes:

- `K8S_REGISTRY_HOST`/detected gateway is not reachable from the Talos nodes:
  set `K8S_REGISTRY_HOST` to the Talos Docker network gateway (usually
  `10.5.0.1`) or the host IP reachable from the nodes and rerun
  `make k8s-up`.
- The registry container was created with a non-wildcard bind: remove it with
  `docker rm -f graphite-rs-stack-registry` and rerun `make k8s-up`.
- The Talos mirror was not applied (`talosctl config info` shows the wrong
  context/endpoint): set `TALOS_CONTEXT`/`TALOS_ENDPOINTS` or regenerate
  kubeconfig/talosconfig, then rerun.
- If `talosctl`/Docker is unavailable, use the GHCR overlay
  (`make k8s-up K8S_ARGS="--talos"` or Argo CD
  `deploy/k8s/overlays/local`) instead of the base.

### PVCs stay Pending with `--persist`

The persistence overlay relies on the cluster's default StorageClass. A local
Talos cluster has no storage provisioner by default; either install a default
StorageClass or use the supported ephemeral Talos path (`--talos` / Argo CD).
