# Release gate — one enforced checklist for every component tag

**Outcome:** no release is published for a component or for the stack contract
unless the full proof bar is green. The gate is one shared checklist
(`REQUIRED_GATES` in [`scripts/release_gate.py`](../scripts/release_gate.py)),
one shared reusable GitHub Actions workflow
([`.github/workflows/component-release.yml`](../.github/workflows/component-release.yml)),
and one local command sequence that reproduces both.

## Release units and tags

| Release unit | Repository | Version source | Stack pin checked at tag time |
| --- | --- | --- | --- |
| `carbon-relay-rs` | `zerosoul13/carbon-relay-rs` | `crates/relay/Cargo.toml` `[package] version` | `docker/carbon-relay.Dockerfile` `ARG CARBON_RELAY_REF` |
| `go-carbon-rs` | `zerosoul13/go-carbon-rs` | `Cargo.toml` `[workspace.package] version` | `docker/go-carbon-rs.Dockerfile` `ARG GO_CARBON_RS_REF` |
| `graphite-api-rs` | `zerosoul13/graphite-api-rs` | `Cargo.toml` `[workspace.package] version` | `docker/graphite-api.Dockerfile` `ARG GRAPHITE_API_REF` |
| `graphite-rs-stack` contract | `zerosoul13/graphite-rs-stack` | `Cargo.toml` `[workspace.package] version`, `docs/contract/drop-in.md` `Contract version` and `Suite version`, `conformance/__init__.py` `__version__` | all three component pins must be 40-hex commit SHAs |

All four release units use the same tag form: **`vMAJOR.MINOR.PATCH`** (an
optional `-prerelease` suffix is accepted). The tag version without the leading
`v` must equal every version source listed above and the newest Keep a Changelog
entry in `CHANGELOG.md`. There are no per-component tag prefixes.

The stack Dockerfile pin is a **commit SHA**, not a version string. A component
tag is releasable only after the stack pin PR is merged: the pin must equal the
tag's commit. That makes the stack pin update a hard gate rather than a
post-release chore.

Between releases, the same pins are kept honest by the component-pin freshness
gate (`scripts/check_component_pins.py`, policy in `component-pins.json`,
documented in [`docs/component-pin-freshness.md`](component-pin-freshness.md)).
Every `ARG *_REF` in `docker/*.Dockerfile` must match the reviewed component
`main` (or the reviewed release tag named in the policy); PR CI and the nightly
`component-pins` job fail on stale, diverged, unknown, or uncovered pins. A pin
refresh PR updates the Dockerfile, `docs/proof-wall.json`, README, and refreshed
proof evidence together.

## How the gate is enforced

Each component repository carries a `.github/workflows/release.yml` that
triggers on `push` of tags matching `v*` and calls the shared reusable workflow
in this repository pinned to the **moving `release-gate` tag** (never `@main`),
passing the same tag as `stack-ref` explicitly:

```yaml
uses: zerosoul13/graphite-rs-stack/.github/workflows/component-release.yml@release-gate
with:
  stack-ref: release-gate
```

`release-gate` is a tag on `graphite-rs-stack` that advances only through the
governed release path: it is force-updated to the audited release-ready stack
commit when that commit's gate is green, and never to an unreviewed commit.
`component-release.yml` defaults `stack-ref` to `release-gate`; it never
defaults to `main`. `scripts/release_gate.py` accepts the `release-gate` tag
(or a fixed 40-hex stack commit for callers that pin an exact revision) and
rejects a component `release.yml` that calls `@main`, omits the ref, or omits
the explicit `stack-ref`.

The stack Dockerfile pin remains a commit SHA equal to the component's tag
commit; using a stable tag name for the gate ref avoids the SHA fixed-point
where a component commit and a stack commit would each have to contain the
other's hash.

The stack's own `.github/workflows/release.yml` calls the same reusable workflow
locally (`uses: ./.github/workflows/component-release.yml`).

The reusable workflow has exactly two jobs:

