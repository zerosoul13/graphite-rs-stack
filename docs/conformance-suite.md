# Brownfield Golden-Signal Conformance Suite

This repository contains the starter golden-signal suite and the approved drop-in compatibility contract for Brownfield's Graphite-to-Rust ports (`BRO-1`).

The suite runs the same observable checks against any target stack:

- the pinned Graphite oracle (go-carbon + Graphite-web + Whisper),
- the legacy graphite-api profile, or
- the Rust/ClickHouse Compose stack.

It emits a machine-readable JSON report with per-signal pass/fail diffs and fails CI on regressions.

Normative behavior is defined in [`docs/contract/drop-in.md`](docs/contract/drop-in.md) and [`docs/contract/functions.md`](docs/contract/functions.md). Contract version `0.1.0` was approved by the product owner on 2026-12-17. The suite and contract live at the root of the `graphite-rs-stack` repository.

## Quick Start

Requirements:

- Python 3.9 or newer (standard library only; no package install required)
- Docker Compose, Podman Compose, or `docker-compose` for managed lifecycle runs

Run the unit tests:

```bash
python3 -m unittest discover -s tests -v
```

Show what applies to the reference target:

```bash
python3 -m conformance list --target targets/reference-graphite.json
```

Run the full suite against the pinned reference Graphite stack with one command:

```bash
python3 -m conformance run \
  --target targets/reference-graphite.json \
  --report reports/reference-graphite.json
```

The reference target uses managed Compose lifecycle: the runner builds and starts the pinned go-carbon, Graphite-web, and Whisper stack, waits for readiness, runs the suite, writes the report, and tears the stack down with volumes removed.

Expected result on the reference profile: 16 signals total, 15 passed, 1 skipped (`clickhouse-stored-values`, because the reference Graphite target does not declare ClickHouse storage), exit code `0`.

To run against an already-running stack without Compose lifecycle management, add `--no-lifecycle`.

### Useful Selection Options

```bash
# Run one signal
python3 -m conformance run \
  --target targets/reference-graphite.json \
  --only plaintext-gauge \
  --report reports/plaintext-gauge.json

# Run signals with a tag
python3 -m conformance run \
  --target targets/reference-graphite.json \
  --tag functions \
  --report reports/functions.json

# Print the report JSON to stdout instead of the human summary
python3 -m conformance run \
  --target targets/reference-graphite.json \
  --json \
  --report reports/reference-graphite.json
```

`--only` accepts repeated flags and comma-separated IDs. `--tag` matches any supplied tag.

### Exit Codes

| Code | Meaning |
| ---: | --- |
| `0` | No failed or errored observations. Skipped signals are allowed. |
| `1` | At least one signal failed or errored while executing observations. The report is still written. |
| `2` | Usage, target, fixture, preflight, or Compose lifecycle error. |
| `130` | Interrupted. |

## Repository Layout

```text
conformance/                 Runner, adapters, transport, diff, lifecycle
signals/<id>/fixture.json    Input steps and applicability metadata
signals/<id>/expected.json   Expected observations, with optional profile overrides
targets/                     Reference, legacy, ClickHouse, and concrete Graphite stack target configs
docker/reference/            Pinned go-carbon + Graphite-web oracle containers
docker/clickhouse/           Pinned ClickHouse container and starter schema
scripts/clickhouse_smoke.py  Live ClickHouse storage-adapter smoke test
scripts/metric_smoke.py      Prometheus scrape and workload-counter smoke test
docs/contract/drop-in.md     Approved drop-in contract v0.1.0
docs/contract/functions.md   Starter Graphite function set and exact results
proofs/lean/                 Lean 4 model and proofs for the contract clauses
reports/local/               Local pinned-process oracle evidence for review
.github/workflows/           Pull-request CI skeleton
tests/                       Standard-library unit tests
```

## Starter Signal Catalogue

All 16 signals are validated by the fixture loader. Capabilities and profile filters determine whether a signal applies to a target.

