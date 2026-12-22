# Brownfield ClickHouse-backed Graphite demo stack

> **What you get today:** one command — `make demo` — builds the Rust + ClickHouse
> Graphite stack, proves it end to end, and opens Grafana. The measured wins
> (2.67× throughput, 32–61% lower CPU per line, 75–98% lower peak RSS) and the honest
> "not yet" list are in the [showcase](docs/showcase.md). Draft [release
> announcement](docs/announcement.md) is alongside.

[![Proof freshness](https://github.com/zerosoul13/graphite-rs-stack/actions/workflows/proof-freshness.yml/badge.svg)](https://github.com/zerosoul13/graphite-rs-stack/actions/workflows/proof-freshness.yml)
[![Golden-signal conformance](https://github.com/zerosoul13/graphite-rs-stack/actions/workflows/conformance.yml/badge.svg)](https://github.com/zerosoul13/graphite-rs-stack/actions/workflows/conformance.yml)

This repository is a local-first walking skeleton that proves one complete path:

```
golden fixtures -> carbon-relay -> ingest -> ClickHouse -> Graphite functions
    -> Rust Graphite API -> graphite-web -> graphite-web-exporter -> Grafana
```

It also provisions Prometheus, Grafana Alloy, and Grafana dashboards covering every
component in the pipeline, including a live **Brownfield System Health Overview**
dashboard (host/process/container resources, per-component scrape health, core
pipeline, and Alloy remote-write targets) plus a live-SQL ClickHouse incoming-data
dashboard. Both Rust services are
native ports now: `ingest`
runs `go-carbon-rs` (BRO-3, pinned commit `eca3a0e`), and `graphite-api` runs
`graphite-api-rs` (BRO-4, pinned commit `8f09afb`). The shared metric contract,
scrape configuration, dashboard, and verification rules live in
[`docs/metrics-contract.md`](docs/metrics-contract.md) and
[`docs/coverage.md`](docs/coverage.md).

## Documentation and QA ownership

- **Obsidian vault = canonical internal map; GitHub = public work product.**
  QA findings, the defect log, and engineering field notes live in the vault;
  GitHub publishes the contract, scorecard, and gates. See
  [`docs/qa-engineering.md`](docs/qa-engineering.md) for the canonical-map
  pointer and the "vault note updated" done-state.
- **The QA Engineer owns "does it still work"** (automation + triage); **the
  founder owns "does it match the vision"** (release + roadmap).

## Verified Drop-in Coverage

The north star for the modernization is **Verified Drop-in Coverage (VDC)**: the
weighted share of catalogued, in-scope capabilities that are Proven drop-in.
**Current (2026-12-18): 2.2%** — 1 proven of 46 in-scope capabilities across the
relay, cache and API replacements (30 tested, 3 partial, 12 gap; 13 out-of-scope
excluded). BRO-47 added `cache.config.write-strategy-rejection` as **Proven
drop-in** with the `go-carbon-rs` `DROP-CFG-02` implementation-refinement proof
(`refines_DROP_CFG_02`) and `config-invalid` conformance. BRO-48 downgraded
`api.render` and `cache.ingest.plaintext` to **Partial** after adversarial
divergences tracked in BRO-49/BRO-51; BRO-49 resolved the render grid, empty
window, and summarize-span divergences under contract v0.3.0, returning
`api.render` to **Tested (proof pending)**. BRO-51 (with QA DEF-006) normalized
`go-carbon-rs` untagged metric names to the oracle's Whisper-path identity
(empty dot segments, leading dot, and literal `/`), returning
`cache.ingest.plaintext` to **Tested (proof pending)**; implementation
refinement remains pending for both. A capability counts only when it is
implemented, parity-tested, Lean-proven and README-visible.

Pinned oracles: `carbon-relay-ng` v1.5.23 (`1ac5405`), `go-carbon` v0.19.1
(`9a857e8fb988b2ca75d15669d789f617ab014328`), `Graphite-web` 1.1.10
(`6d5d845303eba9d1a2feeec58176420543374991`), `graphite-api` 1.1.3
(`00a0e5bae2c03b9b824b6e22341525ef7ee0a91c`), and `Whisper` 1.1.10
(`51f798fa5645cfff1f11c47d7a8adcead9177009`).

See the [scorecard definition and movement rules](https://github.com/zerosoul13/carbon-relay-rs/blob/main/docs/scorecard/README.md)
and the [published baseline](https://github.com/zerosoul13/carbon-relay-rs/blob/main/docs/scorecard/scorecard.md).
Regenerate with `python3 docs/scorecard/vdc.py` (weekly, or on merge).

## Proof Wall

The README Proof Wall standard ([BRO-10](https://github.com/zerosoul13/carbon-relay-rs/blob/main/docs/standard/README-proof-wall.md))
requires every status banner and compatibility-matrix row to agree with machine-readable
evidence. The proof-freshness gate (`BRO-11`) compares those claims against
`reports/local/*.json`, `go-carbon-rs/reports/parity-report.json`, the Lean proof manifest,
and the pinned oracle references below. Missing, stale, or failing evidence is a hard
failure, and no row may be labelled **Proven drop-in** without a Lean
implementation-refinement proof.

**Proof scope (BRO-220).** Stack Lean has 130 theorems/lemmas with 0 `sorry` and
0 `native_decide`: 124 in `ContractProofs/Model.lean`, `Functions.lean`, and
`Aggregation.lean` are model-level **specification checks** (properties of the
Lean model and contract fixtures, not that Rust code refines it), and 6 are in
`Refinement/ConfigPolicy.lean` — `refines_DROP_CFG_02` is the only
implementation-refinement proof, supported by its 2 model theorems and 3 helper
lemmas. `graphite-api-rs` has 78 theorems/lemmas with 0 `sorry`, all model-level
specification checks; 28 use `native_decide` (17 in `Functions.lean`, 11 in
`Tags.lean`), and none binds API Rust code to Lean or proves implementation
refinement. Model-level proofs, fixture examples, and `native_decide` checks are
specification checks and never count as implementation refinement or **Proven
drop-in**.

Each component also owns a per-clause proof-status table (`docs/proof-status.md`),
checked by the same gate: exact schema, complete contract-clause coverage, the shared
status vocabulary, evidence links, and the no-false-proven rule. The definition of
implementation refinement, model-to-code plan, cost estimates, and the decision are
recorded in [ADR 0002](docs/adr/0002-lean-implementation-refinement-proof-bar.md) and
[`docs/plan/lean-implementation-refinement.md`](docs/plan/lean-implementation-refinement.md).

Run the check locally with `make proof-check` (or `python3 scripts/proof_freshness.py`);
refresh the evidence summary and this table with `make proof-refresh`. The workflow runs
on pull requests, pushes to `main`, and weekly on a schedule.

<!-- proof-freshness:start -->
**Proof-freshness check: PASS** — verified 2026-12-31. Local command: `python3 scripts/proof_freshness.py` (`make proof-check`); refresh with `make proof-refresh`.

| Component | Status banner | Matrix link | Latest conformance/parity report | Lean proof status | North-star score |
| --- | --- | --- | --- | --- | --- |
| carbon-relay-rs | Partial slice | [README](https://github.com/zerosoul13/carbon-relay-rs/blob/main/README.md#compatibility-matrix) | parity tests: 27 modules (no stored report) | none | 2.2% (1/46 in-scope) |
| go-carbon-rs | Partial slice | [README](https://github.com/zerosoul13/go-carbon-rs/blob/main/README.md#compatibility-matrix-contract-v040) | 16/16 passed (`reports/local/go-carbon-rs.json`); parity 11/11 in-contract pass (component `reports/parity-report.json`) | implementation refinement proved for `DROP-CFG-02` only; other clauses model-level specification checks (stack Lean: 130 theorems/lemmas, 0 `sorry`) | 2.2% (1/46 in-scope) |
| graphite-api-rs | Partial slice | [README](https://github.com/zerosoul13/graphite-api-rs/blob/main/README.md#compatibility-matrix) | 16/16 passed (`reports/local/go-carbon-rs.json`); 13/16 passed (`reports/local/bro4-local-conformance.json`); 13/13 applicable | model-level specification checks only — 78 theorems/lemmas, 0 `sorry`, 28 `native_decide`; implementation refinement not proved | 2.2% (1/46 in-scope) |

Pinned oracles: `carbon-relay-ng` v1.5.23 (`1ac5405`), `go-carbon` v0.19.1 (`9a857e8`), `Graphite-web` 1.1.10 (`6d5d845`), `graphite-api` 1.1.3 (`00a0e5b`), `Whisper` 1.1.10 (`51f798f`).
<!-- proof-freshness:end -->

## Adversarial parity (BRO-48)

The hostile, oracle-vs-Rust parity corpus lives in [`adversarial/`](adversarial/README.md)
and is run with `make adversarial` (or `python3 adversarial/run.py ...`); the
committed evidence artifact is [`reports/adversarial.json`](reports/adversarial.json).
The nightly `adversarial-corpus` job runs the full corpus against the pinned
oracles with `--gate`, accepting only explicit `tracked`/
`out-of-scope`/`deliberate-out-of-scope` dispositions and failing the build on
any unexpected divergence; the gated evidence artifact is uploaded as
`nightly-adversarial`. Checked-in evidence can be gated locally with
`python3 adversarial/run.py --gate-only reports/adversarial.json`.
It attacks the "Tested (proof pending)" claims with non-golden inputs against the
pinned oracles (carbon-relay-ng v1.5.23, go-carbon v0.19.1, Graphite-web 1.1.10,
graphite-api 1.1.3, Whisper 1.1.10) across all three components and the stack path.

Latest committed run (2026-12-18):

| Component | Cases | Pass | Divergence | Deliberate |
| --- | ---: | ---: | ---: | ---: |
| api (Graphite-web + graphite-api profiles) | 157 | 127 | 30 | 0 |
| cache | 10 | 10 | 0 | 0 |
| relay | 55 | 54 | 0 | 1 |
| stack | 12 | 12 | 0 | 0 |

The cache component was rerun for BRO-51/DEF-006; api, relay and stack results
are carried forward from the same-day full run (`rerun_note` in the evidence
artifact).

Every divergence has a disposition in [`adversarial/dispositions.json`](adversarial/dispositions.json).
Small divergences were fixed with regression tests in the affected components:
non-finite stored values no longer fail a render with 503, `scale`/`offset`/
`transformNull` canonical `%g` names, zero-width/reversed render windows,
Graphite-web `tags` maps (implicit `name` and function argument tags),
case-sensitive function lookup, Graphite-invalid duration units, go-carbon-rs
NUL/over-long metric-name drops and Whisper-path metric-name normalization
(empty dot segments, leading dot, and `/`; BRO-51, QA DEF-006; cache cases
`name-edge-dot-segments` and `name-edge-leading-dot-and-slash`), and
carbon-relay-rs destination matcher/option parsing (empty matcher values reject;
zero numeric options accepted). All relay
config and wire cases pass, including malformed pickle frames and spool outage
replay; the 50-line outage burst is an ADR 0005 deliberate difference. The
stack relay image is pinned to `carbon-relay-rs` main `ae3a8e7`, which includes
the BRO-56 / DEF-003 config-parity fix (`f56f220`), the BRO-61 `/readyz` work,
the BRO-214 value-level timer/histogram parity, and the BRO-236 VDC
documentation update (metrics/find and metrics/expand recorded as parity-tested;
no relay code change). `make relay-config-regression`
(`scripts/relay_config_regression.py`) launches the built image per config edge
and proves it rejects empty destination matcher values (`prefix=`,
`notPrefix=`, `sub=`, `notSub=`, `regex=`, `notRegex=`), accepts zero numeric
destination options the pinned oracle accepts, keeps `reconn=0` fail-fast, and
carries an `org.opencontainers.image.revision` label matching the Dockerfile
pin; it runs in both containerized CI jobs. BRO-49
aligned the render grid (leading nulls from the first aligned slot after
`from`, existing series over empty-data windows rendering the aligned null
grid, and `summarize` buckets spanning the aligned grid including empty and
trailing null buckets); the 26 api and 3 stack divergences it tracked now pass
against both pinned oracles.

Tracked divergences (affected README/proof-status rows remain **Partial**):

- **BRO-50** — render error/argument-handling edges (non-positive
  `movingAverage` windows, out-of-range `aliasByNode`, malformed/numeric
  targets, oracle 500 vs Rust 400 statuses, ATTime/timezone edges, legacy
  graphite-api `now-` quirk).

`maxDataPoints`/`noNullPoints` and non-JSON formats remain out of contract scope
(contract §6). Go-carbon config accept/reject edges are coordinated with BRO-32
and covered by the conformance config signals; multi-archive rollups remain
covered by the go-carbon-rs parity harness.

## Kubernetes / GitOps (opt-in)

Compose (`make up` / `make demo`) remains the default deployment. An optional
Kubernetes + Argo CD path for the local Talos demo cluster is documented in
[docs/gitops.md](docs/gitops.md) and
[docs/deploy/talos-gitops.md](docs/deploy/talos-gitops.md); its Application
contract is `deploy/k8s/overlays/local` on `main` into namespace `graphite`,
managed by the root app-of-apps in
`zerosoul13/talos-observability-stack` (`infrastructure/gitops/`).

On a local Talos cluster, the default `make k8s-up` builds the six
`localhost/brownfield/*:local` images, starts or reuses a local Docker registry
container (`graphite-rs-stack-registry`), pushes the images, configures each
Talos node's containerd registry mirror for `localhost` with
`talosctl patch machineconfig`, then applies the standalone base (all eight
workloads). It requires `docker` and `talosctl` on the host and a Talos network
gateway reachable from the nodes; reruns reuse the registry and skip the mirror
patch when the endpoint is already configured. The GHCR-backed
`deploy/k8s/overlays/local` overlay remains the alternative Talos path (six
stack workloads, platform Prometheus/Grafana in `monitoring`) via Argo CD or
`make k8s-up K8S_ARGS="--talos"`, needing public `ghcr.io`/`docker.io` access
and only ephemeral `emptyDir` storage (data is lost when pods are replaced).
See [docs/k8s.md](docs/k8s.md#talos-deployment-path-supported) for image-flow
details, overrides, requirements, PodSecurity settings, and troubleshooting.

## Cutover kit

Before switching an existing `go-carbon` / `graphite-api` / `carbon-relay-ng`
deployment, start with the **[cutover kit](docs/cutover/README.md)** — a
checklist plus runnable tools that surface unsupported or inert options before
cutover:

| Tool | Command | What it does |
| --- | --- | --- |
| Config compatibility auditor | `python3 scripts/audit_config.py <config>... [--json]` | Reads relay TOML, go-carbon TOML and legacy graphite-api YAML/Python configs and reports `accepted`, `mapped`, `inert` and `rejected` options with named errors; exits 1 on any rejection. |
| Go spool drain/replay | `python3 scripts/go_spool.py inspect <spool_dir>` / `replay ...` | Inspects `nsqd.DiskQueue` spool metadata/records and replays them to a Carbon plaintext endpoint before `carbon-relay-rs` starts (ADR 0002). |
| Runbooks | [shadow & rollback](docs/cutover/shadow-and-rollback.md), [retention & backfill](docs/cutover/clickhouse-retention-backfill.md) | Dual-run comparison, outage checks, rollback steps, and ClickHouse TTL/backfill alignment. |

```sh
python3 scripts/audit_config.py \
  deploy/carbon-relay/relay.ini \
  deploy/go-carbon/go-carbon.conf \
  signals/config-valid/go-carbon.conf
python3 scripts/go_spool.py inspect /var/spool/carbon-relay-ng
```

The starter configs, mixed fixtures and spool-format fixtures are exercised in
CI by `tests/test_cutover_audit.py` and `tests/test_cutover_spool.py`; see
[the cutover kit index](docs/cutover/README.md) for the full checklist and each
component README for current proof status.

## Architecture

```text
fixtures/golden/signals.json
          |
          | scripts/seed.py (Carbon plaintext TCP :2003)
          v
  +-------------------+       plaintext TCP         +----------------------+
  | carbon-relay      | ------------------------->  | ingest (go-carbon-rs)|
  | :2003 /metrics    |                             | TCP :2003 pickle:2004|
  | :9110             |                             | UDP :2003 /metrics   |
  +-------------------+                             | :9100                |
                                                    +----------+-----------+
                                                               | JSONEachRow
                                                               v
                                                  +----------------------+
                                                  | ClickHouse           |
                                                  | graphite.metrics     |
                                                  | HTTP :8123           |
                                                  | /metrics :9363       |
                                                  +----------------------+
                                                               ^
                                                               | SQL reads
                                                  +----------------------+
                                                  | graphite-api (Rust)  |
                                                  | /render /metrics/*   |
                                                  | HTTP :8080           |
                                                  | Prometheus :9112     |
                                                  +----------------------+
                                                               ^
                                                               | remote finder/fetch
                                                               | (msgpack)
                                                  +----------------------+
                                                  | graphite-web         |
                                                  | UI + Render API      |
                                                  | HTTP :8000 (internal)|
                                                  +----------------------+
                                                               ^
                                                  +----------------------+
                  Grafana Graphite datasource --- | graphite-web-exporter|
                                                  | proxy :8000          |
                                                  | /metrics :9113       |
                                                  +----------------------+
                                                               ^
                                                  +----------------------+
                                                  | Grafana :3000        |
                                                  | provisioned dashboards|
                                                  +----------------------+
                                                               ^
                                                  +----------------------+
  all seven targets ---- scrape ----------------->| Prometheus :9090     |
                                                  | 6h local TSDB        |
                                                  +----------------------+
```

`scripts/verify.sh` checks every arrow in that diagram. In addition, Grafana
Alloy (`alloy`, pinned `docker.io/grafana/alloy:v1.23.0`) collects host, process,
and (when a container socket is available) container metrics plus an independent
scrape of the five stack metric endpoints, and remote-writes them to
`Prometheus :9090` alongside Prometheus's seven direct contract scrape jobs plus
a direct `alloy` scrape job.

## Services and ports

All published host ports bind to `127.0.0.1` by default.

| Service | Image / build | Host port(s) | Role |
| --- | --- | --- | --- |
| `clickhouse` | `clickhouse/clickhouse-server:26.3.78.119` | `8123` HTTP, `9363` Prometheus metrics | Single-node metric store; table `graphite.metrics` |
| `ingest` | Build from `docker/go-carbon-rs.Dockerfile` (pinned `zerosoul13/go-carbon-rs` commit `eca3a0e`) | `2003/udp`, `2004`, `9100` | Native `go-carbon-rs` ingestion port (plaintext TCP/UDP + pickle, tag normalization, effective 24h retention, ClickHouse writer); write-aware `/readyz` gates container health; TCP ingress is internal behind the relay |
| `carbon-relay` | Build from `docker/carbon-relay.Dockerfile` (pinned `zerosoul13/carbon-relay-rs` commit `ae3a8e7`) | `2003/tcp`, `9110` | Native Go-carbon-relay-ng-compatible relay forwarding plaintext points to `ingest`; starts after ingest is healthy; Prometheus `/metrics`, liveness `/health`, and destination-aware readiness `/readyz` on `9110`; `/readyz` gates container health and turns 503 when `ingest` is unreachable |
| `graphite-api` | Build from `docker/graphite-api.Dockerfile` (pinned `zerosoul13/graphite-api-rs` commit `8f09afb`) | `8080`, `9112` | Rust Graphite query/render API backed by ClickHouse; starter contract functions, tags/`seriesByTag`, discovery; Prometheus `/metrics` on `9112` |
| `graphite-web` | Build from `docker/graphite-web.Dockerfile` (graphite-web 1.2.1-pre2, Django 4.2, Python 3.12) | internal `8000` | Graphite UI and Render API; reads metrics through the Rust Graphite API |
| `graphite-web-exporter` | Build from `deploy/graphite-web-exporter/Dockerfile` | `8000`, `9113` | Reverse proxy for graphite-web plus HTTP/function/latency/query-error Prometheus metrics and liveness probe |
| `prometheus` | `prom/prometheus:v3.13.7` | `9090` | Scrapes the seven contract stack targets plus Alloy, accepts Alloy's local remote-write, evaluates panel queries, 6-hour local retention |
| `grafana` | Build from `deploy/grafana/Dockerfile` (`grafana/grafana:13.3.3` plus pinned ClickHouse datasource plugin `4.26.0`) | `3000` | Provisioned Graphite, Prometheus, and ClickHouse datasources (ClickHouse via read-only `grafana` DB user) plus four dashboards: Graphite Golden Signals, Brownfield Stack Health, Brownfield System Health Overview, and ClickHouse Incoming Data |
| `alloy` | `docker.io/grafana/alloy:v1.23.0` | `12345` admin/health | Host (`node_*`), per-process CPU/RSS, and cAdvisor container metrics where a container socket is available; independent stack scrape remote-written to Prometheus; localhost-bound admin/health endpoint scraped as job `alloy` |

Build stages use `rust:1.100.1-bookworm` and `debian:bookworm-slim` for the Rust binaries and `python:3.12-slim-bookworm` for graphite-web.

## Prerequisites

- Podman with a working Compose provider (`podman-compose` or the `podman compose` provider in Podman 4.9+/5) **or** Docker with Compose v2 (`docker compose`). `make up`, `make down`, and `make build` auto-detect the first working command among `podman compose`, `docker compose`, `podman-compose`, and `docker-compose`; override it with `COMPOSE="..."` if needed.
- Rootless Podman needs a subordinate UID/GID range for your user in `/etc/subuid` and `/etc/subgid` (the stack runs images as non-root users, including `nobody`). `make up` checks this before starting containers and prints the exact host fix if the mapping is missing or too small. Rootless Podman Compose also needs working container-name DNS for the stack's internal service names (`clickhouse`, `ingest`, `graphite-api`, ...): install the standard `netavark` and `aardvark-dns` packages (`podman info --format '{{.Host.NetworkBackend}}'` should report `netavark`); `make up` warns when rootless Podman is still on the CNI backend.
- `make up` and `make build` build every locally built image explicitly before starting Compose, stop on the first failed build with the image name, exit status, and real build output (full log in `.run/build-<service>.log`), and verify all six `localhost/brownfield/*:local` images exist before containers start. If the container engine cannot be inferred from the selected Compose command, set `CONTAINER_ENGINE=podman` or `CONTAINER_ENGINE=docker`.
- `python3` 3.9 or newer on the host for the readiness, seed, and verification scripts. They use only the Python standard library.
- `make` is optional; the shell scripts work directly.
- Network access during the first run to pull container images (including the pinned ClickHouse Grafana plugin downloaded during the Grafana image build), build crate dependencies, and install graphite-web Python dependencies.
- Roughly 4 GB of RAM and 5 GB of free disk space for image builds and ClickHouse/Prometheus data.
- Linux with SELinux labels supported (the bind mounts use `:Z`). On non-SELinux hosts, remove `,Z` if your Compose provider objects to it.

## Quickstart

```bash
cp .env.example .env   # optional; edit credentials if desired
make up                # build and start everything, wait for health, then seed
make verify            # exits 0 only when every end-to-end check passes, including live ingestion
make ingest-smoke      # sends one fresh metric and proves it reaches ClickHouse, graphite-api, and Grafana
make clickhouse-dashboard-smoke  # executes every ClickHouse dashboard SQL panel on seeded + empty data
make readiness-check   # proves ingest and relay /readyz fail on faults and recover
make demo              # make up && make verify
make down              # remove containers by default; no volumes are deleted
```

`make up` prints which Compose command it selected. If none of `podman compose`, `docker compose`, `podman-compose`, or `docker-compose` works, it exits with install instructions instead of an opaque Podman flag error.

`make up` does not rely on `compose up --build`: `podman-compose` 1.0.6 ignores `podman build` failures and continues to `podman run`, where a missing local image surfaces later as a misleading `Trying to pull localhost/...` error. Instead, `scripts/up.sh` runs `scripts/build_local_images.py` with the matching container engine, aborts immediately on the first failed image with the real error and full log path, and checks every expected local image with `<engine> image inspect` before invoking `podman-compose ... up -d --no-build` (or `docker compose ... up -d --no-build`). `make build` uses the same gated builder. The `rootless-podman` workflow in `.github/workflows/rootless-podman.yml` exercises `make up`, `make verify`, `make clickhouse-dashboard-smoke`, `make ingest-smoke`, `make readiness-check` (HTTP readiness faults), and `make metric-smoke` on rootless Podman 4.3.1 with podman-compose 1.0.6.

Compose gates `ingest` on ClickHouse's healthcheck and `carbon-relay` on `ingest`'s healthcheck (`depends_on: condition: service_healthy`). The ClickHouse healthcheck probes `--host clickhouse` (the service address resolving to the container interface) rather than `127.0.0.1`, because the official entrypoint's temporary init server binds loopback only and would otherwise report healthy before ClickHouse is reachable from `ingest`.

`make demo` is gated in CI: the `rust-compose` job in `.github/workflows/conformance.yml` runs `make demo COMPOSE="docker compose"` from a clean checkout on every pull request and push to `main`, asserts the six `PASS` sections and `Verification passed.`, and tears down with `make down`. Hosted `ubuntu-24.04` runners do not provide a working rootless Podman service (their `podman compose` only delegates to the Docker Compose plugin and fails without `/run/user/.../podman/podman.sock`), so CI uses Docker Compose as the explicit proxy for the Podman-default quickstart; the Podman path stays manual, and the provider auto-detection order is unit-tested in `tests/test_compose_selection.py`. See the [showcase](docs/showcase.md#one-command-demo) for details and the runner's recorded providers.

The equivalent raw Compose flow is (use `docker compose` in place of `podman compose` if you use Docker):

```bash
podman compose -f compose.yaml up -d --build
python3 scripts/ready.py
python3 scripts/seed.py
./scripts/verify.sh
make ingest-smoke
make readiness-check
make down
```

To use a different Compose command or extra Compose files:

```bash
make up COMPOSE="podman compose" COMPOSE_FILES="-f compose.yaml"
make down COMPOSE="podman compose" COMPOSE_FILES="-f compose.yaml"
```

### Open the stack

- Grafana: <http://localhost:3000> (`admin` / `admin` by default, configurable in `.env`)
  - Folder **Brownfield** -> **Graphite Golden Signals** (home dashboard), **Brownfield Stack Health**, **Brownfield System Health Overview**, and **ClickHouse Incoming Data**
  - Graphite Golden Signals: <http://localhost:3000/d/graphite-golden/graphite-golden-signals> — plots only the seeded `golden.*` fixtures written by `scripts/seed.py` at stack start, not live load-test or other ingested traffic; the dashboard carries a note and links the live views below
  - Brownfield Stack Health: <http://localhost:3000/d/stack-health/brownfield-stack-health> — live Prometheus metrics (ingest/query throughput, scrape health)
  - Brownfield System Health Overview: <http://localhost:3000/d/system-health/brownfield-system-health-overview> — Grafana Alloy + Prometheus system-health overview (host/process/container resources, all-component health, core pipeline, Alloy remote-write targets)
  - ClickHouse Incoming Data: <http://localhost:3000/d/clickhouse-incoming/clickhouse-incoming-data> — live SQL over `graphite.metrics` (incoming rows, active metrics, recent rows)
- Grafana Alloy admin/health: <http://localhost:12345> (`/-/ready`, `/metrics`)
- graphite-web (through the exporter proxy): <http://localhost:8000>
  - Example: `http://localhost:8000/render?target=sumSeries(golden.gauge.*)&from=-30min&format=json`
- Rust Graphite API: `http://localhost:8080/render?target=sumSeries(golden.gauge.*)&from=-30min&format=json`
- Prometheus: <http://localhost:9090>
- Prometheus targets: <http://localhost:9090/targets>
- graphite-web exporter metrics: <http://localhost:9113/metrics>
- Relay metrics: <http://localhost:9110/metrics>
- Graphite API metrics: <http://localhost:9112/metrics>
- ClickHouse HTTP: `curl http://localhost:8123/ping`

## Golden-signal suite and drop-in contract

The current contract v0.1.0 lives in `docs/contract/drop-in.md`, with the exact starter function results in `docs/contract/functions.md`. The executable suite in `conformance/` and `signals/` is the shared oracle for the Rust ports, CI, and Lean proofs.

```bash
# Run all unit tests for the runner, adapters, smokes, and target validation
make suite-test

# One-command run against the pinned Graphite oracle (managed Compose lifecycle)
make conformance

# Run against this repository's Compose stack (managed lifecycle)
make stack-conformance

# Run the legacy graphite-api oracle profile (managed Compose lifecycle)
make legacy-conformance

# Run with the stack already up
python3 -m conformance run \
  --target targets/graphite-rs-stack.json \
  --no-lifecycle \
  --report reports/graphite-rs-stack.json

# Check pinned oracle consistency (matrix, contract, targets, Dockerfiles)
make oracle-pins

# Check component image pins match reviewed component mains/tags
make component-pins

# Check the Prometheus metric contract and workload counters (stack must be up)
make metric-smoke

# Check Lean 4 contract proofs
make proofs
```

`targets/graphite-rs-stack.json` declares the full starter capability set now: plaintext and pickle ingest, render, tags/`seriesByTag`, ClickHouse storage, and go-carbon-rs config checks. All 16 starter signals pass against the composed `go-carbon-rs` + `graphite-api-rs` + ClickHouse path in local evidence (`reports/local/go-carbon-rs.json`: 16 passed, 0 failed, 0 skipped) and in the containerized CI Compose stack ([green main run](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50169059541): 16 passed, 0 failed, 0 skipped). Do not call a component drop-in compatible until the applicable conformance signals pass and the Lean proof obligations are checked; the Lean model-level specification checks pass, while implementation-refinement proofs remain future work for every clause except `DROP-CFG-02` (`refines_DROP_CFG_02`), so the ports stay labelled partial/unproven. See `docs/conformance-suite.md` for the runner, fixtures, targets, reports, and CI details. See [`docs/qa-regression-gate.md`](docs/qa-regression-gate.md) for the QA defect-regression artifact map.

Pinned oracles are tracked in `oracles/pins.json` and [docs/oracle-matrix.md](docs/oracle-matrix.md); `make oracle-pins` and the `oracle-pins` CI job fail on silent pin drift. Component image pins in `docker/*.Dockerfile` are enforced against the reviewed component main/tag by `component-pins.json`, `make component-pins`, and the `component-pins` jobs in PR and nightly CI; see [docs/component-pin-freshness.md](docs/component-pin-freshness.md) and [`docs/release-gate.md`](docs/release-gate.md). The nightly drift watch (`.github/workflows/nightly-drift-watch.yml`) runs the `graphite-web` and `graphite-api` oracle profiles, the Rust stack target, and component oracle parity, retains reports on the `nightly-reports` branch, and opens or updates a `drift-watch` GitHub issue with diffs on regression or upstream pin drift. Oracle pin changes require contract review, an ADR, and an updated matrix; see [docs/nightly-drift-watch.md](docs/nightly-drift-watch.md) and [ADR 0001](docs/adr/0001-nightly-parity-drift-watch-and-oracle-pins.md). The scheduled always-on regression (`.github/workflows/always-on-regression.yml`, daily 06:37 UTC) runs the full Compose stack through golden signals, zero-rejection write path, broad-query budget, and pinned-oracle parity, uploads one red/green artifact, auto-files a defect on red, and evaluates golden-signal alert rules (`deploy/prometheus/alerts.yml`) that route S1/S2 defects straight to a fix task via `scripts/alert_triage.py`; see [docs/always-on-regression.md](docs/always-on-regression.md).

## Seed and verify flow

### Golden fixtures

- `fixtures/golden/signals.json` contains four metrics (`golden.counter.requests`, `golden.counter.errors`, `golden.gauge.cpu`, `golden.gauge.memory`), each with 20 points at a 60-second step.
- `fixtures/golden/functions.json` contains 12 Graphite targets with expected series names and values: `alias`, `scale`, `offset`, `sumSeries`, `averageSeries`, `maxSeries`, `minSeries`, `derivative`, `nonNegativeDerivative`, `divideSeries`, `movingAverage`, and wildcard `sumSeries`.

### `scripts/seed.py`

1. Aligns a 20-point window to the current minute: `base = floor(now / 60) * 60 - 19 * 60`, `until = base + 20 * 60`.
2. Synchronously deletes any existing rows for the four `golden.*` series only. This keeps repeated seeds deterministic because Graphite's `movingAverage` intentionally prefetches points before the requested window. Other metrics are untouched.
3. Sends 80 Carbon plaintext lines (`metric value timestamp`) to `127.0.0.1:2003`.
4. Waits until ClickHouse reports exactly 80 rows for that window and metric set using `FINAL` (deduplicating `ReplacingMergeTree` rows).
5. Writes the window and fixture hash to `.run/seed-window.json` for `verify.py`.

Host-side overrides: `CARBON_HOST`, `CARBON_PORT`, `SEED_TIMEOUT_SECONDS`, `CARBON_TIMEOUT_SECONDS`, and `CLICKHOUSE_URL` / `CLICKHOUSE_USER` / `CLICKHOUSE_PASSWORD`.

### `scripts/ready.py`

Polls all service health endpoints concurrently: ClickHouse `/ping`, ingest `/readyz`, carbon-relay `/readyz`, Graphite API `/readyz`, graphite-web `/metrics/find` through the exporter proxy, exporter `/healthz`, Prometheus `/-/ready`, Grafana `/api/health`, and Alloy `/-/ready`. It times out after `READY_TIMEOUT_SECONDS` (default 240 seconds).

### `scripts/verify.sh` / `scripts/verify.py`

`verify.sh` exits `0` only when all six checks pass:

1. **ClickHouse**: the seeded window contains all 80 goldens rows, no extra golden rows, and every value matches the fixture.
2. **Rust Graphite API**: `/readyz` is healthy, `/metrics/index.json` and `/metrics/find` expose all golden metrics, and all 12 function targets match expected names, timestamps, and values.
3. **graphite-web**: metric discovery and all 12 function targets match end to end through graphite-web and the remote Rust API.
4. **Prometheus**: all eight expected targets (`prometheus`, `carbon-relay-rs`, `go-carbon-rs`, `graphite-api-rs`, `clickhouse`, `graphite-web`, `grafana`, and `alloy`) are `up`; Alloy `/-/ready` returns 200; Alloy remote-write jobs (`alloy-host`, `alloy-processes`, `alloy-containers`, `alloy-rust-stack`) report up; and the core ingestion, relay, ClickHouse write, Graphite function, HTTP traffic/latency, query-error, `graphite_web_up`, and Alloy host/process (plus container when a socket is available) metrics are reporting with the expected pipeline counters.
5. **Grafana**: `/api/health` is green, the Graphite, Prometheus, and ClickHouse datasources report `OK` from their health endpoints, all four dashboards are provisioned from files, and every queryable panel returns data from `/api/ds/query`. Graphite panels use the explicit seeded window; Prometheus panels use `now-30m` and are polled while rate windows fill; the system-health dashboard is validated for its `datasource` template variable and zero hardcoded Prometheus uids, resolved against Grafana's Prometheus datasource, and its container panels are skipped with a summary note only when no container socket is detected; ClickHouse panels are checked for the `datasource` template variable and zero hardcoded datasource refs, resolve that variable against Grafana's ClickHouse datasource list, use `now-6h`, interpolate the `metric_filter` text-box default, and assert their expected SQL result columns.
6. **Live ingestion**: a fresh unique metric is sent over the documented Carbon plaintext TCP path (`127.0.0.1:2003` -> `carbon-relay` -> `ingest:2003` -> ClickHouse) and must be stored in ClickHouse with the exact values, returned by `graphite-api` `/render`, and returned by Grafana's provisioned Graphite datasource through `/api/ds/query`.

The verification output is one `PASS` or `FAIL` line per section followed by `Verification passed.` or `Verification failed.`

### `scripts/ingestion_smoke.py` and `scripts/readiness_gate_check.py`

`make ingest-smoke` runs `scripts/ingestion_smoke.py`. It sends three aligned points for a unique `brownfield.ingest_smoke.<ms>` metric over Carbon TCP port 2003, polls ClickHouse directly for the rows (default 15s budget, tiny compared with the 5s Prometheus scrape interval plus flush), then asserts the series and exact values are visible through `graphite-api` `/render` and Grafana `/api/ds/query`, and that Grafana's provisioned Graphite datasource tag autocomplete (`tags/autoComplete/tags` and `tags/autoComplete/values` through the datasource proxy) succeeds and includes the fresh metric. When rows do not land it exits nonzero with a loud `FAIL ingestion-smoke` line and includes ingest `/readyz` diagnostics, so "all containers healthy but zero ingestion" cannot pass silently. An optional JSON report is written with `--report`.

`make readiness-check` runs `scripts/readiness_gate_check.py`. It injects three faults and asserts recovery without restarting the affected process: (1) `compose stop clickhouse` must turn ingest `/readyz` to HTTP 503 (and, with `--require-container-health` on Docker Compose, container health to `unhealthy`), then `compose start clickhouse` must restore 200/healthy; (2) renaming `graphite.metrics` (so a shallow `SELECT 1` would still succeed) must turn both ingest and graphite-api `/readyz` to 503/unhealthy, and renaming it back must restore 200/healthy on both; (3) `compose stop ingest` must turn carbon-relay `/readyz` to 503 (and the carbon-relay container health to `unhealthy`) while carbon-relay `/health` stays 200 as liveness, then `compose start ingest` must restore 200/healthy and reconnect the relay destination; finally a fresh metric must flow through the ingestion smoke path. The Docker `rust-compose` CI job runs it with `--require-container-health`; the rootless Podman job runs it over HTTP. ClickHouse and carbon-relay container healthchecks use `retries: 5` so a healthy container is marked unhealthy within roughly 15-20s of a real failure instead of remaining green for two minutes; carbon-relay `/readyz` is 503 only while a configured TCP destination is disconnected (see the relay README for the policy).

### ClickHouse incoming-data dashboard and `scripts/clickhouse_dashboard_smoke.py`

The provisioned **ClickHouse Incoming Data** dashboard (`uid: clickhouse-incoming`, <http://localhost:3000/d/clickhouse-incoming/clickhouse-incoming-data>) is deployed into Grafana by the stack (`make up` / `make demo`) and reads click data live over HTTP through the provisioned ClickHouse datasource (type `grafana-clickhouse-datasource`, plugin `4.26.0` pinned in `deploy/grafana/Dockerfile`). Every panel and query target resolves its datasource through the dashboard template variable `datasource` (label **ClickHouse datasource**, type `datasource`, plugin `grafana-clickhouse-datasource`), which lists all ClickHouse datasources and auto-selects the provisioned one; no ClickHouse datasource uid or name is hardcoded in the dashboard JSON. The datasource uses the least-privilege ClickHouse user `grafana`, created by `deploy/clickhouse/init/002-grafana-user.sh` with `SELECT` on `graphite.*`, `system.parts`, and `system.tables` only (no write/DDL grants). The dashboard defaults to `now-6h`, refreshes every 10s, and has 20 panels (19 SQL panels plus a cover text panel):

- **Win highlights (live SQL):** compression ratio, on-disk bytes, and uncompressed bytes from `system.parts`; unique `(metric, timestamp)` points, raw rows, and distinct metrics in the selected window.
- **Freshness/lag:** ingest lag `now() - max(received_at)`, latest `received_at`, latest timestamp age, and latest metric timestamp.
- **Volume and cardinality:** rows received per second (by `received_at`), unique points per minute (deduplicated by `metric, timestamp` on the event timestamp), active metrics, and new metrics (first seen in the selected window within a bounded 30-day lookback).
- **Tables:** top 15 metrics by unique points, 50 most recently received rows, a case-insensitive metric lookup table driven by the `metric_filter` text-box variable (LIMIT 25), live storage/parts metadata, and table definition/retention TTL read from `system.tables`.

**What the wins prove, honestly:** this is a *showcase capability*, not a new drop-in contract claim. It shows that incoming data, per-window totals, freshness, cardinality, and table storage/compression metadata are directly queryable in one SQL table instead of a Whisper file-per-metric tree, and that the 30-day TTL is declarative and readable from metadata. Every displayed value is computed by live SQL — no benchmark numbers are hard-coded. Caveats are stated in the dashboard itself: the demo stack is single-node with a tiny seeded dataset (80 golden points), so live compression ratios on tiny parts can be below 1×; `ReplacingMergeTree(received_at)` does not guarantee exact read-time deduplication until background merges collapse duplicates (`count()` counts stored rows, `uniqExact(metric, timestamp)` counts unique points, and wide scans avoid `FINAL`); "new metrics" is bounded to the retained 30-day window. Measurements comparing Rust+ClickHouse with a Whisper baseline live in `docs/showcase.md` and are host-specific, not claims about the demo dataset.

`make clickhouse-dashboard-smoke` runs `scripts/clickhouse_dashboard_smoke.py`. It validates the dashboard JSON — including that the `datasource` template variable exists, every panel/target reference uses `${datasource}`, and zero hardcoded ClickHouse datasource uid/name references remain — plus datasource provisioning, pinned plugin Dockerfile, init script, and Compose wiring; discovers provisioned ClickHouse datasources from Grafana `/api/datasources`, resolves the variable to them, checks live datasource health and the provisioned dashboard; executes every one of the 19 SQL panel queries through Grafana `/api/ds/query` against seeded data; exercises `metric_filter` interpolation with a real term; proves the `grafana` DB user is read-only (`SELECT` succeeds, `CREATE TABLE` is denied); and creates a temporary empty table (same schema) to rerun every panel query in the empty state, asserting HTTP 200 and expected columns (or zero rows for list/time-series panels) without errors. The smoke and unit tests also exercise a renamed provisioned datasource uid and multiple ClickHouse datasources to prove variable resolution does not depend on the literal `clickhouse` uid. `--report <path>` writes a JSON summary; `--skip-empty` and `--skip-readonly-check` exist for narrow diagnostics. It is wired into the `rust-compose` and rootless Podman CI jobs, where the stack provisions and exercises the dashboard live, and unit tests live in `tests/test_clickhouse_dashboard.py`.

### Grafana Alloy and the system-health overview (BRO-189)

The default `make up` / `make demo` stack runs pinned
`docker.io/grafana/alloy:v1.23.0` alongside Prometheus (`make persist-up` carries
it too). `deploy/alloy/config.alloy` configures:

- **Host metrics** via `prometheus.exporter.unix` (`/rootfs`, `/host/proc`, host
  `/sys` read-only) remote-written as job `alloy-host` / target job
  `integrations/unix` (`node_*` CPU, memory, disk, filesystem, network, load).
- **Per-process CPU and RSS** via `prometheus.exporter.process` for each stack
  service (`alloy-processes` / `integrations/process`).
- **Container CPU and memory** via `prometheus.exporter.cadvisor`
  (`alloy-containers` / `integrations/cadvisor`) using `CONTAINER_SOCKET`
  (default `unix:///var/run/docker.sock` inside Alloy; the host `/run` is
  mounted read-only so the Docker socket and rootless Podman's
  `/run/user/<uid>/podman/podman.sock` are visible). When the socket is absent
  the collector degrades cleanly: Alloy stays up and the container panels show
  no data rather than crashing or inventing series.
- **Independent stack scrape** (`alloy-rust-stack`) of the five stack HTTP
  metric endpoints, remote-written to `http://prometheus:9090/api/v1/write`
  (the base Prometheus already enables its remote-write receiver).
- Prometheus keeps its seven direct contract scrape jobs unchanged and adds job
  `alloy` on `alloy:12345`; Alloy's admin/health listener is published only on
  `127.0.0.1:12345`.

The provisioned **Brownfield System Health Overview** dashboard
(`uid: system-health`, <http://localhost:3000/d/system-health/brownfield-system-health-overview>,
`now-30m`, refresh `10s`) shows every component's up/down scrape health
(Prometheus, Alloy, carbon-relay-rs, go-carbon-rs/`ingest`, graphite-api-rs,
ClickHouse, graphite-web/exporter, Grafana), Alloy host/process/container
resources, the core ingest→relay→ClickHouse→query pipeline, and Alloy
self-scrape/remote-write target health. Its panels resolve the provisioned
Prometheus datasource through a `datasource` template variable (no hardcoded
datasource uid).

`make verify` and `make metric-smoke` require Alloy readiness, the `alloy`
target, all four Alloy remote-write jobs, and host/process series; container
series are asserted when a Docker-compatible socket exists (Docker Compose and
the `rootless-podman` CI job, which starts `podman system service` and exports
`CONTAINER_SOCKET`) and reported as skipped otherwise (`ALLOY_CONTAINER_METRICS=1`
or `=0` overrides detection). Static and unit coverage lives in
`tests/test_alloy_system_health.py`. This is operational observability only and
does not upgrade any proof or capability claim (VDC stays at 2.2%, 1 of 46).

## Persistence and teardown

Default mode uses `compose.yaml` only. Nothing survives container removal except files in the repository; `make down` removes containers and the Compose network and does not delete volumes.

Persistent mode is opt-in through `compose.persist.yaml`:

```bash
make persist-up       # same flow as make up, with named volumes
make persist-down     # stop/remove containers, keep named volumes
make down-volumes     # stop/remove containers AND delete named volumes (destructive)
```

Persistent mode adds named volumes for:

- ClickHouse data and logs
- graphite-web state (SQLite database and logs)
- Grafana state
- Prometheus TSDB

`make down-volumes` is the only target that removes volumes. It is intentionally explicit because it destroys ClickHouse metrics and Grafana state.

ClickHouse init scripts run on every start (`CLICKHOUSE_ALWAYS_RUN_INITDB_SCRIPTS=1`). The schema script (`CREATE DATABASE/TABLE IF NOT EXISTS`) and `002-grafana-user.sh` (`CREATE USER IF NOT EXISTS`, `ALTER USER ... IDENTIFIED`, idempotent `GRANT SELECT ...`) are safe with persistent volumes and existing volumes after container restarts without recreating data. The Grafana ClickHouse plugin is installed under `/usr/share/grafana/plugins` (via `GF_PATHS_PLUGINS`) rather than `/var/lib/grafana/plugins`, so the persistent `grafana-data` volume cannot shadow the pinned plugin on existing volumes.

## Opt-in Kubernetes packaging (BRO-196)

Compose stays the default and unchanged. An optional Kustomize package under
`deploy/k8s/` deploys all eight stack services (ClickHouse StatefulSet plus
Deployments for ingest, carbon-relay, graphite-api, graphite-web,
graphite-web-exporter, Prometheus, Grafana), probes from the existing health
endpoints, optional PVC persistence, optional NodePort access, and local-only
Secrets:

```bash
make k8s-render                         # print rendered manifests, no cluster calls
make k8s-secrets                        # create/check local secret values (mode 0600)
make k8s-observability-secret           # mirror ClickHouse grafana password to monitoring/clickhouse-grafana
make k8s-up                             # apply, wait for rollout
make k8s-up K8S_ARGS="--persist"        # optional PVC overlay
make k8s-up K8S_ARGS="--nodeport"       # optional NodePort services
make k8s-up K8S_ARGS="--talos"          # Talos: apply deploy/k8s/overlays/local (GHCR images)
make k8s-port-forward                   # localhost access to UI/API/ingest/metrics
make k8s-status
make k8s-down
make k8s-down K8S_ARGS="--talos"        # Talos: delete the same overlay
```

Secrets are generated into the gitignored `deploy/k8s/.local-secrets.env`
(mode `0600`) and applied as `graphite-secrets` in namespace `graphite`; no
plaintext Secret is committed. ConfigMaps are generated from the existing
`deploy/` files so the Compose and Kubernetes paths share one source of truth.
`deploy/k8s/overlays/local` is the Argo CD/GitOps overlay: it consumes G3's
`images.env` GHCR digest ledger and runs no stack-local Prometheus/Grafana
(platform observability owns that layer). See [docs/k8s.md](docs/k8s.md) for prerequisites (including loading the
standalone `localhost/brownfield/*:local` images into a non-Talos cluster),
access ports, G5 `monitoring/clickhouse-grafana` secret setup, and smoke
checks. Grafana Alloy and Alertmanager are not part of the eight-service
Kubernetes package.

### Talos deployment path (supported)

Talos nodes cannot pull `localhost/brownfield/*:local` from the host directly.
Two supported paths work:

- **Default `make k8s-up` (local images):** builds the six local images, starts
  or reuses a local registry container (`graphite-rs-stack-registry`, default
  `docker.io/library/registry:2` on host port 5000 or an ephemeral port),
  pushes `localhost:<port>/brownfield/*:local`, and configures each node's
  containerd `localhost` registry mirror to the host gateway
  (`http://<talos-network-gateway>:<port>`) via `talosctl patch machineconfig`.
  It then applies the standalone base with all eight workloads. Requires
  `docker` and `talosctl` (and a Talos Docker network gateway reachable from
  the nodes). Reruns are idempotent: the registry is reused and the mirror is
  not patched again when the endpoint is already present. Override the engine
  with `K8S_IMAGE_ENGINE`/`K8S_REGISTRY_ENGINE`, the registry with
  `K8S_REGISTRY_CONTAINER`/`K8S_REGISTRY_IMAGE`/`K8S_REGISTRY_PORT`/
  `K8S_REGISTRY_HOST`, and skip rebuild/push with `K8S_SKIP_IMAGE_BUILD=1` /
  `K8S_SKIP_IMAGE_PUSH=1`; `TALOSCTL`, `TALOS_CONTEXT`, and `TALOS_ENDPOINTS`
  select the Talos CLI/config/endpoint.
- **GHCR overlay (`--talos` or Argo CD):** `deploy/k8s/overlays/local` uses
  `ghcr.io/zerosoul13/*` digests from
  `deploy/k8s/overlays/local/images.env` (public GHCR; outbound network access
  to `ghcr.io` plus `docker.io` for `clickhouse/clickhouse-server`). No
  `make build` or image loading on nodes is needed. Argo CD is the recommended
  deployer; `make k8s-up K8S_ARGS="--talos"` applies the same overlay directly.
- **Storage:** ephemeral `emptyDir` only; no StorageClass or PVC is required or
  used. ClickHouse data is lost when its pod is replaced. `--persist` is a
  standalone-base overlay that needs a default StorageClass and locally loaded
  images, so it cannot be combined with `--talos`.
- **Workloads:** the six stack services only (ClickHouse StatefulSet plus
  ingest, carbon-relay, graphite-api, graphite-web, graphite-web-exporter
  Deployments); Prometheus and Grafana are owned by the Talos platform
  observability layer in namespace `monitoring`.
- **PodSecurity:** every workload sets a restricted-compliant securityContext
  (non-root UID/GID matching the image, `seccompProfile: RuntimeDefault`,
  `allowPrivilegeEscalation: false`, `drop: [ALL]`), so Talos's default
  `restricted` warnings are clear even if the namespace enforces restricted.
- **Node sizing:** give each local Talos Docker node at least 8 GiB RAM and
  4 CPUs. Kubernetes advertises the WSL host's memory while Docker caps the node
  container, so the default 2 GiB node containers let the scheduler
  oversubscribe the single untainted worker (ClickHouse alone allows 2Gi, plus
  platform monitoring, Argo CD, and kube-system pods) and every probe starts
  timing out. `talos-observability-stack` now creates nodes with
  `--memory 8192 --memory-workers 8192 --cpus 4 --cpus-workers 4` (override with
  `TALOS_MEMORY`, `TALOS_MEMORY_WORKERS`, `TALOS_CPUS`, `TALOS_CPUS_WORKERS`);
  recreate an existing smaller cluster with `make destroy-infra && make
  deploy-infra` from `talos-observability-stack`. Also allow at least 16 GB RAM
  and 8 CPUs for Docker/WSL2 when running both nodes and the platform stack.
- **Secrets and startup order:** `make k8s-up K8S_ARGS="--talos"` creates
  `graphite-secrets` automatically; on the Argo CD path, pre-create it in
  namespace `graphite` before the first sync (pods otherwise stay in
  `CreateContainerConfigError`). ClickHouse must become Ready first; ingest,
  carbon-relay, and graphite-api retry or fail probes until it does, which is
  expected on a fresh sync.
- **Rollout failures:** `make k8s-up` fails fast when a node is NotReady and
  prints pods and events when a rollout times out. If replacements are Pending
  and old pods are Terminating, inspect `kubectl get nodes -o wide` and
  `kubectl -n graphite describe pod <name>` first; see
  [docs/k8s.md](docs/k8s.md#troubleshooting).
- **Recreating the cluster:** `make destroy-infra && make deploy-infra` in
  `talos-observability-stack` wipes the platform observability stack, Argo CD,
  the Graphite stack, and all `emptyDir` data, and creates only an empty
  cluster. Re-run `make bootstrap` (or `make deploy-observability`) for the
  platform layer, then `make k8s-up K8S_ARGS="--talos"` (or re-create
  `graphite-secrets` and re-run `make gitops-bootstrap`) for the stack. A fresh
  ClickHouse has no rows until data is ingested or seeded; see
  [docs/k8s.md](docs/k8s.md#recreated-cluster-queries-return-empty-results-or-nothing-answers).

## Configuration

Copy `.env.example` to `.env` to override defaults:

| Variable | Default | Used by |
| --- | --- | --- |
| `CLICKHOUSE_USER` | `brownfield` | ClickHouse, ingest, Graphite API, host scripts |
| `CLICKHOUSE_PASSWORD` | `brownfield-demo` | ClickHouse, ingest, Graphite API, host scripts |
| `CLICKHOUSE_GRAFANA_HOST` | `clickhouse` | Grafana ClickHouse datasource host (compose network) |
| `CLICKHOUSE_GRAFANA_PORT` | `8123` | Grafana ClickHouse datasource HTTP port |
| `CLICKHOUSE_GRAFANA_USER` | `grafana` | Read-only ClickHouse user used by the Grafana datasource |
| `CLICKHOUSE_GRAFANA_PASSWORD` | `grafana-demo` | Password for the read-only Grafana ClickHouse user (demo default; override in `.env`) |
| `GRAFANA_ADMIN_USER` | `admin` | Grafana, host verification |
| `GRAFANA_ADMIN_PASSWORD` | `admin` | Grafana, host verification |
| `CONTAINER_SOCKET` | `unix:///var/run/docker.sock` | Docker-compatible API endpoint inside Alloy for cAdvisor container metrics (rootless Podman: `unix:///var/run/user/<uid>/podman/podman.sock` with `podman system service` running) |
| `ALLOY_URL` | `http://127.0.0.1:12345` | Host readiness/verification URL for Alloy |
| `ALLOY_CONTAINER_METRICS` | auto | `1` requires Alloy container metrics in `verify.py`/`metric_smoke.py`; `0` skips them even when a socket exists |

The Compose schema is fixed to database `graphite` and table `metrics`, matching `deploy/clickhouse/init/001-schema.sql`. To change either name, update the schema script and the `CLICKHOUSE_DATABASE` / `CLICKHOUSE_TABLE` values on both the `ingest` and `graphite-api` services in `compose.yaml`. The Rust services validate these as simple SQL identifiers.

Drop-in configuration files are mounted read-only from:

- `deploy/clickhouse/init/001-schema.sql` - `graphite.metrics` schema, `ReplacingMergeTree(received_at)`, `ORDER BY (metric, timestamp)`, 30-day TTL
- `deploy/clickhouse/init/002-grafana-user.sh` - idempotent read-only `grafana` user creation and `SELECT` grants for `graphite.*`, `system.parts`, and `system.tables`
- `deploy/clickhouse/config.d/listen.xml` - listen on all container interfaces
- `deploy/clickhouse/config.d/prometheus.xml` - ClickHouse Prometheus endpoint on port 9363
- `deploy/go-carbon/go-carbon.conf` - go-carbon-rs configuration (starter go-carbon shape plus `[clickhouse]`, `[prometheus]`, UDP, and served-by-BRO-4 `[carbonserver]` note), with `storage-schemas.conf` (`60s:24h`) and `storage-aggregation.conf`
- `deploy/graphite/local_settings.py` - remote finder/fetch against `GRAPHITE_API_URL` with msgpack
- `deploy/graphite/graphTemplates.conf`, `deploy/graphite/dashboard.conf` - Graphite UI configuration
- `deploy/prometheus/prometheus.yml` - seven contract scrape targets plus the `alloy` monitoring job
- `deploy/alloy/config.alloy` - base-stack Alloy collectors (host, process, cAdvisor, stack scrape) and local remote-write to Prometheus
- `deploy/carbon-relay/relay.ini` - relay listeners, destination route, and Prometheus address
- `deploy/graphite-web-exporter/` - graphite-web reverse proxy, Prometheus exporter, and unit tests
- `deploy/grafana/Dockerfile` - `grafana/grafana:13.3.3` plus pinned ClickHouse datasource plugin `4.26.0` baked in at build time
- `deploy/grafana/provisioning/datasources/datasources.yml` - Graphite, Prometheus, and read-only ClickHouse datasource provisioning
- `deploy/grafana/provisioning/dashboards/dashboards.yml` - dashboard file provider
- `deploy/grafana/dashboards/graphite-golden.json` - 12-panel golden-signal dashboard over the seeded `golden.*` fixtures, plus an explanatory text panel linking the live dashboards
- `deploy/grafana/dashboards/stack-health.json` - 23-panel Prometheus stack health dashboard
- `deploy/grafana/dashboards/system-health.json` - 32-panel Brownfield System Health Overview dashboard (`uid: system-health`, Alloy + Prometheus + pipeline health)
- `deploy/grafana/dashboards/clickhouse-incoming.json` - 20-panel (19 SQL + 1 cover text) ClickHouse incoming-data dashboard (`uid: clickhouse-incoming`)
- `deploy/kustomization.yaml`, `deploy/k8s/base/`, `deploy/k8s/overlays/local/`, `k8s/overlays/` - opt-in Kubernetes Kustomize base (`deploy/k8s/base/kustomization.yaml`), Argo CD local images overlay, PVC and NodePort overlays; `scripts/k8s.sh`/`scripts/k8s.py` drive render/up/down/secrets/observability-secret/status/port-forward
- `docs/metrics-contract.md`, `docs/coverage.md` - shared metric contract and coverage/proof notes

Rust service settings (environment variables):

| Variable | Default | Service |
| --- | --- | --- |
| `CLICKHOUSE_URL` | `http://clickhouse:8123` (compose) | ingest, graphite-api |
| `CLICKHOUSE_DATABASE` / `CLICKHOUSE_TABLE` | `graphite` / `metrics` | ingest, graphite-api |
| `CLICKHOUSE_USER` / `CLICKHOUSE_PASSWORD` | `brownfield` / `brownfield-demo` | ingest, graphite-api |
| `GO_CARBON_CLICKHOUSE_*` | optional specific overrides for the five variables above | ingest |
| `HTTP_ADDR` | `0.0.0.0:8080` | graphite-api (go-carbon-rs listeners are configured in `deploy/go-carbon/go-carbon.conf`) |
| `PROMETHEUS_ADDR` | `0.0.0.0:9112` (compose) | graphite-api |
| `DEFAULT_STEP_SECONDS` / `MAX_RANGE_SECONDS` | `60` / `2678400` | graphite-api |

The `ingest` service is configured by the mounted go-carbon TOML file rather than
per-listener environment variables. It keeps the `CLICKHOUSE_*` environment
contract through go-carbon-rs's documented ClickHouse env mapping; TCP 2003
(plaintext), pickle 2004, UDP 2003, `/readyz`, and `/metrics` on 9100 come from
`deploy/go-carbon/go-carbon.conf`.

Host scripts accept `CLICKHOUSE_URL`, `INGEST_URL`, `CARBON_RELAY_URL`, `GRAPHITE_API_URL`, `GRAPHITE_API_METRICS_URL`, `GRAPHITE_WEB_URL`, `GRAPHITE_WEB_METRICS_URL`, `PROMETHEUS_URL`, and `GRAFANA_URL` if you change host port mappings.

## Interim components and swap-in seams

### Ingesting metrics (BRO-3 port wired)

`ingest` builds and runs the native Rust `go-carbon-rs` port from pinned commit
`eca3a0e` (`docker/go-carbon-rs.Dockerfile`, `GO_CARBON_RS_REF`). It reads the
classic go-carbon TOML shape from `deploy/go-carbon/go-carbon.conf` and
`storage-schemas.conf` (`60s:24h`), accepting plaintext TCP (lines forwarded by
`carbon-relay`), plaintext UDP on host port 2003, and framed pickle on host port
2004. It normalizes tags, enforces the effective 24-hour retention window at
ingest, aligns points to the 60-second schema, batches rows to ClickHouse
(`graphite.metrics`, `ReplacingMergeTree(received_at)`), and exposes
`/healthz`, write-aware `/readyz`, and Prometheus `/metrics` on port 9100 using
the stable `brownfield_ingest_*` contract. `/readyz` returns `200` only when
the schema is ready, the latest ClickHouse flush succeeded, and the configured
table is reachable; otherwise it returns `503` with a `not ready: <reason>`
body and recovers automatically after the next successful flush.

Documented differences from a stock go-carbon deployment (also in the
`go-carbon-rs` README):

- `[carbonserver]` is accepted so the starter config runs unmodified, but
  go-carbon-rs does not serve port 48080; Graphite query/render HTTP APIs are
  provided by `graphite-api`. A named `carbonserver.enabled` warning is emitted
  when enabled ([go-carbon-rs ADR 0001](https://github.com/zerosoul13/go-carbon-rs/blob/main/docs/adr/0001-inert-go-carbon-config-exclusions.md)).
- `[whisper] aggregation-file` is parsed and applied for multi-archive schemas:
  go-carbon-rs materializes go-whisper-compatible lower-archive rollups in
  `<table>_rollups` (`DROP-STO-03`), while raw rows stay in `<table>`. The
  starter stack schema is single-archive (`60s:24h`), so it produces no rollup
  rows; query-time functions also operate on raw rows.
- `tagdb-*` sync, Whisper persister options, `[dump]`, and `[[logging]]` are
  accepted for compatibility with named warnings; `[persister]` and
  `rewriter`/`rewriters` are rejected with named startup errors. See
  [go-carbon-rs ADR 0001](https://github.com/zerosoul13/go-carbon-rs/blob/main/docs/adr/0001-inert-go-carbon-config-exclusions.md).
- Deliberate pickle edge-case differences (negative integer and negative
  timestamp) and the sorted retention-boundary behavior are recorded in the
  go-carbon-rs oracle parity report.
- Prometheus metric names follow the Brownfield `brownfield_ingest_*` contract,
  not upstream go-carbon Prometheus names.

`crates/ingest`, `crates/graphite-api`, and `docker/ingest.Dockerfile` remain
in the repository for historical reference only; they are excluded from the
root Cargo workspace and are not built, deployed, or validated in CI. Active
Rust code is built and tested in the pinned component repositories (see
`crates/README.md`).

`carbon-relay` runs the native `carbon-relay-rs` binary in front of TCP ingestion, built from pinned commit `ae3a8e7` (includes BRO-48 `f56f220` config parity, BRO-61 `/readyz`, BRO-63 local test prerequisites, and BRO-214 timer/histogram value parity; BRO-56 / DEF-003): it accepts plaintext points on host port 2003, forwards them to `ingest:2003`, and exposes native Prometheus metrics, liveness `/health` and destination-aware readiness `/readyz` on port 9110. `/readyz` returns `200` only while the relay holds an open connection to `ingest:2003`; when ingest stops it returns `503` (`not ready: storage_ingest_2003: destination disconnected`) and returns `200` after reconnect, while `/health` stays `200`. The Compose healthcheck probes `/readyz`. It does not replace the ClickHouse writer. UDP ingress bypasses the relay so the existing UDP path remains available.

### Querying and rendering (BRO-4)

`graphite-api` is built from `docker/graphite-api.Dockerfile`, which clones and
compiles `zerosoul13/graphite-api-rs` at pinned commit
`8f09afba7fe1658564c8ed9ca5960e4519b44e4a`. It implements the approved
drop-in contract v0.1.0 query/render/tag surface:

- `GET /render` with repeated `target`, `from`, `until`, `format` (`json`,
  `msgpack`, `csv`) and optional `maxDataPoints`; Graphite-web grid semantics
  `(from, until]`, first in-window sample start, trailing null padding, and
  future clipping.
- Starter contract functions: `sumSeries`, `averageSeries`, `maxSeries`,
  `diffSeries`, `scale`, `offset`, `aliasByNode`, `alias`, `keepLastValue`,
  `transformNull`, `derivative`, `nonNegativeDerivative`, `movingAverage`
  (`graphite-web` default and `GRAPHITE_API_PROFILE=graphite-api` legacy
  override), `summarize`, `seriesByTag`, plus `minSeries` and
  `divideSeries`. Wildcard and brace/glob matching are supported.
- `GET /metrics/find` (`query`, `format=json|msgpack`), Graphite `GET /metrics`
  discovery (400 without `query`), `GET /metrics/expand`, `GET /metrics/index.json`,
  `GET /version`, `GET /healthz`, `GET /readyz` on `8080`.
- Native Prometheus metrics on the dedicated `PROMETHEUS_ADDR` listener
  (`9112`): `brownfield_graphite_api_*` names/labels/buckets from
  `docs/metrics-contract.md`, plus `/health` and `/healthz`.

graphite-web is configured as a thin front end: `deploy/graphite/local_settings.py`
sets `STORAGE_FINDERS = ("graphite.finders.remote.RemoteFinder",)` and
`CLUSTER_SERVERS = ["$GRAPHITE_API_URL?format=msgpack"]`. The ClickHouse table
contract (`graphite.metrics` columns `metric`, `value`, `timestamp`) and HTTP
contract are unchanged for graphite-web and Grafana.

Verification on 2026-12-19 re-ran the pinned stack in the GitHub Actions
`rust-compose` job (Docker Compose; `make demo COMPOSE="docker compose"`): the
golden `scripts/verify.py` checks passed for ClickHouse (`80/80` stored rows),
the Rust Graphite API (`12/12` golden function targets and discovery),
graphite-web end-to-end through the Rust backend (`12/12` golden function
targets), Prometheus (`7/7` scrape targets), Grafana dashboards, and live
ingestion. The same job ran the golden-signal conformance suite at the pinned
`go-carbon-rs` + `graphite-api-rs` stack:

- full stack target (`targets/graphite-rs-stack.json`): **16/16 starter signals**
  (`reports/local/go-carbon-rs.json`);
- BRO-4 api-single profile (`targets/graphite-rs-stack-api-single.json`):
  **13/16 passed, 3 skipped** (`reports/local/bro4-local-conformance.json`);
- BRO-4 legacy `graphite-api` profile
  (`targets/graphite-rs-stack-api-legacy.json`): **11/16 passed, 5 skipped**
  (`reports/local/bro4-local-legacy-conformance.json`).

`graphite-api-rs` returns the aligned grid with leading nulls for every render
client (contract `DROP-API-02` v0.3.0), so graphite-web `RemoteReader` fetches
(`local=1`/`noCache=1`) and direct API/conformance clients share the same grid;
the former padding-only-for-`RemoteReader` shim was removed under BRO-49. The
golden re-run is recorded in `reports/local/bro4-local-graphite-web.json`.
Earlier local loopback evidence measured at `graphite-api-rs` `6d6d829` /
`7935366` is kept as historical context in the report provenance notes and is
superseded for the current pins by the 2026-12-19 CI runs.

The `graphite-api` image pin was refreshed to `7935366` (BRO-54 / DEF-001), then
`ae8557b` (BRO-55 / DEF-002), and in Wave 3 to `c549751` (BRO-37 / BRO-126) and
its docs-only re-verification commit `a1d2a2e`, whose `/readyz` probes the configured ClickHouse table as well as connectivity, and then to `1e13fa3` (BRO-192), which streams ClickHouse responses past the 10 MiB `into_string` limit, drops the unnecessary `FINAL` from the metadata min/max query, and caches catalogs of 10,000+ metrics for 2 s, and then to `879a149` (BRO-212), which pushes a broad-wildcard render regex predicate into ClickHouse instead of fanning out into one `param_mN` per matched series (0.64–0.69 s cold / 0.20–0.22 s warm for `mayeloco.agent.*.metrics.1*` over 39,072 matching series at 352,000-series scale), and its docs-only proof re-verification commit `fb6a846`, and then to `f494596` (BRO-236), which re-pinned `/metrics/find` and `/metrics/expand` parity to pinned oracle v1.1.3 (`00a0e5b`) and aligned discovery semantics, and then to `f0fc535` (BRO-195), which adds CI image publishing and GitOps digest propagation without changing binary behavior, and then to `27e6276` (BRO-215), which enforces `--locked` on CI gates, adds `cargo-deny`, pins stack refs, and adds a container smoke test without changing binary behavior, and then to `8f09afb` (BRO-220), which labels API Lean proofs as specification checks without changing binary behavior.
`make render-regression` (`scripts/render_regression.py`) checks through the
running Compose stack that a stored `+Inf` sample renders HTTP 200 with the
point normalized to `null` instead of HTTP 503, an empty-data window for an
existing series returns the DROP-API-02 aligned null grid instead of `[]`, and
render JSON includes `tags.name`; the regression is wired into both containerized
CI jobs.

The containerized path is verified by the required `rust-compose`
job in `.github/workflows/conformance.yml`: from a clean checkout it runs the
documented one-command quickstart, `make demo COMPOSE="docker compose"` (build,
health wait, seed, and the 6/6 `verify.py` checks, asserted by
`scripts/check_demo_log.py`), runs the golden-signal conformance suite against
`targets/graphite-rs-stack.json` (16/16 passed, 0 skipped), the BRO-4
api-single profile target, and the BRO-4 api-legacy profile target (which
starts a second `graphite-api` container with
`GRAPHITE_API_PROFILE=graphite-api`), and `make
metric-smoke` (35/35 checks), collects container logs and conformance diffs,
tears down with `make down COMPOSE="docker compose"`, and uploads workflow
artifacts. The `graphite-rs-stack-e2e` artifact includes `graphite-rs-stack.json`,
`api-single.json`, `api-legacy.json`,
`metric-smoke.json`, `ci/container-logs.txt`, `ci/conformance-diffs.txt`,
`ci/demo.log`, `ci/teardown.log`, and `ci/compose-providers.txt`, plus the other
step logs (uploaded from `reports/ci/`). CI uses Docker Compose as the explicit
proxy for the Podman-default quickstart; the Podman path stays manual because
hosted `ubuntu-24.04` runners have no working rootless Podman service. The job
runs on every pull request, push to `main`, and manual dispatch, including PRs
that update the pinned component commits in the Dockerfiles. Green Wave 3 run
of the end-to-end job: [https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50469401498](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50469401498).

Graphite-web, ClickHouse, Grafana, Prometheus, and the graphite-web exporter are pinned components, not interim pieces.

## Observability

Prometheus scrapes seven jobs: `prometheus`, `carbon-relay-rs`, `go-carbon-rs` (go-carbon-rs `ingest`), `graphite-api-rs`, `clickhouse`, `graphite-web` (the exporter on 9113, whose `graphite_web_up` gauge probes upstream), and `grafana`. The full contract is in [`docs/metrics-contract.md`](docs/metrics-contract.md); coverage and live verification results are in [`docs/coverage.md`](docs/coverage.md).

Key metrics used by the dashboards:

- Relay: `carbon_relay_points_received_total`, `carbon_relay_points_accepted_total`, `carbon_relay_points_rejected_total`, `carbon_relay_points_sent_total`, `carbon_relay_points_dropped_total`, `carbon_relay_destination_queue_depth`, `carbon_relay_spool_live_depth`, and the flush-duration histogram.
- Ingest: `brownfield_ingest_points_received_total`, `brownfield_ingest_points_accepted_total`, `brownfield_ingest_points_rejected_total{reason=...}`, `brownfield_ingest_queue_depth`, `brownfield_ingest_clickhouse_rows_written_total`, `brownfield_ingest_clickhouse_write_errors_total`, and `brownfield_ingest_clickhouse_write_duration_seconds`.
- Graphite API: `brownfield_graphite_api_http_requests_total{method,route,status}`, `brownfield_graphite_api_http_request_duration_seconds`, `brownfield_graphite_api_query_errors_total{route}`, `brownfield_graphite_api_render_function_requests_total{function}`, `brownfield_graphite_api_clickhouse_queries_total`, `brownfield_graphite_api_clickhouse_query_errors_total`, and the ClickHouse query-duration histogram.
- graphite-web exporter: `graphite_web_up`, `graphite_web_http_requests_total{method,route,status}`, `graphite_web_http_request_duration_seconds`, `graphite_web_function_requests_total{function}`, and `graphite_web_query_errors_total{route}`.
- ClickHouse built-ins: `ClickHouse_Info`, `ClickHouseProfileEvents_*`, `ClickHouseMetrics_*`, and `ClickHouseAsyncMetrics_*`.
- Grafana built-ins: `grafana_build_info`, `grafana_http_request_duration_seconds`, and `grafana_database_*`.

The **Brownfield Stack Health** dashboard (`uid: stack-health`, 23 panels) renders scrape/target health, ingestion accepted/rejected, relay delivery and drops, queue and spool backlog, ingest/ClickHouse writes and latency, ClickHouse storage/memory, Graphite API and graphite-web HTTP traffic, latency, function requests and query errors, graphite-web liveness, and Grafana HTTP traffic/latency. The **Brownfield System Health Overview** dashboard (`uid: system-health`, 32 panels) adds Alloy host/process/container resources, all-component up/down health, Alloy remote-write targets, and the same pipeline signals. The **Graphite Golden Signals** dashboard renders all 12 starter functions over the seeded `golden.*` fixtures only (written once per seed; it does not query live load-test or other ingested series — use **ClickHouse Incoming Data** for live incoming rows and **Brownfield Stack Health** / **Brownfield System Health Overview** for live views). The **ClickHouse Incoming Data** dashboard (`uid: clickhouse-incoming`) renders live SQL over `graphite.metrics`, `system.parts`, and `system.tables` through the read-only ClickHouse datasource — incoming volume, freshness/lag, active/new metrics, top/recent rows, metric lookup, and storage/compression/TTL metadata — with its wins and caveats described above.

For the BRO-26 side-by-side loadtest, `compose.showcase.yaml` adds the pinned Whisper baseline (`go-carbon` v0.19.1 + `graphite-web` 1.1.10 + exporter), **Grafana Alloy** (host/process/container metrics, independent scrape of both stacks and ClickHouse, container logs; remote-writing to Prometheus and Loki) and Loki, plus the provisioned **Loadtest Showcase** dashboard (`uid: loadtest-showcase`, 26 panels). See [`docs/showcase/README.md`](docs/showcase/README.md) and the [`demo runbook`](docs/showcase/demo-runbook.md).

## Performance and soak

Performance claims for the Rust stack are measured by repeatable harnesses against the
pinned oracles, with published methodology and regression gates owned by each component.
BRO-19 combines the component evidence here; the query/render half is published from
[graphite-api-rs#3](https://github.com/zerosoul13/graphite-api-rs/issues/3) and the ingest
half from [go-carbon-rs#2](https://github.com/zerosoul13/go-carbon-rs/issues/2).

| Component | Scope | Harness and methodology | Published evidence |
| --- | --- | --- | --- |
| `carbon-relay-rs` | relay steady / saturated / spooled-outage Go vs Rust | [`bench/README.md`](https://github.com/zerosoul13/carbon-relay-rs/blob/main/bench/README.md) | [`bench/results/latest.md`](https://github.com/zerosoul13/carbon-relay-rs/blob/main/bench/results/latest.md) |
| `go-carbon-rs` | ingest throughput, CPU/line, RSS, ClickHouse write latency + retention/restart soak | [`bench/README.md`](https://github.com/zerosoul13/go-carbon-rs/blob/main/bench/README.md) | [`bench/results/latest.md`](https://github.com/zerosoul13/go-carbon-rs/blob/main/bench/results/latest.md), [`soak-latest.md`](https://github.com/zerosoul13/go-carbon-rs/blob/main/bench/results/soak-latest.md) |
| `graphite-api-rs` | p50/p95 query latency, throughput per function, ClickHouse query time + soak | [`bench/README.md`](https://github.com/zerosoul13/graphite-api-rs/blob/main/bench/README.md) | [`bench/results/latest.md`](https://github.com/zerosoul13/graphite-api-rs/blob/main/bench/results/latest.md), [`soak-latest.md`](https://github.com/zerosoul13/graphite-api-rs/blob/main/bench/results/soak-latest.md) |

### go-carbon-rs ingest baseline (2026-12-17)

Environment: AMD Ryzen 7 5700G, 16 CPUs, kernel 6.18.58.1-microsoft-standard-WSL2,
shared sandbox VM; pinned oracle `go-carbon` v0.19.1
(`9a857e8fb988b2ca75d15669d789f617ab014328`); subject `go-carbon-rs` commit
`8b3ca3d`; ClickHouse `26.3.78.119` (stack-pinned image, default `async_insert=1`);
3 alternating repeats with both binaries pinned to 2 CPUs; deterministic `1s:4h`
payload with full storage verification. Values are medians; see the component reports
for min–max ranges and methodology.

| Scenario | Metric | Go oracle (Whisper) | go-carbon-rs (ClickHouse) |
| --- | --- | --- | --- |
| steady: 50,000 lines/s × 15 s | CPU µs/line | 3.25 | 0.88 |
| | Peak RSS | 32.6 MB | 7.2 MB |
| | End-to-end stored lines/s | 45,966 | 49,556 |
| | ClickHouse batch write p50 / p95 | n/a (Whisper) | 59 / 59 ms |
| throughput: 1,000,000-line closed-loop burst | Send burst lines/s | 2,703,752 | 5,942,925 |
| | CPU µs/line | 0.81 | 0.57 |
| | Peak RSS | 52.4 MB | 23.3 MB |
| | End-to-end stored lines/s | 500,971 | 127,506 |
| | ClickHouse batch write p50 / p95 | n/a (Whisper) | 58 / 59 ms |

Soak (180 s at 10,000 lines/s = 1.8M lines, then 10 s / 100k post-restart): **PASS** —
1,900,002 unique rows (all sent lines plus in-retention probes), zero write errors,
zero unexpected rejections, graceful restart exit 0 with row count unchanged, peak RSS
6.1 MB (0.6 MB growth), ClickHouse write p50/p95 59/60 ms.

**Caveats:** the oracle persists to Whisper and the subject to ClickHouse, so CPU and
peak RSS are ingest-process metrics under different storage engines, and ClickHouse
write latency is subject-only (not a Go-vs-Rust latency comparison). The stack-pinned
ClickHouse image enables `async_insert=1` with a 50 ms minimum busy timeout, which
accounts for the ~59 ms per-batch insert latency and limits default-configuration
end-to-end burst throughput. Numbers are evidence for the recorded shared host, not a
production SLA; no drop-in or performance claim beyond the measured environment is made.

### graphite-api-rs query/render baseline (2026-12-17)

Environment: AMD Ryzen 7 5700G, 16 CPUs, kernel 6.18.58.1-microsoft-standard-WSL2,
shared sandbox VM; pinned oracle `graphite-web` 1.1.10
(`6d5d845303eba9d1a2feeec58176420543374991`) reading Whisper 1.1.10; subject
`graphite-api-rs` commit `0c5d6d0` (benchmark) / `21b3723` (soak); ClickHouse
`27.1.1.490` with `system.query_log` enabled on the local published run (CI service
container pins `26.3.78.119`); 3 alternating repeats with both server processes pinned to
2 CPUs and Graphite-web caches disabled; deterministic 63-series × 360-slot / 6-hour
dataset (22,590 points) seeded into both Whisper and ClickHouse; 18 render queries
(raw + 17 starter functions) with exact response-parity verification before measurement;
ClickHouse SELECT timings use `system.query_log` exact quantiles. Values are medians;
ranges, CPU per request, loaded p95, and per-run evidence are in the component
[`bench/results/latest.md`](https://github.com/zerosoul13/graphite-api-rs/blob/main/bench/results/latest.md).

| Function | Oracle p50 / p95 ms | graphite-api-rs p50 / p95 ms | Oracle req/s | graphite-api-rs req/s | Subject CH query p50 / p95 ms |
| --- | --- | --- | --- | --- | --- |
| `raw` | 4.68 / 5.68 | 7.67 / 8.53 | 240.74 | 133.05 | 3.00 / 4.00 |
| `alias` | 5.20 / 5.96 | 7.70 / 8.65 | 203.91 | 131.78 | 3.00 / 4.00 |
| `aliasByNode` | 5.26 / 6.26 | 7.76 / 9.02 | 201.33 | 132.10 | 3.00 / 4.00 |
| `scale` | 5.94 / 7.17 | 7.62 / 9.47 | 195.27 | 131.36 | 3.00 / 4.00 |
| `offset` | 5.34 / 6.14 | 7.70 / 8.71 | 201.43 | 130.40 | 3.00 / 4.00 |
| `sumSeries` | 34.67 / 36.47 | 11.08 / 14.20 | 28.84 | 89.34 | 4.00 / 5.00 |
| `averageSeries` | 34.85 / 37.13 | 11.76 / 13.94 | 28.61 | 92.24 | 4.00 / 5.00 |
| `maxSeries` | 35.12 / 39.62 | 11.37 / 13.04 | 27.83 | 89.80 | 4.00 / 5.00 |
| `minSeries` | 35.07 / 36.90 | 11.05 / 13.81 | 28.41 | 91.28 | 4.00 / 5.00 |
| `diffSeries` | 8.17 / 9.62 | 11.36 / 13.67 | 123.00 | 88.86 | 3.00 / 4.00 |
| `keepLastValue` | 5.53 / 6.29 | 7.19 / 8.94 | 205.84 | 139.17 | 3.00 / 4.00 |
| `transformNull` | 5.89 / 7.19 | 7.38 / 9.00 | 198.51 | 141.41 | 3.00 / 3.00 |
| `derivative` | 5.10 / 6.41 | 7.78 / 8.89 | 213.85 | 130.77 | 3.00 / 4.00 |
| `nonNegativeDerivative` | 5.07 / 6.22 | 7.85 / 8.55 | 210.64 | 132.57 | 3.00 / 4.00 |
| `divideSeries` | 7.85 / 9.24 | 11.52 / 13.24 | 129.68 | 89.86 | 3.00 / 3.00 |
| `movingAverage` | 7.92 / 8.94 | 7.76 / 9.41 | 129.49 | 131.56 | 3.00 / 3.00 |
| `summarize` | 5.49 / 6.29 | 7.71 / 8.75 | 195.46 | 132.76 | 3.00 / 4.00 |
| `seriesByTag` | 7.42 / 8.09 | 7.73 / 8.53 | 177.63 | 133.75 | 3.00 / 3.00 |

All 18 queries matched the oracle exactly (`max_abs_diff=0.0`); baseline regression gate
**PASS — 218/218 checks**. Peak RSS: Graphite-web oracle 58.75 MB,
`graphite-api-rs` 5.38 MB. Wildcard 20-series aggregations are faster on the Rust subject
(e.g. `sumSeries` p95 14.20 vs 36.47 ms; 89.34 vs 28.84 req/s); simple single-series
queries are faster on Graphite-web (e.g. `raw` p50 4.68 vs 7.67 ms; 240.74 vs 133.05
req/s) because each subject render issues a ClickHouse metadata SELECT plus data SELECT
over HTTP and `tiny_http` serves one request at a time. ClickHouse SELECT p50/p95 was
3–4 / 3–5 ms.

Soak (180 s at 40 req/s = 7,200 requests + 400 post-restart, all 18 queries mixed):
**PASS — 17/17 assertions** — zero failed requests, zero ClickHouse query errors;
sustained p95 12.57 ms, peak RSS 4.96 MB (0.27 MB growth), 15,200 ClickHouse queries with
zero errors; 6/6 retention/window probes before and after restart (active window, `from`
exclusive / `until` inclusive, stale 25h-old point outside the active window, future
clipping, `MAX_RANGE_SECONDS` rejection); SIGTERM exit `-15` left 22,594 ClickHouse rows
unchanged, restart ready in 0.15 s with identical canonical responses, post-restart phase
p95 12.46 ms. See the component
[`bench/results/soak-latest.md`](https://github.com/zerosoul13/graphite-api-rs/blob/main/bench/results/soak-latest.md).

**Caveats:** the oracle renders from local Whisper files inside the Python process and the
subject from ClickHouse over HTTP, so latency/throughput/CPU compare complete render paths
over different storage engines; ClickHouse query latency is subject-only (not a
Python-vs-Rust storage comparison). Graphite-web's dev server is threaded while
`graphite-api-rs` is single-threaded. Effective 24h ingest retention is owned by ingest and
covered by the go-carbon-rs soak above; the API is read-only and its soak asserts
query-time window/future-clipping/range bounds. `graphite-api-rs` has no custom SIGTERM
handler, so the soak records termination by signal and verifies clean restart. The PR
`performance-gate` job and weekly/manual full benchmark + soak workflow are configured but
have not been executed from the local sandbox; hosted-runner calibration and legacy
`--profile graphite-api` oracle benchmarking remain pending. Numbers are evidence for the
recorded shared host, not a production SLA; no drop-in or performance claim beyond the
measured environment is made.

### Side-by-side loadtest showcase (BRO-26, 2026-12-18)

[`docs/showcase/README.md`](docs/showcase/README.md) publishes the reproducible
BRO-26 showcase comparing the Rust + ClickHouse stack against the pinned
Whisper baseline (`go-carbon` v0.19.1 + `graphite-web` 1.1.10) under one seeded
workload, with Grafana Alloy/Prometheus/Grafana/Loki observability. One
command (`make showcase`) resets clean storage, brings up both stacks, runs the
golden-signal cross-check, 100,000-line mixed plaintext/pickle ingest
(5,000 lines/s) and 7-function query mix (40 req/s), saves raw JSON, publishes
the results, and leaves Grafana up; see the
[`demo runbook`](docs/showcase/demo-runbook.md).

| Headline (measured native loopback run) | Rust + ClickHouse | Traditional Whisper | Evidence |
| --- | --- | --- | --- |
| Ingest stored footprint | 100,000 / 100,000 | 100,000 / 100,000 | [`raw-results.json`](reports/showcase/latest/raw-results.json) |
| Ingest process CPU / peak RSS | 5.30 µs/point / 103.86 MB | 15.10 µs/point / 93.01 MB | [`raw-results.json`](reports/showcase/latest/raw-results.json) |
| Query render latency p50 / p95 / p99 | 14.43 / 19.90 / 24.09 ms | 58.32 / 122.30 / 151.98 ms | [`raw-results.json`](reports/showcase/latest/raw-results.json) |
| Correctness (golden + 21,600-point dataset + 7 queries) | PASS | PASS | [`results.md`](reports/showcase/latest/results.md) |
| Observability (11 Prometheus jobs, Alloy, Loki, 26 dashboard panels) | PASS | PASS | [`dashboard-panels.json`](reports/showcase/latest/dashboard-panels.json) |

The published run was executed with native loopback processes because this
sandbox has no Docker/Podman runtime; the Compose showcase overlay is
implemented and statically validated but the containerized `make showcase`
run remains **Tested (proof pending)** until executed on a Compose-capable
host. See [limitations](docs/showcase/README.md#limitations-and-caveats) and
the [dashboard capture](docs/showcase/captures/loadtest-showcase.png).

## Known limitations

- Local single-node demo only; default credentials and loopback host bindings are not production hardening.
- `go-carbon-rs` is a slice, not a full go-carbon replacement: it writes ClickHouse instead of Whisper, does not serve `[carbonserver]`, materializes `storage-aggregation.conf` rollups into `<table>_rollups` instead of Whisper archive files, and lacks carbonlink/gRPC/protobuf/msgpack inputs and Whisper file migration. Carbonlink recent-point cache queries are out of scope: dashboards read recent points through `graphite-api-rs` directly from ClickHouse, bounded by the ingest `[clickhouse] flush-interval` (default 1s), and `[carbonlink] enabled = true` is a named startup error (`carbonlink.enabled`); see go-carbon-rs [ADR 0001](https://github.com/zerosoul13/go-carbon-rs/blob/main/docs/adr/0001-carbonlink-out-of-scope.md). Implementation refinement is not Lean-proved, so the port remains partial/unproven; see the `go-carbon-rs` README compatibility matrix and deliberate-difference list.
- `graphite-api-rs` implements the approved contract starter function/tag set and golden-fixture functions, not the full Graphite catalog. It caps requests by `MAX_RANGE_SECONDS` and 100,000 data points; legacy graphite-api YAML/Python config files are not parsed (`GRAPHITE_API_CONFIG` is rejected explicitly). Graph image rendering is not part of the verified path; JSON/msgpack/CSV API rendering is. Full containerized Compose/Grafana end-to-end is exercised in CI ([green main run](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50169059541)); the local sandbox has no Docker/Podman runtime, so local evidence above uses loopback processes.
- Graphite-web has no native Prometheus endpoint. Its HTTP/function/latency metrics are measured by the `graphite-web-exporter` sidecar; requests sent directly to the internal `graphite-web:8000` address bypass instrumentation.
- `carbon-relay-rs` listens on TCP only; UDP Carbon ingress goes directly to `ingest` and is not relayed.
- `scripts/seed.py` intentionally replaces the four `golden.*` series each time it runs so expected `movingAverage` results remain deterministic. Do not reuse those metric names for unrelated data.
- The golden dashboard's default time range is `now-2h`, and it plots only the four seeded `golden.*` series (20 points ending at seed time) — it does not show live load-test or other ingested metrics. The seeded block is fully visible for about 100 minutes and gone by about 2 hours after seeding; re-run `scripts/seed.py` (or `make up`) to refresh it (which replaces the `golden.*` series). Use the **ClickHouse Incoming Data** dashboard for live incoming traffic and **Brownfield Stack Health** for live ingest/query throughput; `verify.sh` uses the recorded window explicitly and does not depend on wall-clock drift.
- Prometheus needs two scrapes (up to about 10 seconds) after seeding and function calls before rate and latency panels have samples. `verify.sh` polls rather than using fixed sleeps.
- Grafana Alloy runs privileged with read-only host `/rootfs`, `/proc`, `/sys`, and `/run` mounts so cAdvisor can read container cgroups and the container runtime socket; it is a localhost-bound demo component, not production hardening. Container-side metrics need a Docker-compatible socket: Docker Compose exposes `/var/run/docker.sock` by default; rootless Podman needs `podman system service` plus `CONTAINER_SOCKET=unix:///var/run/user/<uid>/podman/podman.sock`; Docker Desktop VM setups and socketless rootless hosts degrade cleanly with no container series, while host/process/pipeline panels and Alloy remote-write still work. The base stack does not ship container logs to Loki and does not collect cAdvisor container disk/rootfs metrics (no `/var/lib/docker` or `/dev/disk` mounts).
- Persistent-mode volumes are kept across restarts. Schema changes to an existing ClickHouse volume require an explicit migration or `make down-volumes` (destructive).

## Troubleshooting

```bash
./scripts/compose.sh -f compose.yaml ps
./scripts/compose.sh -f compose.yaml logs -f clickhouse ingest graphite-api graphite-web grafana
python3 scripts/ready.py
./scripts/verify.sh
```

- **`Error: unknown shorthand flag: 'f' in -f` (from `podman compose`)**: your Podman build is older than 4.9 and has no `compose` subcommand, or has no Compose provider configured. Pull the latest `graphite-rs-stack` and re-run `make up`; it now auto-detects `podman compose`, `docker compose`, `podman-compose`, and `docker-compose` and prints the command it selected. If nothing is installed, install `podman-compose` (`pip install podman-compose` or `apt install podman-compose`) or Docker Compose v2, or pass `COMPOSE="docker compose"` / `COMPOSE="podman-compose"` to `make`.
- **No working Compose command found**: check `podman --version`, `podman compose version`, `docker compose version`, and `podman-compose version`; install one of the options above or pass `COMPOSE="..."` to `make`.
- **`error: build failed for service ...` from `make up` / `make build`**: the explicit builder stopped before starting any container. The message names the failing service and image, prints the exit status and the last 80 lines of real build output, and keeps the full log in `.run/build-<service>.log`. Fix the reported error and re-run `make up`. If the error is a stale-storage or ownership error after changing `/etc/subuid` or `/etc/subgid` and running `podman system migrate`, reset Podman storage with `podman system reset -f` (deletes all Podman images, containers, and volumes) and re-run `make up`.
- **`short-name "rust:1.100.1-bookworm" did not resolve to an alias`**: your Podman has no unqualified-search registry configured. Pull the latest `graphite-rs-stack` and re-run `make up`; every Compose and Dockerfile image is now fully qualified (`docker.io/...`), so Podman never needs a short-name alias. (An older checkout can work around it by adding `unqualified-search-registries = ["docker.io"]` to `/etc/containers/registries.conf`.)
- **`E: setgroups 65534 failed` / `E: setegid 65534 failed` during `apt-get`**: rootless or nested Podman starts the build process in a user namespace where `apt` cannot drop to its `_apt` sandbox user. Pull the latest `graphite-rs-stack` and re-run `make up`; every Dockerfile now passes `-o APT::Sandbox::User=root` to `apt-get`, which skips the failing privilege drop.
- **`short-name "brownfield/..."` or `short-name "graphite-rs-stack_..."` did not resolve**: locally built Compose images now carry explicit `localhost/brownfield/...` tags, so Podman never asks a registry to resolve them. Pull the latest `graphite-rs-stack` and re-run `make up`.
- **`crun: setgroups: Invalid argument` or `lchown ... invalid argument` when starting containers**: rootless Podman cannot map the non-root container users because your user has no (or too small) subordinate UID/GID range. Check with `podman info --format '{{json .Host.IDMappings}}'`. If `/etc/subuid` or `/etc/subgid` has no entry for you, run `sudo usermod --add-subuids 100000-165535 --add-subgids 100000-165535 "$USER"` (or add `$USER:100000:65536` to both files), then `podman system migrate`. Remove stale stack containers/volumes (`make down`, `podman volume prune -f`) and re-run `make up`. If storage ownership errors persist, reset Podman storage with `podman system reset -f` (this deletes all Podman images, containers, and volumes) and run `make up` again.
- **`failed to lookup address information: Name or service not known` in container logs / `make up` times out waiting for `ingest`, `graphite-api`, or `graphite-web`**: rootless Podman is probably using the CNI network backend without a container DNS plugin, so Compose service names do not resolve between containers. Check `podman info --format '{{.Host.NetworkBackend}}'`; if it prints `cni`, install `netavark` and `aardvark-dns` (for example `sudo apt install netavark aardvark-dns` on Debian/Ubuntu), remove the old network (`make down`, `podman network prune -f`), and re-run `make up`. Confirm the backend now reports `netavark`.
- **`unable to get systemd connection to add healthchecks` / `failed to connect to syslog`**: Podman 4.x on WSL without a systemd user session cannot register container healthcheck timers; this is noisy but does not stop the stack because `make up` waits via direct HTTP/TCP probes in `scripts/ready.py`. Enable systemd in WSL (`[boot] systemd=true`) if you want container-level healthchecks.
- **A service never becomes healthy**: check its logs above. ClickHouse initialization runs `deploy/clickhouse/init/001-schema.sql`; graphite-web runs `migrate` and `collectstatic` on startup; the relay image builds `carbon-relay-rs` from GitHub at a pinned commit.
- **All containers look healthy but no points reach ClickHouse**: run `make ingest-smoke` (or `python3 scripts/ingestion_smoke.py`) — it fails with `FAIL ingestion-smoke` and prints ingest `/readyz` diagnostics if a fresh metric does not land in ClickHouse, render through `graphite-api`, and return from Grafana. Run `make readiness-check` to verify the healthcheck itself reacts to a ClickHouse outage, a missing metrics table, or an unreachable relay destination. On a cold start, Compose waits for the ClickHouse container healthcheck (which probes the container interface, not the loopback-only init server) and for ingest `/readyz` before starting `carbon-relay`; go-carbon-rs retries ClickHouse schema preparation with throttled logs and reports `503 not ready: ClickHouse schema not ready: ...` while waiting. Check `docker compose logs clickhouse ingest` for auth/URL errors (`CLICKHOUSE_URL`, `CLICKHOUSE_USER`, `CLICKHOUSE_PASSWORD` must match on `clickhouse`, `ingest`, and `graphite-api`).
- **Port already in use**: change the left side of the host port mapping in `compose.yaml` and set the matching `*_URL` host variables for `scripts/ready.py`, `seed.py`, and `verify.py`.
- **Graphite Golden Signals shows data only at the start (or goes empty)**: this dashboard is a seeded golden-fixture check, not live traffic. `scripts/seed.py` writes the 20-minute `golden.*` window once during `make up` / `make demo`; load-test metrics under other names never appear, and the block scrolls out of `now-2h` about 2 hours after seeding. Re-run `python3 scripts/seed.py` to refresh the fixtures, and open **ClickHouse Incoming Data** (`/d/clickhouse-incoming/clickhouse-incoming-data`) or **Brownfield Stack Health** for live traffic.
- **graphite-web shows no metrics**: confirm the seed window in `.run/seed-window.json`, check ClickHouse credentials match `.env`, and inspect `graphite-web` logs for remote API errors.
- **Grafana datasource unhealthy**: open the datasource settings or query `/api/datasources/uid/graphite/health`; check that `graphite-web-exporter`, `graphite-web`, and `prometheus` are running and reachable on the Compose network.
- **SELinux volume errors**: the bind mounts use `:Z`; adjust labels or mount options for your host. Relabeling a directory can affect other containers using the same path.
- **Clean rebuild**: `make down-volumes` followed by `make up` gives a fresh stack, but permanently deletes any data in the named volumes.

## Stack Rust crates (retired; not validation gates)

The stack has no active in-repo Rust workspace crates. Deployed ingestion and
query/render services are built from the pinned `go-carbon-rs` and
`graphite-api-rs` component repositories, and their `fmt`/`clippy`/`test` gates
run in those repositories. `crates/ingest` and `crates/graphite-api` are
retired historical reference crates excluded from the Cargo workspace
(`members = []`); their 18 historical tests (12 `graphite-api` + 6 `ingest`) are
not stack validation gates, are not counted in validation or proof claims, and
are not run in PR CI. See `crates/README.md`.

## Releasing

Releases are tag-gated by the single shared checklist in
[docs/release-gate.md](docs/release-gate.md). The stack `.github/workflows/release.yml`
calls the same reusable workflow as component repositories
(`.github/workflows/component-release.yml`), enforcing version/contract/suite/
CHANGELOG/pin consistency, conformance, Lean proofs, metric smoke and Compose
smoke before publishing the contract bundle, reports, SBOM and release notes
stating the proven surface and known gaps. See [CHANGELOG.md](CHANGELOG.md).
