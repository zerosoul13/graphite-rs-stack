# Talos + ArgoCD GitOps deployment and demo runbook (opt-in)

This repository stays **Compose-first**. `make demo` / `make up` with
Podman or Docker Compose is the default deployment and is unchanged. The
**Talos Linux + ArgoCD** path below is an additional, **opt-in** option for a
local demo of a true push-to-sync loop. It is not production hardening, and it
does **not** change any drop-in or proof-capability status.

- Metrics are **Prometheus only** — no Mimir.
- In Kubernetes mode the cluster's Talos platform Prometheus/Grafana are the
  single observability layer; the stack's own Prometheus/Grafana/Alloy stay
  Compose-only.
- The local cluster is ephemeral (see
  `talos-observability-stack/docs/LOCAL_DEMO_LIMITS.md`).

## Choose an option

| Option | Default? | Command / path | Use when |
| --- | --- | --- | --- |
| Podman/Docker Compose | **Yes** | `make demo`; `compose.yaml`, `compose.persist.yaml` | Normal local demo, CI, and every existing workflow |
| Talos + ArgoCD GitOps | No (opt-in) | `talos-observability-stack`: `make bootstrap`, then `make gitops-bootstrap`; stack Application path `deploy/k8s/overlays/local` into namespace `graphite` | Demonstrating Git push → image publish → digest commit → ArgoCD sync → rolling update |
| Talos direct deploy (local images) | No (opt-in) | `graphite-rs-stack`: `make k8s-up` on a Talos cluster; builds/pushes the local images to `graphite-rs-stack-registry` and patches each node's `localhost` registry mirror before applying the base | Deploying the standalone eight-service base with locally built images on Talos |
| Talos direct deploy (GHCR) | No (opt-in) | `graphite-rs-stack`: `make k8s-up K8S_ARGS="--talos"`; applies the same `deploy/k8s/overlays/local` overlay | Deploying the GHCR-backed stack on Talos without ArgoCD |

