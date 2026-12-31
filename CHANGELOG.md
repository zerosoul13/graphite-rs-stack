# Changelog

All notable changes to `graphite-rs-stack`, its approved drop-in compatibility
contract, conformance suite, and stack pins are recorded here. This project
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and uses
`vMAJOR.MINOR.PATCH` release tags that match the contract and suite versions.

## [Unreleased]

### Added

- Opt-in Kubernetes packaging for the eight-service stack (BRO-196):
  `deploy/k8s/base/` + `deploy/kustomization.yaml` deploy ClickHouse
  (StatefulSet) plus Deployments/Services for ingest, carbon-relay,
  graphite-api, graphite-web, graphite-web-exporter, Prometheus, and Grafana in
  namespace `graphite`, with probes from existing health endpoints, modest
  resource requests, ConfigMaps generated from the existing `deploy/` config
  files (stack ConfigMaps via byte-identical copies under
  `deploy/k8s/base/config/`, enforced by tests), optional PVC and NodePort
  overlays under `k8s/overlays/`, and
  local-only Secrets generated into the gitignored
  `deploy/k8s/.local-secrets.env` (mode 0600) and applied as
  `graphite-secrets`. `deploy/k8s/overlays/local` is the Argo CD/GitOps overlay:
  it reads G3's `images.env` digest ledger through ConfigMap `gitops-images`
  and kustomize `replacements` for the stack Deployment images, and omits
  stack-local Prometheus/Grafana so the G5 platform layer is the single k8s
  observability layer; `make k8s-observability-secret` mirrors the read-only
  ClickHouse `grafana` password into `monitoring/clickhouse-grafana` without
  printing it. `make k8s-render/k8s-up/k8s-down/k8s-status/k8s-port-forward`
  and `scripts/k8s.sh` wrap Kustomize/kubectl; the Compose quickstart
  (`make demo`) and all Compose files are unchanged. See `docs/k8s.md`. Alloy
  and Alertmanager are not part of this eight-service package.

### Changed