| Signal | What it proves | Requires | Profile filter |
| --- | --- | --- | --- |
| `plaintext-gauge` | Plaintext gauge storage, boundary exclusion, null grid | `ingest.plaintext`, `render` | any |
| `pickle-ingest` | Pickle protocol 2 length-prefixed ingest and duplicate collapse | `ingest.pickle`, `render` | any |
| `timestamp-duplicates` | Out-of-order acceptance and last-write-wins | `ingest.plaintext`, `render` | any |
| `malformed-lines` | Bad plaintext lines are dropped without corrupting valid points | `ingest.plaintext`, `render` | any |
| `out-of-retention` | 24-hour retention does not overwrite recent samples | `ingest.plaintext`, `render` | any |
| `future-clipped` | Future-dated samples are not visible through render | `ingest.plaintext`, `render` | any |
| `tags-normalization` | Tag key ordering, duplicate tags, invalid tags, `seriesByTag` | `ingest.plaintext`, `render`, `tags` | `graphite-web` |
| `function-combine` | `sumSeries`, `averageSeries`, `maxSeries`, `diffSeries` | `ingest.plaintext`, `render` | any |
| `function-transforms` | `scale`, `offset`, `aliasByNode`, raw naming | `ingest.plaintext`, `render` | any |
| `function-gaps` | `keepLastValue` and `transformNull` | `ingest.plaintext`, `render` | any |
| `function-counter` | `nonNegativeDerivative` and reset suppression | `ingest.plaintext`, `render` | any |
| `function-summarize` | Epoch-aligned `summarize(..., "2min", "sum")` buckets | `ingest.plaintext`, `render` | any |
| `function-moving-average` | Two-point trailing average with `graphite-api` override | `ingest.plaintext`, `render` | any |
| `config-valid` | Reference go-carbon configuration accepted | `config.check` | any |
| `config-invalid` | Unsupported cache write strategy rejected | `config.check` | any |
| `clickhouse-stored-values` | Raw ClickHouse rows and duplicate replacement before functions | `ingest.plaintext`, `storage` | any |

See `docs/contract/functions.md` for exact signatures, output names, and expected values.

## Target Configuration

A target is a JSON file describing where to send ingest, where to query render/storage, which capabilities the stack claims, and optionally how to manage its Compose lifecycle.

Minimal shape:

```json
{
  "schema": 1,
  "name": "my-target",
  "description": "Why this target exists",
  "profile": "graphite-web",
  "oracles": {
    "expected": "reference-graphite"
  },
  "capabilities": ["ingest.plaintext", "render"],
  "carbon": {
    "plaintext": {"host": "127.0.0.1", "port": 2003}
  },
  "render": {
    "url": "http://127.0.0.1:8080/render",
    "style": "graphite"
  },
  "settle_seconds": 2.0,
  "poll_timeout_seconds": 12.0,
  "timebase": {
    "alignment_seconds": 600,
    "lookback_seconds": 7200
  }
}
```

### Target Fields

- `schema`: must be `1`.
- `name`, `description`: identifying metadata echoed into the report.
- `profile`: `graphite-web` (default), `graphite-api`, or an implementation profile such as `rust-compose`.
- `oracles`: free-form string map recorded in the report for traceability.
- `capabilities`: any of `ingest.plaintext`, `ingest.pickle`, `render`, `tags`, `config.check`, `storage`. If omitted, capabilities are inferred from the presence of `carbon.plaintext`, `carbon.pickle`, `render`, `"tags": true`, `config_check`, and `storage`, respectively. Explicit lists are preferred.
- `carbon.plaintext` / `carbon.pickle`: `{host, port}` endpoints used for TCP ingest.
- `render`: `url`, `style` (`graphite` or `carbonserver`), optional `probe_url`, optional `headers`, and `timeout_seconds`.
- `config_check`: `command` (argument list), optional `cwd`, and `timeout_seconds`. The command must contain `{file}` or both `{signal}` and `{filename}`. Supported placeholders are `{file}`, `{file_name}`, `{filename}`, `{signal}`, and `{signal_dir}`.
- `storage`: ClickHouse HTTP endpoint (`type: "clickhouse-http"`), `url`, `database`, optional `user_env` and `password_env`, and a `queries` map containing at least `metric_points`.
- `storage.queries.<name>`: `sql`, `timestamp_field` (default `timestamp`), and `value_field` (default `value`). The runner sends `param_metric`, `param_from`, and `param_until` query parameters for the `{metric:String}`, `{from:UInt64}`, and `{until:UInt64}` placeholders, and appends `FORMAT JSON` when needed.
- `lifecycle`: optional Compose management with `file`, `ready` probes (`tcp` or `http`), `startup_timeout_seconds`, `build_timeout_seconds`, `down_timeout_seconds`, and optional `compose_command`.
- `settle_seconds`: delay after each ingest TCP send before the next step.
- `poll_timeout_seconds`: how long an observation is retried before failing.
- `timebase`: `alignment_seconds` (default `600`) and `lookback_seconds` (default `7200`).
- `root`: optional path used to resolve relative lifecycle paths and as the default config-check working directory. It defaults to the process working directory.