Talos nodes cannot see images in the host Docker daemon. The default
`make k8s-up` builds the six `localhost/brownfield/*:local` images, pushes them
to a local registry container, and configures each Talos node's containerd
`localhost` mirror via `talosctl patch machineconfig`; see
[Local image flow on Talos](../k8s.md#local-image-flow-on-talos-default-make-k8s-up).
The Argo CD/GHCR path uses the pinned GHCR digests in
`deploy/k8s/overlays/local/images.env` (public `ghcr.io`, with `docker.io` for
ClickHouse). The Talos path is ephemeral `emptyDir` storage only — no
StorageClass or PVC is required or created, and `--persist` cannot be combined
with `--talos`. All workloads carry restricted-PodSecurity-compliant
securityContexts (non-root, `RuntimeDefault` seccomp, dropped capabilities, no
privilege escalation). See [`docs/k8s.md`](../k8s.md#talos-deployment-path-supported)
for the full requirements and troubleshooting.

Switching modes is a choice of workflow, not a repository setting: nothing in
`compose.yaml`, `scripts/up.sh`, `scripts/verify.sh`, or the `make demo` target
changes when you opt into Kubernetes. To return to the default path, run the
Compose commands from a clean checkout; to remove the opt-in Kubernetes layer,
use the teardown steps in `talos-observability-stack/docs/GITOPS.md`.

### How the opt-in pieces fit together

| Piece | Owner / task | Where |
| --- | --- | --- |
| Talos cluster, pinned platform images, idempotent bootstrap | G1 (BRO-193) | `talos-observability-stack` (`make bootstrap`, `make verify`) |
| Pinned ArgoCD, root app-of-apps, AppProjects, sync waves, auto-sync proof | G2 (BRO-194) | `talos-observability-stack/infrastructure/gitops/`, `scripts/bootstrap-argocd.sh`, `scripts/verify-gitops.sh`, `scripts/prove-gitops-sync.sh` |
| Image build/push CI and digest propagation to Git | G3 (BRO-195) | `graphite-rs-stack` publish workflow + digest values file `deploy/k8s/overlays/local/images.env` on `main`; G4's overlay consumes it through ConfigMap `gitops-images` + Kustomize replacements (`docs/gitops-image-publishing.md`) |
| Kubernetes manifests for the stack services | G4 (BRO-196) | `graphite-rs-stack/deploy/k8s/base/` + root `deploy/kustomization.yaml` (standalone 8 services) and opt-in GitOps overlay `deploy/k8s/overlays/local` (six stack workloads; stack-local Prometheus/Grafana removed per G5), synced by the `graphite-stack` Application into namespace `graphite` |
| Alloy operator discovery/scrape and cluster Grafana dashboards | G5 (BRO-197) | `talos-observability-stack/docs/STACK-OBSERVABILITY.md` (PR #2) + `graphite-rs-stack/deploy/grafana/dashboards/`; Alloy scrapes `graphite` services `ingest:9100`, `carbon-relay:9110`, `graphite-api:9112`, `graphite-web-exporter:9113`, `clickhouse:9363`; platform Grafana provisions `graphite-golden`, `stack-health`, `clickhouse-incoming`, `system-health`; Prometheus only |
| End-to-end demo, runbook, rollback verification | G6 (BRO-198) | this document, `scripts/gitops_demo.py`, `tests/test_gitops_demo.py` |

The GitOps contract between `talos-observability-stack` and this repository is
fixed by the `graphite` AppProject / `graphite-stack` Application:

| Field | Value |
| --- | --- |
| Application | `graphite-stack` in namespace `argocd` (project `graphite`) |
| Repository / revision | `https://github.com/zerosoul13/graphite-rs-stack.git` @ `main` |
| Path | `deploy/k8s/overlays/local` (Kustomize overlay over `deploy/k8s/base`) |
| Destination | namespace `graphite` (`CreateNamespace=true`) |
| Secret prerequisite | pre-create `graphite-secrets` in `graphite` (ArgoCD does not create it); the platform Grafana ClickHouse Incoming Data dashboard also expects optional Secret `clickhouse-grafana` (`password`) in `monitoring` |
| Sync policy | automated sync, `prune: true`, `selfHeal: true` (wave `1`) |

The platform observability Application (`platform-observability`, project
`platform`) is wave `0` and syncs `infrastructure/observability` into
`monitoring`. The full ArgoCD layout, sync-wave order, AppProject rules, and
teardown commands are in `talos-observability-stack/docs/GITOPS.md`; the G2
cross-repo status note is `docs/gitops.md` (BRO-194, PR #160). See
[`docs/k8s.md`](../k8s.md) for the standalone Kubernetes packaging, overlay
paths, and local secrets flow.

### Observability in Kubernetes mode (G5)

G5's Alloy wiring and dashboard contract is documented in
`talos-observability-stack/docs/STACK-OBSERVABILITY.md` (G5 PR #2, stacked on
the G1 bootstrap PR #1). In Kubernetes mode:

- the Alloy operator scrapes the `graphite` namespace Services by name/port
  (`ingest:9100`, `carbon-relay:9110`, `graphite-api:9112`,
  `graphite-web-exporter:9113`, `clickhouse:9363`) into cluster Prometheus
  with the contract job labels;
- platform Grafana provisions `graphite-golden`, `stack-health`,
  `clickhouse-incoming`, and `system-health`;
- the ClickHouse Incoming Data dashboard reads the optional Secret
  `clickhouse-grafana` key `password` in namespace `monitoring`. Without it
  Grafana still starts and provisions the dashboards, but ClickHouse panels
  cannot authenticate:

  ```bash
  kubectl -n monitoring create secret generic clickhouse-grafana \
    --from-literal=password="$CLICKHOUSE_GRAFANA_PASSWORD"
  # or, from the graphite-rs-stack checkout (reads local values, prints nothing):
  # make k8s-observability-secret
  ```

Host-run G5 acceptance commands, from `talos-observability-stack` after the
stack is synced (live evidence has not been run in the agent sandbox):

```bash
make verify-stack-observability
make evidence-stack-observability   # writes reports/k8s-stack-observability-evidence.json
```

`make verify-stack-observability` checks the Alloy scrape config, Prometheus
`up`/contract series, Grafana health and the four provisioned dashboard UIDs,
and that no stack-local Prometheus/Grafana/Alloy pods exist in `graphite`.
`make evidence-stack-observability` drives load and captures the dashboard
evidence JSON. Treat the wiring as live-proven only after that host evidence
exists.

## Prerequisites

On the host that will run the local demo:

- Docker (or a Docker-compatible runtime) with enough RAM/CPU for both Talos
  nodes and the platform + Graphite stacks. `talos-observability-stack` creates
  each node with 8 GiB RAM and 4 CPUs by default
  (`TALOS_MEMORY`/`TALOS_MEMORY_WORKERS`/`TALOS_CPUS`/`TALOS_CPUS_WORKERS` can
  override this); allow at least 16 GB RAM and 8 CPUs in Docker/WSL2 when
  running everything together. Nodes sized at 2 GiB cause probe timeouts
  across all pods and stall ClickHouse startup while Kubernetes advertises the
  WSL host's ~29 GiB. `talosctl`, `kubectl`, `helm`, `jq`, `git`, `python3`
  (3.9+), and `make` (optional).
- `gh` or another way to push a change to a component repository and trigger
  its publish workflow.
- Network access for the first image pulls/builds and GHCR pushes.
- Push access to the tracked branch (`main`) of `graphite-rs-stack` if you want
  the script to push the rollback commit.

> **Bootstrap order matters:** run the default `make bootstrap` first so the
> Grafana Alloy operator and its `Alloy` CRDs exist; then pre-create the
> Graphite namespace/Secret; then install ArgoCD. G4's
> `deploy/k8s/overlays/local` path is already on `main`; the `graphite-stack`
> Application becomes Healthy once the `graphite-secrets` Secret exists in
> namespace `graphite` (ArgoCD does not create it) and the images are pullable.
> G3 digest commits update `deploy/k8s/overlays/local/images.env`, which the
> overlay consumes through ConfigMap `gitops-images` + Kustomize replacements.
> The Application tracks `main`: a manifest fix that exists only on an unmerged
> branch is not synced until it is merged (verify `main` renders the expected
> manifests, or use the direct `make k8s-up K8S_ARGS="--talos"` path from the
> branch).
>
> **Recreating the cluster**: `make destroy-infra` in `talos-observability-stack`
> deletes the whole Talos cluster — platform observability, ArgoCD, the Graphite
> stack, and all `emptyDir` data. `make deploy-infra` creates only a bare
> cluster; re-run `make bootstrap` (or `make deploy-observability`), re-create
> `graphite-secrets`, and re-run `make gitops-bootstrap` to restore the GitOps
> deployment. A fresh ClickHouse has no data until metrics are ingested or the
> golden fixtures are seeded.

## Bootstrap

Prerequisite secrets are created from a `graphite-rs-stack` checkout (ArgoCD
does not create `graphite-secrets`; it is never committed or printed). This
matches the flow in [`docs/k8s.md`](../k8s.md):

```bash
cd graphite-rs-stack
./scripts/k8s.sh secrets            # writes deploy/k8s/.local-secrets.env (0600)
kubectl create namespace graphite --dry-run=client -o yaml | kubectl apply -f -
kubectl -n graphite create secret generic graphite-secrets \
  --from-env-file=deploy/k8s/.local-secrets.env \
  --dry-run=client -o yaml | kubectl apply -f -
# Optional: confirm the GitOps overlay renders locally before ArgoCD syncs it
kubectl kustomize deploy/k8s/overlays/local | grep -E 'name: gitops-images|image:'
```

Then, from a clean checkout of `zerosoul13/talos-observability-stack`:

```bash
make bootstrap            # Talos cluster + Prometheus/Loki/Grafana + Alloy
make verify
make gitops-bootstrap     # pinned ArgoCD + root app-of-apps
make gitops-verify        # ArgoCD workloads, AppProjects, root/child apps, proof ConfigMap
```

ArgoCD port-forward (local demo, plain HTTP):

```bash
kubectl -n argocd port-forward svc/argocd-server 8080:80
# http://localhost:8080, username admin
kubectl -n argocd get secret argocd-initial-admin-secret \
  -o jsonpath='{.data.password}' | base64 -d; echo
```

Platform Grafana and Prometheus port-forwards (the single observability
layer in Kubernetes mode per G5, in namespace `monitoring`; override the URLs
if your reconciled layout keeps them elsewhere):

```bash
kubectl -n monitoring port-forward svc/grafana 3000:3000 &
kubectl -n monitoring port-forward svc/prometheus 9090:9090 &
```

Optional side-by-side Compose check (the default path is untouched):

```bash
cd graphite-rs-stack
make demo COMPOSE="docker compose"   # or make demo for the Podman default
make down
```

## End-to-end demo: push → CI → digest → ArgoCD → Grafana

`scripts/gitops_demo.py` is the scripted demo and evidence collector. It uses
only the Python standard library and `kubectl` + `git`. All commands below are
run from the root of `graphite-rs-stack`.

### 1. Preflight

```bash
python3 scripts/gitops_demo.py preflight \
  --service graphite-api \
  --gitops-repo /path/to/graphite-rs-stack
```

This verifies `kubectl`/`git`, the target namespace, at least one ArgoCD
Application targeting it, and the local GitOps checkout. The namespace is
discovered from the `graphite-stack` ArgoCD Application's destination
(fallback `graphite`); override it with `--namespace`.

### 2. Capture the baseline

```bash
python3 scripts/gitops_demo.py capture \
  --service graphite-api \
  --gitops-repo /path/to/graphite-rs-stack \
  --digest-file deploy/k8s/overlays/local/images.env \
  --prometheus-url http://127.0.0.1:9090 \
  --grafana-url http://127.0.0.1:3000 \
  --grafana-dashboard graphite-golden \
  --grafana-dashboard stack-health \
  --grafana-dashboard clickhouse-incoming \
  --grafana-dashboard system-health \
  --output reports/gitops/before.json
```

Before/after evidence records:

- ArgoCD app sync/health/revision for Applications targeting namespace
  `graphite` (the root proof marker is covered by G2's
  `scripts/prove-gitops-sync.sh`);
- Deployment/StatefulSet rollout completeness and every pod container's
  immutable `imageID` digest;
- the latest commit touching the GitOps digest file;
- Prometheus `up` query results (plus any `--prometheus-query` you add);
- Grafana dashboard presence for the configured dashboard UIDs (defaults:
  `graphite-golden`, `stack-health`, `clickhouse-incoming`, `system-health`,
  matching G5's provisioned platform dashboards).

### 3. Push the change and let CI publish the new digest

Make a benign change in a component repository and push/merge it to the branch
that triggers its G3 publish workflow. The workflow builds and pushes the image
to GHCR under `zerosoul13`, then commits the new digest to the GitOps values
file on `main`. Example trigger:

```bash
# In the component repository you are demonstrating (for example graphite-api-rs):
# make a small real change, commit it, open/merge the PR, or trigger the
# publish workflow with `gh workflow run ...`.
```

Record the trigger command and GitHub Actions run URL in your evidence notes.
The script verifies the *result* (new image digest + new ArgoCD revision), not
the workflow log; keep the run log alongside the evidence JSON.

### 4. Wait for sync and rollout, then verify

```bash
python3 scripts/gitops_demo.py wait-loop \
  --service graphite-api \
  --baseline reports/gitops/before.json \
  --gitops-repo /path/to/graphite-rs-stack \
  --digest-file deploy/k8s/overlays/local/images.env \
  --output reports/gitops/loop.json
```

`wait-loop` polls the cluster until all of these hold (bounded by `--timeout`,
default 900 s; poll interval `--interval`, default 10 s; namespace is
discovered from the `graphite-stack` Application, fallback
`graphite`):

1. the service container's immutable image digest changed to a new value and
   no baseline-digest pod of that service remains;
2. the service's pods are running/ready and its workload rollout is complete;
3. every ArgoCD Application targeting namespace `graphite` is `Synced` and
   `Healthy`;
4. the ArgoCD synced revision changed (or matches `--expect-revision <sha>`);
5. Prometheus and Grafana evidence is reachable and dashboards are present.

It writes `reports/gitops/loop.json`, `loop.md`, and `loop.after.json`. A
non-zero exit means the loop is not proven; inspect checks in the report.

### 5. Rollback

Preferred rollback is a **Git revert** of the digest commit, so ArgoCD's
automated sync/self-heal converges on the previous image with no drift between
Git and the cluster.

```bash
# Inspect the target commit and exact git revert command first:
python3 scripts/gitops_demo.py rollback \
  --service graphite-api \
  --gitops-repo /path/to/graphite-rs-stack \
  --digest-file deploy/k8s/overlays/local/images.env \
  --plan-only

# Execute the revert locally and push it to main:
python3 scripts/gitops_demo.py rollback \
  --service graphite-api \
  --gitops-repo /path/to/graphite-rs-stack \
  --digest-file deploy/k8s/overlays/local/images.env \
  --execute --push \
  --output reports/gitops/rollback-plan.json

# Wait for ArgoCD to sync the revert, roll back, and restore observability evidence:
python3 scripts/gitops_demo.py wait-rollback \
  --service graphite-api \
  --baseline reports/gitops/before.json \
  --after-change reports/gitops/loop.after.json \
  --gitops-repo /path/to/graphite-rs-stack \
  --digest-file deploy/k8s/overlays/local/images.env \
  --output reports/gitops/rollback.json
```

`wait-rollback` verifies that the changed digest was really rolled out, the
baseline digest is restored, the rollout is complete, ArgoCD is
Synced/Healthy, and Prometheus/Grafana evidence is present.

> **ArgoCD UI/CLI rollback caveat:** an imperative rollback (ArgoCD UI History
> → Rollback, or `argocd app rollback`) is temporary while automated sync and
> self-heal are enabled — ArgoCD will reconcile back toward Git. Use
> `git revert` as the durable rollback; if you demonstrate the UI/CLI rollback
> instead, pair it with a revert commit (or document the drift risk explicitly).

### One-command scripted run

`run` chains preflight → baseline → change hook → wait-loop → revert/push →
wait-rollback, with all evidence under `--evidence-dir`:

```bash
python3 scripts/gitops_demo.py run \
  --service graphite-api \
  --gitops-repo /path/to/graphite-rs-stack \
  --digest-file deploy/k8s/overlays/local/images.env \
  --change-command '<shell command that pushes the change and returns>' \
  --push-rollback \
  --evidence-dir reports/gitops
```

The change command should push/merge the component change; CI then updates the
digest file on `main` asynchronously and `run` waits for ArgoCD to sync it. Run
from a clean checkout of `main` (the script fetches/fast-forwards and checks
that the digest file actually changed before creating the revert). Inspect with
`--plan-only` or run the commands individually when demonstrating rollback
manually.

### What "visible in Grafana" means here

The script proves Grafana visibility structurally: Grafana's API reports the
G5-provisioned dashboards (default UIDs `graphite-golden`, `stack-health`,
`clickhouse-incoming`, `system-health`; see
`talos-observability-stack/docs/STACK-OBSERVABILITY.md`) and Prometheus answers
the configured queries (default `up`) after the rollout. For a live demo, also
capture the dashboard URL/screenshot and the Prometheus per-job/container
metrics for the new pod, and attach them to the evidence record together with
G5's `make verify-stack-observability` and `make evidence-stack-observability`
output. If G5 adds a more specific rollout metric, pass it with
`--prometheus-query '<PromQL>'`.

## Re-verifying `make demo` (Compose) unchanged

The GitOps work does not modify the Compose path. Re-verify on a host with a
Compose runtime:

```bash
cd graphite-rs-stack
make demo COMPOSE="docker compose"   # or `make demo` for Podman default
make down
```

CI's `rust-compose` job in `.github/workflows/conformance.yml` also runs the
literal `make demo COMPOSE="docker compose"` on every pull request and push to
`main`, asserts the six `PASS` sections and `Verification passed.`, then tears
down with `make down`. Locally, unit tests for the Compose provider selection,
failed-build gating, demo-log checks, and teardown can be run without a
container runtime:

```bash
python3 -m unittest \
  tests.test_compose_selection \
  tests.test_up_build_gating \
  tests.test_demo_log \
  tests.test_compose_down \
  -v
git diff -- compose.yaml scripts/up.sh scripts/verify.sh scripts/verify.py \
  scripts/ready.py scripts/seed.py
```

The diff should be empty in a GitOps-only change; the `demo: up verify` Makefile
target and `COMPOSE_FILES ?= -f compose.yaml` default must remain intact.

## Capture and share evidence

Keep the JSON + Markdown reports under `reports/gitops/` (not committed by
default; `.gitignore` excludes `reports/ci/` only, so remember not to commit
host-specific evidence) alongside:

- the component commit SHA and GitHub Actions publish run URL;
- the digest commit SHA on `graphite-rs-stack` `main`;
- ArgoCD sync revision and elapsed sync seconds;
- `loop.md` / `loop.json` (`status: passed`);
- `rollback.md` / `rollback.json` (`status: passed`);
- Grafana dashboard screenshot/URL and Prometheus query output;
- G5 host acceptance output: `make verify-stack-observability` and
  `reports/k8s-stack-observability-evidence.json` from
  `make evidence-stack-observability` in `talos-observability-stack`;
- the `make demo` Compose log / CI run URL.

## Troubleshooting

- **`kubectl` times out (`dial tcp 10.5.0.2:6443: i/o timeout`) after a
  recreate:** the Kubernetes API is unreachable from the host, so nothing is
  deployed or answering yet. `talosctl kubeconfig` writes the control-plane
  bridge IP (`10.5.0.2:6443`), which WSL2/Docker Desktop often cannot route;
  the Docker-published localhost port (`docker port
  talos-local-controlplane-1 6443/tcp`) is the reachable endpoint. Run
  `make kubeconfig` in `talos-observability-stack` on a revision with the
  endpoint-validation fix: it verifies `/readyz`, falls back to
  `https://127.0.0.1:<mapped-6443>`, and prints container/resource diagnostics
  if neither endpoint answers. `make k8s-up K8S_ARGS="--talos"` fails fast
  with the same hints when `kubectl get nodes` cannot reach the API. Check
  `docker ps -a --filter name=talos-local`, `docker stats --no-stream`, and
  `kubectl config view --minify`; see
  [`docs/k8s.md`](../k8s.md#kubectl-times-out-dial-tcp-105026443-io-timeout-kubernetes-api-unreachable).
- **Recreated cluster: Graphite/Grafana answers no queries or dashboards are
  empty:** `make destroy-infra` removed ArgoCD, the platform observability
  stack, the Graphite stack, and all ClickHouse data; `make deploy-infra` only
  creates an empty cluster. Re-run `make bootstrap`, pre-create
  `graphite-secrets`, then `make gitops-bootstrap` (or use
  `make k8s-up K8S_ARGS="--talos"` from `graphite-rs-stack`). Keep
  `make k8s-port-forward` running and check `kubectl get pods -A -o wide`; a
  fresh ClickHouse has no rows, so ingest a point or seed the golden fixtures
  before expecting data. See
  [`docs/k8s.md`](../k8s.md#recreated-cluster-queries-return-empty-results-or-nothing-answers).
- **Rollout times out; replacement pods `Pending` and old pods `Terminating`,
  or no replacement ClickHouse pod appears:** first check
  `kubectl get nodes -o wide`. A NotReady node taints itself NoSchedule
  (`Pending` replacements) and leaves old pods stuck `Terminating`; a
  StatefulSet will not create a new pod while its old pod object is still
  Terminating. `make k8s-up K8S_ARGS="--talos"` fails fast on NotReady nodes
  and prints pods/events on rollout failure. On the local Talos Docker cluster,
  check `docker ps -a --filter name=talos-local`, inspect the worker with
  `talosctl -n <worker-ip> health` / `logs kubelet` / `dmesg`,
  restart/recreate via `talos-observability-stack` (`make deploy-infra` /
  `make bootstrap`), and re-export kubeconfig (`make kubeconfig`, which
  validates API reachability and falls back to the Docker-published localhost
  port). See
  [`docs/k8s.md`](../k8s.md#troubleshooting).
- **Probe timeouts across many pods, restarts, and ClickHouse `Running` but
  never Ready:** the local Talos node containers are undersized (2 GiB default
  in older `deploy-talos-native.sh`). Kubernetes advertises the WSL host's
  memory (~29 GiB) while Docker caps the containers, so the scheduler
  oversubscribes the single untainted worker. Recreate the cluster with the
  current 8192 MiB / 4 CPU node defaults (`make destroy-infra && make
  deploy-infra`); check with `docker inspect`/`docker stats`. See
  [`docs/k8s.md`](../k8s.md#troubleshooting).
- **`graphite-web` CrashLoopBackOff with `FileNotFoundError` for
  `/var/lib/graphite/log/webapp/info.log`:** the data `emptyDir` shadowed the
  image's log directory; the manifest now mounts a separate `emptyDir` at
  `/var/lib/graphite/log/webapp`. On an older revision, pull the fix or add that
  mount.
- **Fresh cluster sync pods in `CreateContainerConfigError`:
  `secret "graphite-secrets" not found`:** pre-create `graphite-secrets` in
  `graphite` before the Argo CD sync (see Bootstrap above); `make k8s-up
  K8S_ARGS="--talos"` creates it directly.
- **`ingest` CrashLoopBackOff / `carbon-relay` and `graphite-api` probe 503
  right after apply:** ClickHouse is still initializing. Wait for
  `clickhouse-0` to become Ready; the dependent workloads retry and recover.
  If it never becomes Ready, check node sizing above.
- **`ImagePullBackOff` for `localhost/brownfield/*:local` on Talos:** the
  default `make k8s-up` should push the images to
  `graphite-rs-stack-registry` and patch each node's `localhost` mirror. Check
  the registry container, `K8S_REGISTRY_HOST`, and the Talos mirror config in
  [docs/k8s.md](../k8s.md#imagepullbackoff-on-talos-nodes-localhostbrownfieldlocal),
  or use the GHCR-backed `deploy/k8s/overlays/local` via Argo CD or
  `make k8s-up K8S_ARGS="--talos"`.
- **`graphite-stack` is OutOfSync with missing resources:** confirm the
  `graphite-stack` Application points at path `deploy/k8s/overlays/local` on
  `main` (G2 contract) and that the digest commit was pushed. Check
  `kubectl -n argocd get application graphite-stack -o yaml`.
- **ArgoCD is Synced to a new revision but pods did not roll:** the digest
  commit should have changed `deploy/k8s/overlays/local/images.env`, which the
  overlay maps into each Deployment via ConfigMap `gitops-images` and Kustomize
  replacements. Confirm the rendered image changed with
  `kubectl kustomize deploy/k8s/overlays/local | grep image:` and
  `kubectl -n graphite get deployment graphite-api -o jsonpath='{.spec.template.spec.containers[0].image}'`.
  Check the G3/G4 contract before demoing the rolling update.
- **Pods are `ImagePullBackOff`:** GHCR images are public under `zerosoul13`;
  confirm the digest in the GitOps values file matches the published package
  and that the local cluster can reach `ghcr.io`.
- **Digest changed but ArgoCD revision did not:** ensure the digest commit
  reached `main`, then wait for ArgoCD's 30s reconciliation (plus jitter) or
  check `make gitops-verify` in `talos-observability-stack`.
- **`wait-loop` fails on observability checks:** confirm both port-forwards are
  running and Grafana uses the default `admin`/`admin` credentials (override
  with `--grafana-user` / `--grafana-password`); run
  `make verify-stack-observability` in `talos-observability-stack`; confirm the
  dashboard UIDs match G5's provisioned set (`graphite-golden`, `stack-health`,
  `clickhouse-incoming`, `system-health`), create Secret
  `monitoring/clickhouse-grafana` if the ClickHouse dashboard should
  authenticate, and override UIDs with `--grafana-dashboard` when needed.
- **Rollback cannot find a commit:** pass `--digest-file` matching the file G3
  actually updates, or pass `--commit <sha>` explicitly. Do not run `run` from a
  dirty checkout — `git revert` refuses to touch unrelated changes.
- **ArgoCD UI rollback snaps back:** expected while automated sync/self-heal is
  enabled; use `git revert` instead.

## Honest scope and limits

- Local demo only: single-node Talos Docker cluster, ephemeral storage, plain
  HTTP port-forwards, default credentials, no ingress/TLS/HA.
- GitOps loop only; no Mimir and no enterprise hardening. The existing
  Compose deployment remains the default and is unchanged.
- The scripts and unit tests in this change are hermetically verified; the live
  host/cluster push-to-sync and rollback runs must be executed on a host with
  Docker + `talosctl` + `kubectl` and their exact output attached. The G5
  observability acceptance commands (`make verify-stack-observability`,
  `make evidence-stack-observability`) are likewise host-run only and have not
  been executed in the agent sandbox. Do not report either as demonstrated
  until that host evidence exists.
- No drop-in or proof-capability statuses change under this workstream.