1. `gate` — runs every required gate below. If any gate fails, the job fails.
2. `publish` — `needs: gate`. It builds the release archive and CycloneDX SBOM,
   pushes the container image for component releases, renders release notes
   with `release_gate.py notes`, and creates the GitHub Release with
   `gh release create` only after `gate` succeeds.

A red gate therefore cannot publish a GitHub Release, release asset, SBOM, or
container image. A tag itself can still be pushed to Git (GitHub cannot run a
workflow before tag creation), but it is not a published release; never delete
or move tags to work around the gate — fix the gate and cut a new patch tag.

## Enforced checklist

Every gate ID below is enforced by `component-release.yml` and recorded in the
release-gate policy. `release_gate.py verify` fails if this document, the
workflow, or a component release workflow drifts from the checklist.

| Gate ID | Requirement | Evidence / local command |
| --- | --- | --- |
| `version-tag-changelog-stack-pin` | Tag matches crate/workspace version, contract/suite version for stack releases, `CHANGELOG.md` follows Keep a Changelog with the release entry, stack Dockerfile pin equals the tag commit, release workflow calls the shared reusable workflow, and release notes contain the required sections and README matrix link. | `python3 scripts/release_gate.py verify --component <component> --tag <tag> --repo <checkout> --stack <stack>` |
| `format` | Rust formatting is clean (`cargo fmt --check` / `cargo fmt --all -- --check`). | Component checkout at tag |
| `clippy` | Workspace clippy with warnings denied (`-D warnings`). | Component checkout at tag |
| `unit-integration-tests` | Unit and integration tests, config contract signals for `go-carbon-rs`, stack runner unit tests for `graphite-rs-stack`. | Component checkout at tag |
| `oracle-parity` | Pinned-oracle parity/verification suite: carbon-relay-rs differential Go oracle parity; go-carbon-rs black-box Go oracle parity harness against Whisper + ClickHouse; graphite-api-rs live golden-fixture verification plus stack-suite comparator. | Component checkout at tag |
| `golden-signal-conformance` | Golden-signal conformance suite against the Rust stack Compose target; for stack releases also the pinned reference Graphite oracle target. | `python3 -m conformance run --target targets/graphite-rs-stack.json --no-lifecycle --report ...` |
| `lean-proofs` | Lean 4 proofs build: shared contract model proofs (`proofs/lean`), plus `graphite-api-rs` component proofs when releasing that component. | `cd proofs/lean && lake build` |
| `metric-smoke` | Prometheus metric contract smoke check against the composed stack (all seven scrape jobs and workload counter movement). | `python3 scripts/metric_smoke.py --target targets/graphite-rs-stack.json --wait-seconds 120 --report ...` |
| `container-compose-smoke` | Container build and Compose smoke: the stack Compose build, readiness, seed and `./scripts/verify.sh`, plus carbon-relay-rs's own outage/kill Compose smoke for relay releases. | `docker compose -f compose.yaml up -d --build`, `python3 scripts/ready.py`, `python3 scripts/seed.py`, `./scripts/verify.sh` |
| `artifacts-sbom` | Release archive, CycloneDX 1.5 SBOM from `Cargo.lock` (plus pinned stack images/commits for stack releases), `SHA256SUMS`, and the release notes are produced only after `gate` succeeds. | `python3 scripts/release_gate.py sbom ...`; `python3 scripts/release_gate.py notes ...` |

### Honest proof boundary

All four release units currently remain **Partial — Tested (proof pending)**:
parity/conformance evidence and model-level Lean proofs exist, but no component
has a Lean 4 implementation-refinement proof, so no surface is **Proven
drop-in**. The release gate enforces that the existing model proofs build and
that release notes state the proven surface and known gaps; it deliberately
does **not** relabel partial status as proven. The generated release notes carry
the component status banner, README compatibility matrix and gap sections
verbatim (linked back to the README matrix), so a release cannot advertise more
than its proof.

## PR-time component gate (BRO-233)

The release gate above proves a component **at tag time**. The pre-merge gap is
closed by [`.github/workflows/component-conformance.yml`](../.github/workflows/component-conformance.yml),
a second reusable workflow that component PR CI calls with the PR head commit.
It has two jobs, which are the check names branch protection must require:

| Check | What it proves |
| --- | --- |
| `stack-conformance` | The full Compose stack is built with the component's `*_REF` build arg overridden to the PR head SHA (`GO_CARBON_RS_REF` for `ingest`, `GRAPHITE_API_REF` for `graphite-api`), brought up, readied, seeded and verified, then `python3 -m conformance run --target targets/graphite-rs-stack.json --no-lifecycle` must pass. The job also asserts the resolved Compose config carries the PR head SHA, so a silently ignored override cannot go green. |
| `proof-freshness` | `proof_freshness.py` checks the component's README proof wall against evidence (with the PR base ref for the behaviour-drift check), then the shared Lean contract model builds, and for `graphite-api-rs` its component Lean model builds too. |

Caller shape (`go-carbon-rs` and `graphite-api-rs` `ci.yml`):

```yaml
stack-conformance:
  uses: zerosoul13/graphite-rs-stack/.github/workflows/component-conformance.yml@main
  with:
    component: go-carbon-rs
    ref: ${{ github.event.pull_request.head.sha || github.sha }}
    base-ref: ${{ github.event.pull_request.base.ref }}
```

Because the caller job id is `stack-conformance` and the reusable job is also
named `stack-conformance`, the required status check context is
`stack-conformance / stack-conformance` (likewise `stack-conformance /
proof-freshness`). Nothing here publishes: no tokens beyond `contents: read`.

Known limits: the stack Dockerfiles `git clone` the component, so `ref` must be
fetchable from GitHub (same-repository PR branches and pushes; fork PR heads are
not). `carbon-relay-rs` is not wired yet (follow-up). Callers float on `@main`
by design for PR-time feedback; the tag-time gate keeps its stricter
`release-gate` pinning.

## Release procedure

### Component release (`carbon-relay-rs`, `go-carbon-rs`, `graphite-api-rs`)

1. **Bump the version** in the component's version source (`Cargo.toml`).
2. **Update `CHANGELOG.md`** (Keep a Changelog): move the entries from
   `## [Unreleased]` into `## [X.Y.Z] - YYYY-MM-DD` with `### Added`,
   `### Changed`, `### Fixed`, `### Security`, etc., and leave `## [Unreleased]`
   at the top. The entry must be the newest released entry.
3. **Update the README compatibility matrix** in the same PR when behaviour or
   proof status changes; release notes link it and extract it.