### Included Targets

| File | Purpose |
| --- | --- |
| `targets/reference-graphite.json` | Primary pinned Graphite oracle with managed Compose lifecycle |
| `targets/legacy-graphite-api.json` | Legacy graphite-api 1.1.3 profile with managed Compose oracle lifecycle (`docker/reference/legacy-graphite-api/`); used by the nightly drift watch |
| `targets/legacy-graphite-api.example.json` | Legacy graphite-api 1.1.3 profile against an already-running stack |
| `targets/clickhouse-compose.json` | ClickHouse-only storage example and Compose lifecycle |
| `targets/graphite-rs-stack.json` | Concrete Compose target for the go-carbon-rs + graphite-api-rs + ClickHouse stack, including pickle, config checks, tags, ready probes, and Prometheus metadata |
| `targets/rust-compose.example.json` | Starter Rust/ClickHouse target; add capabilities as ports land |

The concrete `graphite-rs-stack` target declares all starter capabilities: plaintext and pickle ingest, render, tags/`seriesByTag`, ClickHouse storage, and go-carbon config checks (profile `graphite-web`). Combined local evidence for go-carbon-rs `4c77347` + graphite-api-rs `6d6d829` is committed at `reports/local/go-carbon-rs.json` (16 passed, 0 failed, 0 skipped; `generated_at` `2026-12-18T17:50:07Z`, prior-run evidence not re-run at later pins). For `7935366`, `reports/local/bro4-local-graphite-web.json` (`generated_at` `2026-12-18T19:17:00Z`) covers `80/80` ClickHouse rows and `12/12` Rust Graphite API golden targets; graphite-web end-to-end was not re-run for that pin. The current stack pin was then advanced to `ae8557b` (BRO-55 / DEF-002, readiness-only `/readyz` table probe); no native loopback golden run was repeated at `ae8557b`, and the containerized `rust-compose` job is the end-to-end verification path. Drop-in status remains partial until Lean implementation-refinement proofs exist. The `targets/legacy-graphite-api.json` target manages its own pinned Compose oracle; the alternate Rust example and the legacy example target do not include lifecycle blocks because they run outside this repository's Compose file.

The reference target's `config_check.command` uses `docker run` to execute the pinned go-carbon image. On a Podman-only host, copy the target and change that command to `podman run`, or point it at a local go-carbon binary.

## Fixture and Expected-Output Schema

Every signal is a directory under `signals/`. Folder name must equal the `id` in both JSON files.

### `fixture.json`

```json
{
  "schema": 1,
  "id": "my-signal",
  "title": "Short title",
  "description": "What observable behavior this proves",
  "profiles": null,
  "requires": [],
  "tags": ["ingest", "plaintext"],
  "steps": [
    {
      "action": "ingest",
      "protocol": "plaintext",
      "points": [
        {"metric": "gold.example.gauge", "offset": -60, "value": 42}
      ]
    },
    {
      "action": "render",
      "id": "window",
      "targets": ["gold.example.gauge"],
      "from": -120,
      "until": 0
    }
  ]
}
```

Top-level fields:

- `schema`: `1`.
- `id`: matches directory name.
- `title`, `description`: human-readable metadata.
- `profiles`: optional non-empty list of profiles. Omit or use `null` for all profiles.
- `requires`: extra capabilities needed by the signal beyond those inferred from its observation steps.
- `tags`: labels used by `--tag`.
- `steps`: ordered actions.

Supported step actions:

- `ingest`:
  - `protocol`: `plaintext` or `pickle`.
  - `points`: list of `{metric, offset, value}`; values may be finite numbers or strings `nan`, `inf`, `-inf`, `+inf`. Pickle also accepts `pickle_protocol` (default `2`).
  - `raw` (plaintext only): list of raw lines. Supports `{base}`, `{base+N}`, and `{base-N}` placeholders. Use either `points` or `raw`, not both.
- `wait`: `{seconds}` positive delay.
- `render`: `id`, `targets` (non-empty list), `from`, `until` (integer offsets, multiples of 60, `from < until`).
- `config_check`: `id`, `file` (relative path inside the signal directory), `expect` (`accept` or `reject`).
- `storage`: `id`, `metric`, `from`, `until`, and optional `query` (default `metric_points`).

### `expected.json`

```json
{
  "schema": 1,
  "signal": "my-signal",
  "observations": {
    "window": {
      "series": [
        {
          "name": "gold.example.gauge",
          "points": [[-60, 42], [0, null]]
        }
      ]
    }
  }
}
```

Top-level fields:

- `schema`: `1`.
- `signal`: must equal `fixture.json` `id`.
- `observations`: one entry for every observation step ID, and no extras.
- `profile_overrides`: optional map of profile → `{observations: {...}}` partial overrides. The signal uses these where the pinned oracles differ (`graphite-api` `movingAverage`).

Observation shapes:

- `render`:
  - `series`: list of `{name, points, tags?}`.
  - `points`: strictly increasing `[offset, finite_number_or_null]` pairs inside `(from, until]`.
  - `tags` (optional): exact string map expected in the response.
  - `order`: `any` (default) or `exact`.
  - `allow_extra`: `false` (default) or `true`.
  - `error_contains` (alternative to `series`): list of required substrings for an expected HTTP error response.
- `config_check`: `accepted` boolean (must match `expect`), optional `message_contains` list of case-insensitive substrings.
- `storage`: `rows` list of strictly increasing `[offset, finite_number_or_null]` pairs.

## Adding a Signal

For an ordinary ingest/render/storage/config check signal, no runner code changes are needed:

1. Create `signals/<new-id>/fixture.json` with `id` equal to `<new-id>`.
2. Add `signals/<new-id>/expected.json` with one observation per observation step. For `config_check` signals, also include the sample config file referenced by the fixture.
3. Validate the fixture and expected files:

   ```bash
   python3 -m conformance list --target targets/reference-graphite.json --only <new-id>
   ```

4. Run it against the pinned reference stack and adjust only if the expected behavior was not derived from the oracle:

   ```bash
   python3 -m conformance run \
     --target targets/reference-graphite.json \
     --only <new-id> \
     --report reports/<new-id>.json
   ```

5. Add the signal to the traceability table in `docs/contract/drop-in.md` (and `docs/contract/functions.md` for new functions).

The loader rejects missing/extra expected observations, duplicate IDs, non-increasing offsets, out-of-window render points, invalid types, and mismatched signal IDs before any target is contacted.

## Reports

Every run writes an atomic JSON report (default `reports/report.json`). The shape is:

```json
{
  "schema": 1,
  "suite_version": "0.1.0",
  "generated_at": "2026-12-17T20:15:00Z",
  "target": {
    "name": "reference-graphite",
    "description": "Pinned reference stack",
    "profile": "graphite-web",
    "oracles": {"go-carbon": "v0.19.1"},
    "capabilities": ["ingest.pickle", "ingest.plaintext", "render", "tags"]
  },
  "timebase": {
    "base": 1797531000,
    "base_iso": "2026-12-17T18:10:00Z",
    "alignment_seconds": 600,
    "lookback_seconds": 7200
  },
  "execution": {
    "lifecycle_managed": true,
    "selected_signals": ["plaintext-gauge"],
    "duration_ms": 12345
  },
  "summary": {"total": 1, "passed": 1, "failed": 0, "skipped": 0, "errored": 0},
  "signals": [
    {
      "id": "plaintext-gauge",
      "title": "Plaintext gauge ingestion and query windows",
      "status": "passed",
      "duration_ms": 2017,
      "observations": [
        {
          "id": "window",
          "kind": "render",
          "status": "passed",
          "duration_ms": 15,
          "diffs": [],
          "expected": {},
          "actual": {}
        }
      ]
    }
  ],
  "exit_code": 0
}
```