- Bumped the pinned `carbon-relay-ng` oracle from v1.5.22 (`e1c18be`) to
  v1.5.23 (`1ac5405`, BRO-437 / drift-watch #201). Upstream v1.5.23 is a
  dependency-only security update (`go.opentelemetry.io/otel` v1.44.0 ->
  v1.47.0); no wire protocol, routing, aggregation, or pickle changes.
  `carbon-relay-rs` parity tests pass against v1.5.23 (76 passed, 0 failed),
  and `oracles/pins.json`, the oracle matrix, proof wall, workflow labels,
  and the component oracle build script are updated together.
  `CARBON_RELAY_REF` is refreshed to merged `carbon-relay-rs` main
  `f23fd4c` after PR #85 merged (BRO-441 F2), then to `ae3a8e7` after the
  relay CI proof-stack pin refresh (PR #86; no runtime, parity, oracle, or
  proof change).
- Labeled proof scope honestly (BRO-220): stack Lean's 130 theorems/lemmas are
  model-level specification checks except the single `DROP-CFG-02`
  implementation refinement (`refines_DROP_CFG_02`), and the
  `graphite-api-rs` README/proof docs state that its 78 Lean lemmas are
  specification checks (28 use `native_decide`) with no Rust refinement. The
  retired stack crates' 18 historical tests (12 `graphite-api` + 6 `ingest`)
  are recorded as historical only and are not validation claims. The proof
  wall's generated Lean-status column now names the refined clause and the
  `native_decide` scope; no capability or proof status was upgraded.

### Fixed

- Talos default `make k8s-up` local image flow (BRO-310): `scripts/k8s.sh up`
  now auto-detects Talos clusters and builds the six local images, starts or
  reuses a local registry container (`graphite-rs-stack-registry`), pushes
  `localhost/brownfield/*:local` images to it, and configures each Talos node's
  containerd `localhost` registry mirror via `talosctl patch machineconfig`
  before applying the standalone base. Reruns reuse the registry and skip the
  mirror patch when already configured; failures stop before apply or print
  rollout pods/events diagnostics. README and `docs/k8s.md` document the image
  flow and overrides (`K8S_IMAGE_ENGINE`, `K8S_REGISTRY_*`,
  `K8S_SKIP_IMAGE_BUILD`, `K8S_SKIP_IMAGE_PUSH`, `TALOSCTL`,
  `TALOS_CONTEXT`, `TALOS_ENDPOINTS`). The GHCR `--talos`/Argo CD overlay
  remains available.
- Talos Kubernetes deployment stabilization (BRO-291): all eight base workloads
  now set PodSecurity `restricted`-compliant pod and container securityContexts
  (`runAsNonRoot`, explicit non-root UID/GID/fsGroup, `RuntimeDefault` seccomp,
  `allowPrivilegeEscalation: false`, `capabilities.drop: [ALL]`). `scripts/k8s.sh`
  adds a Talos path (`--talos`) that applies the GHCR-backed
  `deploy/k8s/overlays/local` overlay (pinned digests, six stack workloads, no
  `localhost/brownfield/*:local` images), fails fast when a cluster node is not
  `Ready`, warns about Terminating pods, and prints pods/events when a rollout
  fails. README, `docs/k8s.md`, and `docs/deploy/talos-gitops.md` document the
  supported Talos deploy path, image/storage requirements (public GHCR +
  `docker.io`, ephemeral `emptyDir`, no StorageClass), and troubleshooting for
  Pending/Terminating pods and ClickHouse rollout timeouts. A dedicated
  `emptyDir` is now mounted at `/var/lib/graphite/log/webapp` for `graphite-web`
  (base and `--persist`) so the data volume no longer shadows the log directory
  and CrashLoops on `info.log`. Docs add the node-sizing requirement (8 GiB /
  4 CPUs per Talos node; Kubernetes advertises host memory while Docker caps the
  node container), the fresh-sync `graphite-secrets` / ClickHouse startup
  ordering notes, and troubleshooting for a recreated cluster (destroying the
  cluster wipes observability, Argo CD, the stack, and ClickHouse data;
  `deploy-infra` creates only an empty cluster and the stack and platform
  observability must be redeployed before queries return data). The cluster
  preflight now fails fast with endpoint/container diagnostics when
  `kubectl get nodes` cannot reach the Kubernetes API (for example
  `dial tcp 10.5.0.2:6443: i/o timeout` on WSL2/Docker Desktop, where the
  Docker-published localhost API port is the reachable endpoint), and docs
  cover re-exporting/validating kubeconfig with `make kubeconfig` from
  `talos-observability-stack`.

## [0.1.0] - 2026-12-20

### Added

- BRO-14 proof-gap closure: `docs/adr/0002-lean-implementation-refinement-proof-bar.md`
  records the five-status proof bar, the definition of Lean implementation
  refinement, clause-level scope, change control, and the accepted wording
  sign-off; `docs/plan/lean-implementation-refinement.md` defines the
  model-to-code relation, trusted computing base, phased plan, and cost
  estimates.
- Per-clause proof-status tables (`docs/proof-status.md`) in carbon-relay-rs,
  go-carbon-rs, and graphite-api-rs, validated by
  `scripts/proof_freshness.py`: exact schema, complete clause coverage from
  `docs/proof-wall.json`, status vocabulary, evidence resolution, and
  `refinement-manifest.json` enforcement (theorem name + Rust source hashes)
  for any row labelled **Proven drop-in**.
- `proofs/lean/refinement-manifest.json` is the required record for future
  implementation-refinement proofs; no clause is **Proven drop-in** yet.
- Contract change control (`docs/contract/drop-in.md` §8–§9) now states that
  model-level proofs are not implementation refinement, **Proven drop-in**
  requires the refinement manifest and gate checks, and contract/evidence
  changes must update the component clause table and README matrix together.
- Single enforced release gate for every component and stack-contract tag:
  `scripts/release_gate.py` validates tag/version/CHANGELOG/stack-pin
  consistency, renders release notes with proven surface and known gaps, and
  emits a CycloneDX 1.5 SBOM.
- Shared reusable release workflow `.github/workflows/component-release.yml`
  and stack tag workflow `.github/workflows/release.yml`; component tags call
  the same workflow and publish only after every proof-bar gate passes.
- Release-gate documentation (`docs/release-gate.md`) covering the checklist,
  version/pin procedure, local reproduction, artifacts/SBOM and rollback.
- Keep a Changelog for the stack repository.
- Containerized end-to-end CI job (`rust-compose` in
  `.github/workflows/conformance.yml`): builds the Compose stack, waits for
  health, seeds fixtures, runs `scripts/verify.sh`, the golden-signal
  conformance suite against `targets/graphite-rs-stack.json`, and
  `make metric-smoke`, then tears down; publishes reports, container logs, and
  conformance diffs on failure. Green main run: https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50169059541.
- Rootless Podman regression CI job (`.github/workflows/rootless-podman.yml`):
  installs Podman 4.3.1, podman-compose 1.0.6, and netavark/aardvark-dns for
  container DNS in a Debian bookworm environment as a non-root user with a
  subordinate ID map (overlay + fuse-overlayfs when `/dev/fuse` is available),
  runs `make up` (which now builds every local image explicitly), `make
  verify`, a direct ClickHouse seeded-row and Graphite render proof, and `make
  metric-smoke`, then tears down and uploads logs/reports. Unit tests in
  `tests/test_up_build_gating.py` cover failed-build gating and missing-image
  checks. `scripts/preflight.py` warns when rootless Podman uses the CNI
  network backend, which lacks Compose service-name DNS without a DNS plugin.


- Always-on regression and automated defect triage (BRO-235):
  `.github/workflows/always-on-regression.yml` runs daily (06:37 UTC) and on
  dispatch: Compose up, golden-signal conformance, a write-path probe over
  plaintext TCP 2003 and pickle TCP 2004 with zero relay/ingest rejections,
  a broad-wildcard query budget probe, and signal-for-signal parity against
  the pinned reference oracle. It emits one red/green artifact
  (`always-on-regression`: `regression.json` + `regression.md`), auto-files a
  deduplicated GitHub defect on red with severity/routing labels
  (`scripts/always_on_regression.py`, `scripts/defect_filing.py`), and supports
  explicit fault injection (`inject_failure` input or `qa:demo-red` PR label).
  Golden-signal Prometheus alert rules (`deploy/prometheus/alerts.yml`:
  queue_full, ingest rejections, render query p95, relay rejections) with
  `promtool` unit tests, an opt-in Alertmanager + defect-triage webhook overlay
  (`compose.alerts.yaml`, `scripts/alert_triage.py`), and a live selftest
  (`scripts/alert_pipeline_selftest.py`). S1/S2 alerts and regression failures
  route straight to a fix task (`route:fix-task`, `status:todo`); S3/S4 route
  to triage. See `docs/always-on-regression.md`.
- Grafana Alloy + live system-health overview in the base demo stack (BRO-189):
  `compose.yaml` now runs pinned `docker.io/grafana/alloy:v1.23.0` alongside
  Prometheus for `make up` / `make demo` / `make persist-up`, with
  `deploy/alloy/config.alloy` collecting host metrics (`prometheus.exporter.unix`),
  per-process CPU/RSS (`prometheus.exporter.process`), cAdvisor container
  CPU/memory where `CONTAINER_SOCKET` exposes a Docker-compatible runtime
  socket, and an independent scrape of the five stack metric endpoints,
  remote-written to Prometheus's existing remote-write receiver under distinct
  `alloy-*` / `integrations/*` job labels. Prometheus keeps its seven direct
  contract scrape jobs unchanged and adds a job `alloy` on `alloy:12345`.
  Added provisioned dashboard `deploy/grafana/dashboards/system-health.json`
  (`uid: system-health`, 32 query panels + scope text, `now-30m`, 10s refresh)
  with component up/down scrape health for every stack component, host /
  process / container resources, core pipeline signals, and Alloy self-scrape /
  remote-write target health; it resolves the provisioned Prometheus datasource
  through a `datasource` template variable (no hardcoded datasource uid).
  Extended `scripts/verify.py`, `scripts/metric_smoke.py`, `scripts/ready.py`,
  `scripts/stacklib.py`, `targets/graphite-rs-stack.json`,
  `scripts/readiness_gate_check.py`, `tests/test_alloy_system_health.py`, and
  both containerized CI jobs (the `rootless-podman` job starts a rootless
  Podman API socket and exports `CONTAINER_SOCKET`; container metrics degrade
  cleanly and are reported as skipped when no socket is present). Docs updated
  in README, `docs/coverage.md`, and `docs/metrics-contract.md`. No proof or
  capability status was upgraded (VDC stays 2.2%, 1 of 46).
- Grafana Graphite datasource tag-fetch smoke check (BRO-126): `scripts/ingestion_smoke.py`
  now verifies `tags/autoComplete/tags` and `tags/autoComplete/values` through Grafana's
  datasource proxy (which graphite-web's `RemoteFinder` forwards to `graphite-api-rs`)
  and fails loudly when the tag endpoints return 404 or omit the fresh metric; covered by
  `tests/test_ingestion_smoke.py` and documented in README.
- ClickHouse incoming-data dashboard (BRO-89): `deploy/grafana/dashboards/clickhouse-incoming.json`
  (`uid: clickhouse-incoming`, 20 panels / 19 live SQL queries) over the read-only
  provisioned ClickHouse datasource (`uid: clickhouse`, `type: grafana-clickhouse-datasource`,
  plugin `4.26.0` pinned in `deploy/grafana/Dockerfile` and baked into the local Grafana
  image under `/usr/share/grafana/plugins`). Shows incoming rows/s and unique points/min,
  active/new metrics, freshness/lag, top/recent rows, metric lookup, and live
  `system.parts`/`system.tables` storage, compression, and 30-day TTL metadata, with
  live-computed win panels and explicit ReplacingMergeTree/demo-dataset caveats.
  `deploy/clickhouse/init/002-grafana-user.sh` idempotently creates the least-privilege
  `grafana` user (`SELECT` on `graphite.*`, `system.parts`, `system.tables` only).
  Added `scripts/clickhouse_dashboard_smoke.py` (`make clickhouse-dashboard-smoke`) and
  `tests/test_clickhouse_dashboard.py`, which validate provisioning/dashboard/plugin/init
  wiring, execute every SQL panel through Grafana `/api/ds/query` on seeded and temporary
  empty tables, and prove the user cannot write; `scripts/verify.py` also checks the
  ClickHouse datasource health and dashboard panels. Both CI stack jobs run the smoke
  target; README and `docs/showcase.md` document the dashboard, wins, and caveats.


- Approved drop-in compatibility contract v0.1.0 and golden-signal conformance
  suite (`conformance/`, `signals/`) with pinned reference Graphite oracle.
- ClickHouse-backed Compose stack with native `go-carbon-rs` ingest and
  `graphite-api-rs` query/render APIs, graphite-web exporter, Prometheus and
  Grafana dashboards; 16/16 starter golden signals pass locally.
- Lean 4 contract-model proofs (`proofs/lean`) and shared Prometheus metrics
  contract (`docs/metrics-contract.md`).

### Changed

- Image build/push CI and GitOps digest propagation (BRO-195):
  `publish-images.yml` builds and pushes the stack-owned `graphite-web`,
  `graphite-web-exporter`, and custom Grafana images on relevant `main` pushes,
  `v*` tags, and dispatch; component repositories publish `go-carbon-rs`
  (`ingest`), `carbon-relay-rs` (`carbon-relay`), and `graphite-api-rs`
  (`graphite-api`) images on `main`/tags via the pinned reusable
  `publish-component-image.yml`. Each publish commits the immutable image
  digest to `deploy/k8s/overlays/local/images.env` on `main` (and, when a
  kustomize overlay defines an `images:` block, its digest entries too;
  `scripts/gitops_images.py`), so ArgoCD can sync a new digest after a merge. Refreshed `GO_CARBON_RS_REF`, `CARBON_RELAY_REF`,
  and `GRAPHITE_API_REF` to the merged component mains `c386dab`, `da41fec`,
  and `4b646ca`, then to `eca3a0e`, `a0e32ae`, and `f0fc535` after the pinned
  reusable-workflow update and release-prep commits (CI-only component
  changes; no binary behaviour change).
  Compose stays the default and unchanged; no proof or capability status was
  upgraded.
- CI gates the documented one-command quickstart: `rust-compose` runs
  `make demo COMPOSE="docker compose"` from a clean checkout, asserts the selected
  Compose provider line, the six `PASS` sections, and `Verification passed.` via
  `scripts/check_demo_log.py`, and tears down with `make down`. The job records
  runner Compose providers in `reports/ci/compose-providers.txt`; hosted
  `ubuntu-24.04` runners have Podman 4.9.3 but no working rootless Podman service,
  so Docker Compose is the explicit proxy while the Podman path stays manual.
- Completed the monitoring coverage audit for the BRO-3/BRO-4 swap-in and
  recorded real-port verification in `docs/coverage.md`.
- `deploy/carbon-relay/relay.ini` sets `validate_order = false` so out-of-order
  and duplicate timestamps reach `go-carbon-rs` for last-write-wins handling.
- `scripts/verify.py` primes Prometheus histogram counters with two workload
  waves before checking Grafana panels; `make metric-smoke` writes
  `reports/metric-smoke.json`.


- Refreshed `CARBON_RELAY_REF` to `carbon-relay-rs` main `ee4428a` and
  `GO_CARBON_RS_REF` to `go-carbon-rs` main `15ffb0e` (BRO-244). Updated
  `docs/proof-wall.json`, README pin references, and regenerated
  `reports/evidence-summary.json`. The relay bump includes the BRO-214
  value-level timer/histogram parity work and the BRO-244 proof-banner date
  correction; go-carbon-rs picks up BRO-216 CI/container-smoke changes. No
  stored conformance/parity report changed, and no proof or capability status
  was upgraded.
- Contract `0.5.0` (BRO-236): removed `/metrics/find` (including the `/metrics`
  alias) and `/metrics/expand` from the §6 explicit exclusions, and refreshed
  `GRAPHITE_API_REF` to `graphite-api-rs` main `f494596` (PR #35 merged;
  `93ceb44` proves the parity fixture re-pinned to the canonical graphite-api
  v1.1.3 `00a0e5b` pin with 62/62 cases and aligned discovery semantics), and
  refreshed `CARBON_RELAY_REF` to `carbon-relay-rs` main `b9de7a5` (PR #80
  merged: VDC catalog marks `api.metrics-find` and `api.metrics-expand`
  parity-tested, 31 tested / 4 partial / 10 gap; docs-only, no relay code
  change). Lean refinement proofs remain pending.
- Refreshed `GO_CARBON_RS_REF` to `go-carbon-rs` main `f04446d` (BRO-204 /
  DEF-017): `write-strategy = "max"` and `"sorted"` now select the next cache
  flush from an incrementally maintained ordered index instead of scanning the
  full series map under the cache lock (O(n²) at ~352k series; the pinned build
  rejected 293,759 points with `queue_full` in the reproduction). Pop order and
  ClickHouse writes are unchanged, and oracle parity plus golden-signal
  conformance pass. Updated `docs/proof-wall.json` and README pin references and
  refreshed the evidence summary; no proof or capability status was upgraded.
- Refreshed `GRAPHITE_API_REF` to `graphite-api-rs` main `1e13fa3` (BRO-192): `graphite-api-rs` now streams ClickHouse response bodies instead of hitting `ureq` 2.12's 10 MiB `Response::into_string()` cap, drops the unnecessary `FINAL` from the metadata min/max query, and caches catalogs of 10,000+ metrics for 2 s; adds a 240,000-metric (>10 MiB catalog) regression test. `docs/proof-wall.json` and README pin references updated, and stack evidence refreshed from rust-compose CI run 50530850895 at the new pin (golden verify: 80/80 ClickHouse rows, 12/12 Rust Graphite API and graphite-web targets, 7/7 Prometheus targets, Grafana dashboards, live ingestion; conformance 16/16 stack, 13/16 api-single with 3 skipped, 11/16 api-legacy with 5 skipped; metric smoke 35/35, ingestion smoke 5/5, render regression 5/5, relay config regression 18/18, readiness gate 12/12). No proof or capability status was upgraded.
- Clarified the **Graphite Golden Signals** dashboard scope (BRO-187): added a top text
  panel explaining that its 12 panels query only the one-shot seeded `golden.*` fixtures
  (not live ingest or load-test traffic) and linking the live **ClickHouse Incoming Data**
  and **Brownfield Stack Health** dashboards; matching README/docs guidance and
  `tests/test_golden_dashboard.py` regression coverage.
- Refreshed the stack component pins after Wave 2 (BRO-144): `GO_CARBON_RS_REF`
  to `go-carbon-rs` main `954a556` (BRO-51 metric-name normalization and BRO-60
  pickle docs, plus the docs-only proof-date commit merged after re-running
  evidence at `58a7883`), `GRAPHITE_API_REF` to `graphite-api-rs` main
  `a1d2a2e` (BRO-37 find/expand and BRO-126 tag autocomplete, plus the
  docs-only proof-date commit merged after re-running evidence at `c549751`),
  and `CARBON_RELAY_REF` to `carbon-relay-rs` main `6c124a9` (BRO-63
  docs/test prerequisites), with `docs/proof-wall.json` and README pin
  references updated. Re-ran the
  golden-signal conformance suite in the `rust-compose` CI job at the new
  heads for the full stack target (`reports/local/go-carbon-rs.json`, 16/16)
  and added the BRO-4 api-single (`targets/graphite-rs-stack-api-single.json`,
  `reports/local/bro4-local-conformance.json`, 13/16 with 3 skipped) and
  api-legacy (`targets/graphite-rs-stack-api-legacy.json`,
  `reports/local/bro4-local-legacy-conformance.json`, 11/16 with 5 skipped)
  profile runs, plus the golden `scripts/verify.py` re-run recorded in
  `reports/local/bro4-local-graphite-web.json` (ClickHouse 80/80, Rust
  Graphite API 12/12, graphite-web 12/12). No proof or capability status was
  upgraded.
- Synced the `go-carbon-rs` `DROP-CFG-02` refinement manifest source hash
  (`crates/carbon/src/config.rs`) to the BRO-32 branch (`7b0a884`) and
  pointed the proof-wall component `readme_ref` at that branch head until
  `go-carbon-rs` PR #8 lands, so the component PR's proof-freshness and
  refinement-translation checks can pass without changing proof claims.
- Refreshed the `go-carbon-rs` image pin (`GO_CARBON_RS_REF`) in `docker/go-carbon-rs.Dockerfile`, `docs/proof-wall.json`, and README pin
  references to reviewed main `2a1a1bb` (docs-only README Proven drop-in
  banner reconciliation; no runtime change), keeping the component
  pin-freshness gate green, and refreshed the proof wall.
- Closed the CI blind spots from QA Report 3 (BRO-62 / DEF-010): added
  `scripts/check_component_pins.py` and `component-pins.json` (PR and nightly
  `component-pins` jobs) to fail when any `ARG *_REF` in `docker/*.Dockerfile`
  is stale, diverged, unknown, or uncovered against reviewed component mains/
  tags, with DEF-001/DEF-003 stale-pin negative fixtures in
  `tests/fixtures/component_pins/def001_003/`; replaced the nightly
  `component-graphite-api-conformance` job's retired `brownfield-ingest` and
  hand-written schema with current `go-carbon-rs` main and current
  `graphite-api-rs` main using the shipped ClickHouse schema; added the nightly
  `adversarial-corpus` job running `adversarial/run.py --gate` (unexpected
  divergences fail; explicit tracked/out-of-scope/deliberate dispositions are
  honored; evidence uploaded as `nightly-adversarial`). Updated
  `scripts/drift_watch.py` to classify pin freshness and adversarial gate
  reports, and documented the policy in `docs/component-pin-freshness.md` and
  `adversarial/README.md`. Refreshed `GO_CARBON_RS_REF` to merged go-carbon-rs
  `3036735` (BRO-57 docs/proof-status/parity-test alignment; no runtime change)
  and refreshed the proof wall so the freshness gate starts green. The first
  gated nightly run surfaced three legacy `graphite-api` 1.1.3 render
  divergences (`gaps-keepLastValue-limit`, `divide-missing-divisor`,
  `time-relative`); all three are explicitly tracked under BRO-50 rather than
  silently accepted, and the oracle adapter now records binary (PNG) response
  bodies without crashing.

- ClickHouse incoming-data dashboard datasource variable (BRO-95): the dashboard now
  defines one `datasource` template variable (label "ClickHouse datasource", plugin
  `grafana-clickhouse-datasource`) and all 20 panels / 19 query targets resolve through
  `${datasource}`, with zero hardcoded ClickHouse datasource uid or name references in
  `deploy/grafana/dashboards/clickhouse-incoming.json`. `scripts/clickhouse_dashboard_smoke.py`,
  `scripts/verify.py`, and `tests/test_clickhouse_dashboard.py` assert the variable
  wiring and resolve it against Grafana's live ClickHouse datasource list, including
  renamed-uid and multiple-datasource cases. The stack provisions the dashboard into
  Grafana on `make up` / `make demo`, and both CI stack jobs exercise it live on the
  Compose/Podman stack.

- Contract §6 and the README now record the go-carbon-rs inert-setting
  exclusions (BRO-32): accepted `[carbonserver]`, `tagdb-*`, Whisper persister
  options, `[common]` compatibility fields, `[dump]`, and `[[logging]]` settings
  emit named warnings, while `[persister]` and `rewriter`/`rewriters` sections
  are rejected with named startup errors; see
  [go-carbon-rs ADR 0001](https://github.com/zerosoul13/go-carbon-rs/blob/main/docs/adr/0001-inert-go-carbon-config-exclusions.md).
- Metrics contract §3.3 now defines ingest accepted-vs-rejected accounting
  precisely (DEF-011): `brownfield_ingest_points_accepted_total` counts only
  points that passed receiver parse and pipeline validation and were queued
  for ClickHouse. Parse failures and pre-queue drops (`invalid_name`,
  `tags_normalize`, `cache_overflow`) increment only
  `brownfield_ingest_points_rejected_total{reason=...}`, while points queued
  and later dropped during rollup alignment or shutdown stay counted as
  accepted and also increment `rejected_total` by reason. Stored rows remain
  `brownfield_ingest_clickhouse_rows_written_total`; the stack-health dashboard
  annotates the accepted and rejected ingest panels accordingly. Re-pinned
  `docker/go-carbon-rs.Dockerfile` (`GO_CARBON_RS_REF`), README, and the proof
  wall to merged go-carbon-rs `ef52b30` so the stack image emits the corrected
  accepted counter.
- Contract §6 explicit exclusions now record metric names containing invalid
  UTF-8 bytes as out of domain (DEF-007): ClickHouse `String` columns and the
  Graphite HTTP/JSON query API are UTF-8, so go-carbon-rs rejects/drops them
  instead of storing raw bytes. The metrics contract adds the named
  `reason="invalid_name"` value to `brownfield_ingest_points_rejected_total`,
  and `scripts/verify.py` checks that series; the stack-health dashboard
  annotates it. Re-pinned `docker/go-carbon-rs.Dockerfile` (`GO_CARBON_RS_REF`)
  and the proof wall to merged go-carbon-rs `e2d86c4` so the stack image emits
  the new `invalid_name` series.
- Contract `0.4.0` (BRO-57 / DEF-004 product ruling): amended `DROP-ING-02` to
  the observed pinned-oracle behavior — non-numeric and `NaN` values or
  timestamps are rejected, numeric infinities are accepted as the oracle does,
  and numeric fractional timestamps are accepted and truncated to int64 seconds
  (`go-carbon` v0.19.1 `strconv.ParseFloat` then `int64(tsf)`). Updated
  `docs/contract/drop-in.md`, the stack Lean model
  (`ContractProofs/Model.lean`), the `malformed-lines` conformance fixture, and
  the go-carbon-rs proof-status/parity coverage for the fractional-timestamp
  case.
- Contract `0.3.0` (BRO-49 product ruling): amended `DROP-API-02`,
  `DROP-FN-03`, and `DROP-FN-05` to the observed pinned-oracle behavior —
  leading nulls from the aligned grid start after `from`, the aligned null grid
  for an existing series over an empty-data window, and `summarize` buckets
  spanning the aligned grid including empty and trailing null buckets. Updated
  `docs/contract/functions.md`, the stack Lean model
  (`ContractProofs/Model.lean`, `Functions.lean`), component proof-status/README
  rows, adversarial evidence/dispositions, and the VDC scorecard
  (`api.render` back to **Tested (proof pending)**).
- Regenerated golden conformance reports (`reports/local/*.json`: combined
  16/16, API-only 13/16 with 13/13 applicable, legacy 11/16 with 11/11
  applicable) and the full adversarial artifact (api 127/157 pass, stack 12/12
  pass; all 29 BRO-49 dispositions cleared).


- Refreshed `GRAPHITE_API_REF` to `graphite-api-rs` main `fb6a846` (BRO-212;
  code fix `879a149` plus docs-only proof-date re-verification):
  broad-wildcard `/render` queries now push a superset regex predicate into
  ClickHouse (`match(metric, {f0:String})`) instead of sending one `param_mN`
  per matched series, chunk exact-name fetches at 400 params, and use a
  compiled matcher plus set-based dedup for catalog expansion. At the local
  352,000-series reproduction `mayeloco.agent.*.metrics.1*` now returns all
  39,072 series in 0.64–0.69 s cold / 0.20–0.22 s warm (previously HTTP 503
  after 2.69 s trying to send 39k URL params). `docs/proof-wall.json` and
  README pin references updated; no proof or capability claim was upgraded.
- Release gate refs are pinned (BRO-217): `component-release.yml` now defaults
  `stack-ref` to the fixed audited stack commit
  `288f5bb121dcafa59b10f9b1547309d2bcfe6be9` instead of `main`, and component
  callers must pin the reusable workflow to the same fixed ref and pass
  `stack-ref` explicitly (`docs/release-gate.md`, enforced by
  `scripts/release_gate.py`).
- Retired the stack's historical in-repo Rust crates from validation (BRO-217):
  `Cargo.toml` now has `members = []` and excludes `crates/ingest` and
  `crates/graphite-api`; the crates remain as standalone historical reference
  marked in `crates/README.md`, and `make test`/`make fmt` no longer claim
  workspace validation. No capability or proof claim was upgraded.


### Fixed

- `make up` no longer lets `podman-compose` 1.0.6 swallow local image build
  failures: `scripts/up.sh` (and `make build`) now invoke
  `scripts/build_local_images.py` to build each Compose-built image explicitly
  with the matching container engine, stop at the first failure with the
  service/image name, exit status, last 80 lines of build output, and full log
  path (`.run/build-<service>.log`), and verify every expected
  `localhost/brownfield/*:local` tag exists before running Compose `up -d
  --no-build`. Failed builds now abort before any `podman run` instead of
  surfacing as a `Trying to pull localhost/...` registry error.
- Podman builds no longer fail on unqualified base-image short names: all
  Compose and Dockerfile images use explicit `docker.io/` references. `apt-get`
  calls pass `-o APT::Sandbox::User=root` so rootless/nested Podman builds do
  not fail on `setgroups`/`setegid` when apt drops to `_apt`.
- Locally built Compose images now use `localhost/brownfield/...` tags, so
  Podman 4.x does not try to resolve them as registry short names at container
  start. `scripts/preflight.py` checks rootless Podman subordinate UID/GID
  mappings before `make up` and exits with host fix instructions when non-root
  containers would fail with `crun: setgroups: Invalid argument`.
- `docker/graphite-web.Dockerfile` creates `/opt/graphite` before unpacking the
  fixed `graphite-web` release.


- Carbon-relay stale config-parity pin (BRO-56 / DEF-003): the stack relay
  pin `4330fa6` includes the BRO-48 `f56f220` destination option config-parity
  fix — empty destination matcher values (`prefix=`, `notPrefix=`, `sub=`,
  `notSub=`, `regex=`, `notRegex=`) fail startup like the pinned
  carbon-relay-ng v1.5.22 oracle, zero numeric destination options the oracle
  accepts no longer fail startup, and `reconn=0` stays fail-fast. The relay
  image now labels `org.opencontainers.image.revision` with the pinned commit.
  Added `scripts/relay_config_regression.py` (`make relay-config-regression`),
  which inspects the built image revision label and launches a container per
  config case to prove those edges, with unit tests in
  `tests/test_relay_config_regression.py`; wired into the containerized
  `rust-compose` and rootless Podman CI jobs. Updated `README.md` and
  `docs/coverage.md` pin references.
- Carbon-relay false-green health (BRO-61 / DEF-009): `carbon-relay-rs` adds
  destination-aware readiness `GET /readyz` on `:9110` (503 while any configured
  TCP destination is disconnected, 200 after reconnect; `/health` remains
  liveness-only). The stack pins relay commit `4330fa6`, switches the
  carbon-relay Compose healthcheck from `/health` to `/readyz` with a 15s
  `start_period`, polls `/readyz` in `scripts/ready.py`, and extends
  `scripts/readiness_gate_check.py` with a relay destination-outage phase:
  `compose stop ingest` must turn carbon-relay `/readyz` and container health
  unhealthy while `/health` stays 200, and `compose start ingest` must restore
  200/healthy and reconnect the relay destination.
- Refreshed the `graphite-api` image pin to `graphite-api-rs` main `ae8557b`
  (BRO-55 / DEF-002). The component now probes the configured ClickHouse table
  in `/readyz`, so the metrics-table rename fault turns both graphite-api
  `/readyz` and its container health unhealthy and recovers once the table is
  restored. Updated pin references and refreshed the evidence summary.
- Readiness gate now also proves `graphite-api` `/readyz` is not false-green
  (BRO-55 / DEF-002): `scripts/readiness_gate_check.py` asserts baseline
  graphite-api readiness, then during the metrics-table rename fault requires
  both ingest and graphite-api `/readyz` (and, with
  `--require-container-health`, both container healths) to flip to 503/unhealthy
  and recover to 200/healthy after the table is restored. Unit tests cover the
  new assertions and a graphite-api-stays-green regression scenario.
- Refreshed the stale `graphite-api` image pin in `docker/graphite-api.Dockerfile`
  to `graphite-api-rs` main `7935366` (BRO-54 / DEF-001),
  picking up the BRO-48/49 render fixes. Stored `+Inf` samples now render HTTP
  200 with the point normalized to JSON `null` instead of HTTP 503, an
  empty-data window for an existing series returns the DROP-API-02 aligned null
  grid instead of `[]`, and render JSON includes `tags.name`. Updated the
  stale pin references in `README.md`, `docs/coverage.md`,
  `docs/cutover/README.md`, `docs/conformance-suite.md`,
  `targets/graphite-rs-stack.json`, and `docs/proof-wall.json`, and added
  `scripts/render_regression.py` (`make render-regression`) with unit tests
  wired into the containerized `rust-compose` and rootless Podman CI jobs.
- Corrected proof provenance after review (BRO-83 / DEF-012): restored
  `reports/local/go-carbon-rs.json` to the historical `graphite-api-rs`
  `6d6d829` pin it actually measured (`generated_at` `2026-12-18T17:50:07Z`,
  which predates `7935366`), labeled prior-run reports as not re-run at
  `7935366`, and restored historical `6d6d829` attributions in
  `docs/coverage.md` and `docs/conformance-suite.md`. README and conformance
  docs now state that only ClickHouse `80/80` and Rust Graphite API `12/12`
  were re-run at `7935366` (`reports/local/bro4-local-graphite-web.json`,
  `generated_at` `2026-12-18T19:17:00Z`); graphite-web end-to-end,
  Prometheus/Grafana, and `metric_smoke.py` are explicitly unverified for that
  pin. Added a report-provenance check in `scripts/proof_freshness.py`
  (commit-timestamp and `pin_refresh` consistency) with regression tests.

- Docker Compose false-green ingestion (BRO-52): `ingest` now starts only after
  the ClickHouse container healthcheck is healthy (`depends_on:
  condition: service_healthy`), and `carbon-relay` starts only after ingest is
  healthy. The ClickHouse healthcheck probes `--host clickhouse` (the service
  address resolving to the container interface) instead of loopback so the
  entrypoint's temporary init server cannot mark it healthy before it is
  reachable from other containers, and the ingest healthcheck's retries were
  tightened so real failures turn unhealthy within ~15-20s instead of ~2
  minutes. `go-carbon-rs` is pinned to the commit
  that makes `/readyz` schema-, flush-, and table-aware (503 with reason while
  ClickHouse is unavailable or writes fail; automatic recovery).
- Added `scripts/ingestion_smoke.py` (`make ingest-smoke`): sends a fresh
  metric over the documented Carbon TCP path (`127.0.0.1:2003` -> carbon-relay
  -> ingest -> ClickHouse), proves exact rows in ClickHouse, `graphite-api`
  `/render`, and Grafana `/api/ds/query`, and fails loudly with ingest `/readyz`
  diagnostics when containers look healthy but zero points are ingested.
  `scripts/verify.py` now runs this live-ingestion check as a sixth section.
- Added `scripts/readiness_gate_check.py` (`make readiness-check`): proves
  ingest `/readyz` and container health fail on a ClickHouse outage and on a
  renamed metrics table (where a shallow `SELECT 1` would still pass), recover
  without restarting ingest, and ingestion resumes. Wired into the Docker
  `rust-compose` CI job (with `--require-container-health`) and the rootless
  Podman CI job (HTTP checks), alongside explicit `make ingest-smoke` steps.
 (feat: contract v0.3.0 aligned render grid, empty windows, summarize span (BRO-49))