4. **Run the local gate** against the release commit (see
   [Local reproduction](#local-reproduction)). Fix anything red.
5. **Merge the component PR** to `main` and record the merge commit SHA.
6. **Update the stack pin** in a `graphite-rs-stack` PR: set the matching
   `ARG *_REF` in `docker/*.Dockerfile` to that merge commit SHA, refresh the
   proof wall, and verify `make component-pins` is green (the reviewed component
   main must equal the pin). Merge the stack PR. The release job verifies the
   pin equals the tag commit.
7. **Tag the release commit** (`git tag vX.Y.Z && git push origin vX.Y.Z`). The
   tag push triggers the shared workflow; the `publish` job only starts if
   `gate` is green.
8. **Confirm the workflow run** is green and the GitHub Release contains:
   release notes with **Proven surface** and **Known gaps**, the release
   archive, `sbom.cdx.json`, `SHA256SUMS`, gate reports where applicable, and
   the container image `ghcr.io/zerosoul13/<component>:<tag>`.

### Stack contract release (`graphite-rs-stack`)

1. Bump the workspace version, `Contract version` and `Suite version` in
   `docs/contract/drop-in.md`, and `__version__` in `conformance/__init__.py`
   together; record the change-control review in the contract.
2. Update `CHANGELOG.md` (Keep a Changelog) for stack/contract changes.
3. Verify the three component pins in `docker/*.Dockerfile` are valid 40-hex
   commits; update them in the release PR if the release covers new component
   commits.
4. Merge the stack PR, tag `vX.Y.Z`, and let the shared workflow run. Stack
   releases publish the contract/suite bundle, pinned reference and Rust-stack
   conformance reports, metric-smoke report, and SBOM; they do not push a
   container image of their own (components own their images).

## Release notes

Notes are rendered by `scripts/release_gate.py notes` from the tagged checkout;
editors do not assemble them by hand. Required sections (enforced by
`release_gate.py verify`):

- **Proven surface** — component status banner plus the README compatibility
  matrix table (or contract header and pinned components for stack releases),
  with a link to the README compatibility matrix.
- **Known gaps** — verbatim README gap/callout/limitations sections; if a
  README has none, an explicit link to the compatibility matrix.
- **Changes** — the Keep a Changelog entry for the release.
- **Compatibility matrix** — link to the README compatibility matrix (and the
  contract for stack releases).
- **Verification** — the enforced gate list and workflow run link.
- **Artifacts and SBOM** — exact release assets.
- **Rollback** — link to the rollback procedure below.

Render locally:

```bash
python3 scripts/release_gate.py notes \
  --component carbon-relay-rs --tag v0.1.3 \
  --repo ../carbon-relay-rs --stack . \
  --commit "$(git -C ../carbon-relay-rs rev-parse HEAD)" \
  --out release-notes.md
```

## Artifacts and SBOM

Published by the `publish` job only after `gate` succeeds:

- **Component release archive:**
  `<component>-vX.Y.Z-x86_64-unknown-linux-gnu.tar.gz` containing the release
  binary, `README.md`, `CHANGELOG.md`, and `LICENSE` when present.
- **Stack contract bundle:**
  `graphite-rs-stack-vX.Y.Z-contract.tar.gz` containing the contract, signals,
  targets, conformance runner, Lean proofs, release-gate script and this
  document.
- **SBOM:** `sbom.cdx.json`, CycloneDX 1.5 JSON generated deterministically from
  the tagged `Cargo.lock` (`pkg:cargo/<name>@<version>` with SHA-256 checksums);
  stack releases also list pinned container images from `compose.yaml` and
  component commit pins from `docker/*.Dockerfile`.
- **Reports:** conformance and metric-smoke JSON reports uploaded by the `gate`
  job and attached to the release where generated.
- **Checksums:** `SHA256SUMS` over every file in the release `dist/` directory.
- **Container image:** `ghcr.io/zerosoul13/<component>:<tag>` for component
  releases (built from the component `Dockerfile` for the relay, or from the
  pinned stack Dockerfile with the release commit for ingest/API).

Generate the SBOM locally:

```bash
python3 scripts/release_gate.py sbom \
  --component carbon-relay-rs --repo ../carbon-relay-rs --stack . \
  --out sbom.cdx.json
```

## Rollback

Tags are immutable: never delete or move a published tag. Supersede with a new
patch release.

1. **Identify the last known-good release** tag and image digest from the
   previous GitHub Release (each stack release pins exact component commits;
   each component release publishes its image tag).
2. **Revert the stack pin** for the affected component in
   `graphite-rs-stack/docker/<component>.Dockerfile` back to the previous
   commit SHA in a stack PR, and update the published image tag/Compose
   override if you deploy images directly.
3. **Redeploy the stack** (`make up` / `docker compose -f compose.yaml up -d
   --build`), then run `python3 scripts/ready.py`, `python3 scripts/seed.py`,
   `./scripts/verify.sh`, and `python3 -m conformance run --target
   targets/graphite-rs-stack.json --no-lifecycle`.
4. **Binary-only rollback:** download the previous release archive, verify it
   against that release's `SHA256SUMS`, and replace the binary before
   restarting the service.
5. **Data and state:**
   - ClickHouse schema changes are additive in this slice; do not drop volumes.
     If a future release changes the schema, its release notes must state the
     forward/backward migration and the backup step before rollback.
   - `carbon-relay-rs` uses its own spool format: drain the Rust spool before
     switching back to the Go relay, and never point an old Rust relay at a
     newer spool format (ADR 0002).
   - `graphite-api-rs` and `go-carbon-rs` hold no local durable state beyond
     ClickHouse rows and configuration; rollback is a binary/pin revert.
6. **Record the rollback** in the stack CHANGELOG/release notes and open an
   issue for the regression that triggered it.

## Local reproduction

The exact commands are the same ones the reusable workflow runs. Start from
sibling checkouts on the release commit/tag. `release_gate.py` needs only
Python 3.9+.

```bash
# 1. Static release consistency, changelog, notes, workflow wiring and stack pin
python3 graphite-rs-stack/scripts/release_gate.py verify \
  --component carbon-relay-rs \
  --tag v0.1.3 \
  --repo carbon-relay-rs \
  --stack graphite-rs-stack \
  --commit "$(git -C carbon-relay-rs rev-parse HEAD)"

# 2. Render and inspect release notes
python3 graphite-rs-stack/scripts/release_gate.py notes \
  --component carbon-relay-rs --tag v0.1.3 \
  --repo carbon-relay-rs --stack graphite-rs-stack \
  --commit "$(git -C carbon-relay-rs rev-parse HEAD)" \
  --out release-notes.md

# 3. SBOM
python3 graphite-rs-stack/scripts/release_gate.py sbom \
  --component carbon-relay-rs --repo carbon-relay-rs \
  --stack graphite-rs-stack --out sbom.cdx.json

# 4. Component proof-bar gates (run in the component checkout at the tag)
# carbon-relay-rs:
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
./scripts/build-oracle.sh
cargo build --locked --release -p carbon-relay
cargo test --locked --workspace --exclude parity
PARITY_SUBJECT="$PWD/target/release/carbon-relay" cargo test --locked -p parity
docker compose build relay && ./deploy/smoke.sh

# go-carbon-rs:
cargo fmt --all -- --check
cargo clippy --workspace --all-targets --locked -- -D warnings
cargo test --workspace --locked
scripts/build-oracle.sh
cargo build --workspace --locked
target/debug/go-carbon-parity \
  --oracle-bin target/oracle/go-carbon \
  --subject-bin target/debug/go-carbon-rs \
  --whisperdump-bin target/oracle/whisperdump \
  --clickhouse-url http://127.0.0.1:18123 \
  --clickhouse-user brownfield --clickhouse-password brownfield-demo \
  --report reports/parity-report.json --work-dir target/parity-work

# graphite-api-rs:
cargo fmt --all -- --check
cargo clippy --workspace --all-targets --locked -- -D warnings
cargo test --workspace --locked
cargo build --locked --bin graphite-api
# start graphite-api against ClickHouse on :18123, then:
python3 scripts/verify_live.py
STACK_DIR=../graphite-rs-stack python3 scripts/verify_stack_suite.py

# 5. Lean 4 proofs (shared contract; plus component proofs for graphite-api-rs)
(cd graphite-rs-stack/proofs/lean && lake build)
(cd graphite-api-rs/proofs/lean && lake build)

# 6. Stack Compose build, smoke, golden-signal conformance and metric smoke
(cd graphite-rs-stack
 docker compose -f compose.yaml up -d --build
 python3 scripts/ready.py
 python3 scripts/seed.py
 ./scripts/verify.sh
 python3 -m conformance run --target targets/graphite-rs-stack.json \
   --no-lifecycle --report ../../graphite-rs-stack-report.json
 python3 scripts/metric_smoke.py --target targets/graphite-rs-stack.json \
   --wait-seconds 120 --report ../../metric-smoke.json
 docker compose -f compose.yaml down -v --remove-orphans)

# 7. Stack contract release extras (reference oracle conformance)
(cd graphite-rs-stack
 python3 -m conformance run --target targets/reference-graphite.json \
   --report ../../reference-graphite.json
 python3 -m unittest discover -s tests -v)
```

The CI workflow uses a ClickHouse service container on host port `18123`
(`clickhouse/clickhouse-server:26.3.78.119`, user `brownfield`, password
`brownfield-demo`) for parity/live checks, so it does not collide with the
Compose stack on `8123`. Docker, Go, Rust 1.95.0, Lean/elan, and Python 3.12 are
prerequisites for the container, oracle, Rust, Lean, and runner steps
respectively; `release_gate.py` itself needs none of them.