Each diff contains `observation`, `kind`, `message`, optional `path`, `expected`, and `actual`. Statuses are `passed`, `failed`, `skipped`, and `errored`. A failed observation breaks the rest of that signal, preserving diffs for review.

## CI

`.github/workflows/conformance.yml` is the starter workflow. It runs on pull requests, pushes to `main`, and manual dispatch:

- `unit`: unit tests on Python 3.9 and 3.13.
- `oracle-pins`: verifies `oracles/pins.json`, `docs/oracle-matrix.md`, the contract pin tables, targets, and reference Dockerfiles agree; a silent pin edit fails CI.
- `reference-graphite`: the one-command suite against the pinned Graphite Compose stack, uploading `reports/reference-graphite.json`.
- `clickhouse-smoke`: starts the pinned ClickHouse Compose service and exercises the ClickHouse HTTP storage adapter with `scripts/clickhouse_smoke.py`.
- `lean-proofs`: installs elan and runs `lake build` for the contract model in `proofs/lean`.
- `rust-compose`: required containerized end-to-end job (no repository variable gate). It runs `make up COMPOSE="docker compose"` to build the images, wait for health, and seed the golden fixtures, then runs `./scripts/verify.sh` (now including a live-ingestion check), the golden-signal conformance suite with `python3 -m conformance run --target targets/graphite-rs-stack.json --no-lifecycle --report reports/graphite-rs-stack.json`, `make metric-smoke` (writing `reports/metric-smoke.json`), `make ingest-smoke` (writing `reports/ingestion-smoke.json`; fails loudly if a fresh metric does not reach ClickHouse/graphite-api/Grafana), `make render-regression` (writing `reports/render-regression.json`; proves stored `+Inf` renders HTTP 200 with `null` normalization, empty windows return the aligned null grid, and render JSON includes `tags.name`), and `scripts/readiness_gate_check.py --require-container-health` (writes `reports/ci/readiness-gate.json`; proves ingest and graphite-api `/readyz` and container health turn unhealthy when ClickHouse stops or the metrics table is missing while `SELECT 1` still works, then recover without restarting ingest or the API; stopping `ingest` turns carbon-relay `/readyz` and container health unhealthy while `/health` stays 200, then recovers after `ingest` restarts), then tears the stack down with volumes removed. An `if: always()` diagnostics step captures `docker compose ps`/`logs` into `reports/ci/container-logs.txt`, the step logs, and readable conformance diffs via `scripts/collect_diagnostics.py` into `reports/ci/conformance-diffs.txt`; the `graphite-rs-stack-e2e` artifact uploads those files with the reports even when a step fails (inside the artifact the paths are `graphite-rs-stack.json`, `metric-smoke.json`, `ingestion-smoke.json`, `render-regression.json`, and `ci/...`). The job runs on every PR and main push, so PRs that bump pinned component commits in the Dockerfiles exercise the full container stack.

For the QA defect-regression artifact map (DEF-001/002/003/004/009 -> CI step/assertion ID -> artifact member -> expected output and failure behavior), see [`docs/qa-regression-gate.md`](qa-regression-gate.md).

The workflow uses Docker Compose on `ubuntu-24.04`. Container images are pinned by digest, and upstream tarballs/packages are verified by SHA-256 in the Dockerfiles.

### Nightly drift watch

