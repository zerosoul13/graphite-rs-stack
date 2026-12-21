# Kubernetes / GitOps deployment (opt-in)

This repository stays **Compose-first**: `make up` / `make demo` (Podman/Docker
Compose) is the default deployment and is unchanged. The Kubernetes + Argo CD
path described here is an additional, opt-in deployment option for the local
Talos demo cluster. Metrics stay Prometheus-only (no Mimir).

## Where the App-of-Apps points

The Argo CD installation, root app-of-apps, AppProjects, bootstrap script, and
auto-sync proof live in `zerosoul13/talos-observability-stack`:
[`infrastructure/gitops/`](https://github.com/zerosoul13/talos-observability-stack/tree/main/infrastructure/gitops)
and [`docs/GITOPS.md`](https://github.com/zerosoul13/talos-observability-stack/blob/main/docs/GITOPS.md).

The `graphite-stack` child Application contract (BRO-194 / G2, coordinated with
G3/G4):

| Field | Value |
| --- | --- |
| Application | `graphite-stack` (namespace `argocd`) |
| AppProject | `graphite` (source repo restricted to `zerosoul13/graphite-rs-stack`, destination restricted to namespace `graphite`) |
| Repository | `https://github.com/zerosoul13/graphite-rs-stack.git` |
| Revision | `main` |
| Path | `deploy/k8s/overlays/local` (G4 GitOps overlay over `deploy/k8s/base`) |
| Destination namespace | `graphite` (`CreateNamespace=true`) |
| Sync policy | automated sync, `prune: true`, `selfHeal: true` |
| Sync wave | `1` (after the platform observability Application at wave `0`) |

Kubernetes packaging for all eight stack services (clickhouse, ingest,
carbon-relay, graphite-api, graphite-web, graphite-web-exporter, prometheus,
grafana) is owned by G4 (BRO-196) under `deploy/k8s/base/` and assembled by
`deploy/kustomization.yaml` for standalone use; optional persistence/NodePort
overlays live in `k8s/overlays/` (see [k8s.md](k8s.md)). The Argo CD overlay
`deploy/k8s/overlays/local` keeps the six stack workloads, removes stack-local
Prometheus/Grafana so the platform observability layer (G5) is the single
layer, and injects G3 image digests from `deploy/k8s/overlays/local/images.env`
via ConfigMap `gitops-images` + Kustomize replacements. Image build/push CI
and digest propagation (G3 / BRO-195) commit updated digests to `images.env`
on `main`; Argo CD's automated sync picks them up.

G4's manifests reference a `graphite-secrets` Secret in namespace
`graphite` (`secretKeyRef`); Argo CD does not create it. Pre-create it using
the stack's local secrets flow (see [k8s.md](k8s.md)) before expecting the
Graphite pods to become Ready. The platform Grafana ClickHouse panels also
use `monitoring/clickhouse-grafana` (G4 `make k8s-observability-secret`).

> **Status:** live sync of the Graphite Application depends on G4's
> `deploy/k8s/overlays/local` overlay and the `graphite-secrets` Secret. Until those exist on `main`
> and in the cluster, the `graphite-stack` Application reports out-of-sync or
> degraded pods; the platform Application and the auto-sync proof in
> `talos-observability-stack` do not depend on it.

## Prerequisites and bootstrap

On the host with Docker, `talosctl`, `kubectl`, `helm`, `jq`, and git access:

```bash
# 1. Existing default Talos stack (talos-observability-stack checkout)
make bootstrap
make verify

# 2. Opt-in Argo CD + app-of-apps
make gitops-bootstrap
make gitops-verify
```

The optional GitOps path does not modify this repository's Compose files,
images, or `make demo`/`make verify` gates.

## Argo CD port-forward access

```bash
kubectl -n argocd port-forward svc/argocd-server 8080:80
# http://localhost:8080, username admin
kubectl -n argocd get secret argocd-initial-admin-secret \
  -o jsonpath='{.data.password}' | base64 -d; echo
```

Check the Graphite Application:

```bash
kubectl -n argocd get application graphite-stack -o wide
kubectl -n argocd get application graphite-stack \
  -o jsonpath='{.status.sync.status} {.status.health.status}{"\n"}'
kubectl -n graphite get all
```

Once the stack Services are up, port-forward them from the `graphite`
namespace as needed, for example:

```bash
kubectl -n monitoring port-forward svc/grafana 3000:3000
kubectl -n monitoring port-forward svc/prometheus 9090:9090
```

(Service names/ports follow the G4 Kubernetes packaging; the in-cluster
observability layer is the Talos platform Prometheus/Grafana per G5.)

## Acceptance proof

The auto-sync proof lives in `talos-observability-stack` and intentionally
commits and reverts a marker commit on `main`:

```bash
./scripts/prove-gitops-sync.sh --check-self-heal
```

It prints `AUTO-SYNC PROVEN`, `SELF-HEAL PROVEN`, and `REVERT SYNC PROVEN` lines
with elapsed seconds and commit SHAs. Capture the exact output for sign-off.

## What is proven vs unproven

- **Implemented:** GitOps contract and Application definition in the Talos
  app-of-apps; docs on both sides.
- **Unproven in the agent sandbox:** live cluster install, Argo CD sync of this
  stack, and the end-to-end digest-update auto-sync proof require host/cluster
  execution (Docker + `talosctl` + `kubectl`) and depend on G3/G4 landing
  `deploy/` and the pre-created `graphite-secrets` Secret. No drop-in/proof-capability statuses change.