`.github/workflows/nightly-drift-watch.yml` runs daily at 07:17 UTC and on manual dispatch. It exercises the pinned `graphite-web` and `graphite-api` oracle profiles, the Graphite Rust stack target, and component oracle parity for `carbon-relay-ng` v1.5.22, `go-carbon` v0.19.1, and `graphite-api-rs`. Reports are retained as 90-day artifacts and under `nightly/<date>/` on the `nightly-reports` branch. Regressions, unexpected parity diffs, and pin mismatches fail the run and open/update a deduplicated `drift-watch` GitHub issue with the diff; newer stable upstream tags open an `oracle-drift` issue for explicit review. Oracle pins live in `oracles/pins.json`, are documented in `docs/oracle-matrix.md` and `docs/adr/0001-nightly-parity-drift-watch-and-oracle-pins.md`, and are validated by `scripts/check_oracle_pins.py`. See `docs/nightly-drift-watch.md` for the alert path and triage steps.

## Local Verification and Current Evidence

At contract/suite version `0.1.0`:

- Unit tests: 95 passed with `python3 -m unittest discover -s tests -v` (including the conformance runner, adapters, ClickHouse smoke, metric smoke, target/fixture validation, release-gate checks, oracle pin checks, drift-report rendering, CI diagnostics extraction, and Grafana workload priming).
- Local primary oracle run against pinned go-carbon `v0.19.1`, Graphite-web `1.1.10`, and Whisper `1.1.10`: 15 passed, 1 storage skip, exit 0 — `reports/local/reference-graphite-web.json`.
- Local legacy oracle run against go-carbon `v0.19.1`, `graphite-api` `1.1.3`, and Whisper `1.1.10`: 14 passed, 2 expected skips (`tags-normalization`, `clickhouse-stored-values`), exit 0 — `reports/local/legacy-graphite-api.json`.
- Lean contract proofs: `lake build` in `proofs/lean` checks `ContractProofs.Model` and `ContractProofs.Functions` with the pinned `leanprover/lean4:v4.37.1` toolchain.
- GitHub Actions evidence on 2026-12-17: the `reference-graphite` job passed 15 applicable signals with 1 expected storage skip and exit code `0`; the `clickhouse-smoke` job passed against the pinned ClickHouse container; unit tests passed on Python 3.9 and 3.13; and the `lean-proofs` job passed `lake build`.
- Containerized end-to-end evidence on 2026-12-17 (`rust-compose` job, green main run: [https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50169059541](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50169059541)): `make up COMPOSE="docker compose"` built all Compose images, waited for health, and seeded 80/80 golden rows; `scripts/verify.sh` passed 5/5 checks; conformance against `targets/graphite-rs-stack.json` passed `16 passed, 0 failed, 0 errored, 0 skipped (16 total)`, exit `0`; and `make metric-smoke` passed `35/35` checks. The uploaded `graphite-rs-stack-e2e` artifact contains the reports and diagnostics (`graphite-rs-stack.json`, `metric-smoke.json`, `ci/container-logs.txt`, and `ci/conformance-diffs.txt`).

The local runs used the pinned upstream processes directly because the sandbox does not provide Docker or Podman. The Compose definitions are exercised by the `rust-compose` CI job on GitHub Actions for every PR and main push (including pinned component commit updates), which closes the container-execution gap.

## ClickHouse Smoke Test

With ClickHouse running on `http://127.0.0.1:8123`:

```bash
docker compose -f docker/clickhouse/compose.yaml up -d
export CLICKHOUSE_USER=brownfield
export CLICKHOUSE_PASSWORD=brownfield-demo
export CLICKHOUSE_DATABASE=graphite
python3 scripts/clickhouse_smoke.py --wait-seconds 60
docker compose -f docker/clickhouse/compose.yaml down -v --remove-orphans
```

The smoke test creates an ephemeral table, inserts three rows (including a duplicate timestamp), runs the same storage adapter used by `storage` observations, compares the expected rows, and drops the table.

## Contract Review

Contract v0.1.0 was approved by the product owner on 2026-12-17, and the product owner selected `zerosoul13/graphite-rs-stack` as the suite home. Normative behavior is frozen for v0.1.0; behavioral changes follow the versioned change-control process in `docs/contract/drop-in.md` Section 9. Passing conformance on every applicable signal is still required before any implementation may claim drop-in compatibility.

