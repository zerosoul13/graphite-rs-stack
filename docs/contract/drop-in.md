# Drop-in Compatibility Contract

| Field | Value |
| --- | --- |
| Contract version | `0.1.0` (first released revision; consolidates pre-release change-control revisions `0.2.0`–`0.5.0` recorded under Status) |
| Suite version | `0.1.0` |
| Status | `0.1.0` approved by product owner on `2026-12-17`; `0.2.0` adds `DROP-STO-03`; `0.3.0` amends `DROP-API-02`, `DROP-FN-03`, and `DROP-FN-05` to pinned-oracle behavior per the 2026-12-18 product ruling under BRO-49; `0.4.0` amends `DROP-ING-02` to pinned-oracle behavior per the 2026-12-18 product ruling under BRO-57 (DEF-004); `0.5.0` removes the `/metrics/find` and `/metrics/expand` exclusion from §6 under BRO-236 after graphite-api-rs parity was re-pinned to canonical oracle v1.1.3 (`00a0e5b`) |
| Last updated | 2026-12-20 |
| Suite home | `zerosoul13/graphite-rs-stack` repository root |
| Primary oracle profile | `graphite-web` |
| Legacy oracle profile | `graphite-api` |
| Local evidence | `reports/local/reference-graphite-web.json`, `reports/local/legacy-graphite-api.json` |

## 1. Purpose and Authority

Brownfield is replacing Graphite components with Rust drop-ins backed by ClickHouse. This contract defines the observable behavior that the Go oracle, each Rust port, CI release gates, and later Lean 4 proofs agree to preserve.

“Drop-in compatible” for a profile means that, for every applicable golden signal in the suite, the target's observable output matches the pinned oracle's expected output under the comparison rules in [Section 3.3](#33-equivalence-and-tolerances). It does **not** claim compatibility outside the included signals or the behavior explicitly covered by the clauses below.

Normative keywords have their usual meaning:

- **MUST** / **MUST NOT** are required for a conformance claim.
- **SHOULD** is recommended; deviations need a recorded contract note.
- **MAY** is optional.

The pinned oracle is the source of truth for expected observations. Expected files are authored from the pinned stack and may only be changed through the change-control process in [Section 9](#9-change-control-and-review).

## 2. Pinned Oracles

### 2.1 Primary profile: `graphite-web`

| Component | Version | Commit | Artifact / image pin |
| --- | --- | --- | --- |
| go-carbon | `v0.19.1` | `9a857e8fb988b2ca75d15669d789f617ab014328` | `.deb` SHA-256 `330b934f960cab7e7a64534b9678f92dd49c96e4d8db58d9412e4e96676a65cd` |
| Graphite-web | `1.1.10` | `6d5d845303eba9d1a2feeec58176420543374991` | source tarball SHA-256 `1ac42a2871ea58b76b42aa3671affb87c7a92616e949bf1312fca831075a501b` |
| Whisper | `1.1.10` | `51f798fa5645cfff1f11c47d7a8adcead9177009` | source tarball SHA-256 `f6535b4e73766ea745606f8a9b16080efa69e5756cda5f7b9d1457dd9515d99a` |

The reference Compose definitions build from these pins under `docker/reference/go-carbon/` and `docker/reference/graphite-web/`. Their base images are also digest-pinned:

- `debian:bookworm-slim@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e`
- `python:3.9-slim-bookworm@sha256:a02e9c5406c416c504d6c9a1a306ff4080c3173f1008d192f953bd20382a2d5c`

### 2.2 Legacy profile: `graphite-api`

| Component | Version | Commit |
| --- | --- | --- |
| go-carbon | `v0.19.1` | `9a857e8fb988b2ca75d15669d789f617ab014328` |
| `brutasse/graphite-api` | `1.1.3` | `00a0e5bae2c03b9b824b6e22341525ef7ee0a91c` |
| Whisper | `1.1.10` | `51f798fa5645cfff1f11c47d7a8adcead9177009` |

The legacy profile is supported for migrations from `graphite-api`. It does not claim Graphite 1.x tag support and pins the known one-step `movingAverage` difference in its expected override.

### 2.3 ClickHouse storage pin

The ClickHouse example stack uses `clickhouse/clickhouse-server:26.3.78.119` (the same tag as `compose.yaml` and `targets/graphite-rs-stack.json`) with the schema in `docker/clickhouse/init/001-schema.sql`.

## 3. Conformance Model

### 3.1 Profiles and claimed capabilities

A target declares a `profile` and a set of capabilities. A signal applies only when its profile filter and required capabilities match the target. An inapplicable signal is reported as `skipped`, not as a pass.

| Profile | Intended target | Required behavior |
| --- | --- | --- |
| `graphite-web` | Pinned Graphite-web + go-carbon stack and Rust drop-ins for Graphite 1.x | Full starter semantics, including tagged series and `seriesByTag` |
| `graphite-api` | Legacy `brutasse/graphite-api` deployments | Starter semantics with the documented `movingAverage` override; tag signal skipped |
| `rust-compose` | Rust ingest/render stack on Compose and ClickHouse | Expected to match the primary profile for every capability it claims |

Capabilities are `ingest.plaintext`, `ingest.pickle`, `render`, `tags`, `config.check`, and `storage`.

- A target claim for a capability is compatible when every applicable signal requiring that capability passes.
- A full `graphite-web` drop-in port MUST claim and pass `ingest.plaintext`, `ingest.pickle`, `render`, `tags`, and `config.check`.
- A ClickHouse-backed port MUST also claim and pass `storage`.
- The reference Graphite oracle does not claim `storage`; `clickhouse-stored-values` is therefore expected to skip on the reference profile.
- A target that does not claim a capability does not establish compatibility for it.

### 3.2 Timebase and query window

All fixture timestamps are integer offsets in seconds from a per-run `base`. Unless overridden by the target, the runner computes:

```text
base = floor(now / 600) * 600 - 7200
```

The 600-second alignment keeps `summarize(..., "2min", ...)` bucket boundaries deterministic. The 7200-second lookback keeps queries away from the moving wall clock and reserves room for the future-dated sample.

Render requests use absolute Unix timestamps (`base + offset`), repeated `target` parameters, and `format=json`. For render observations, expected offsets MUST lie in `(from, until]`: the lower bound is exclusive and the upper bound is inclusive. The reference storage schema uses a 60-second step.

### 3.3 Equivalence and tolerances

Observations are normalized before comparison:

- Numeric values are equal when `math.isclose(expected, actual, rel_tol=1e-6, abs_tol=1e-6)`.
- `null` equals only `null`. Non-finite numeric values returned by a render API normalize to `null`; identifiers and timestamps are never coerced to numbers.
- Render timestamp offsets MUST match the expected 60-second grid exactly, with no duplicates.
- Series names MUST match exactly, including Graphite's function-name normalization (for example, the spaces in `summarize(metric, "2min", "sum")`).
- When an expected series includes `tags`, the tag map MUST match exactly, including Graphite-web's `name` tag.
- Extra series fail by default. Series order is ignored unless an observation sets `"order": "exact"`.
- Storage rows are ordered by timestamp and compared as `(offset, value)` pairs using the timestamp and numeric rules above.
- Config checks compare the accept/reject result exactly. Required diagnostic fragments are matched case-insensitively.

The runner polls time-dependent observations until they pass or the target's `poll_timeout_seconds` expires. A target MAY settle asynchronously, but it MUST converge within that timeout for the observation to pass.

## 4. Observable Semantics

### 4.1 Carbon plaintext ingestion

**`DROP-ING-01` — Plaintext gauge records.** A Carbon plaintext record of the form `<metric> <finite-number> <unix-seconds>\n` MUST be accepted on the configured TCP plaintext endpoint. For the reference schema, the stored value is exposed on the 60-second query grid with the submitted timestamp and value unchanged. A gauge is stored as an ordinary numeric sample; Carbon does not carry separate gauge/counter type metadata.

**`DROP-ING-02` — Malformed record isolation.** A malformed plaintext line MUST be rejected without failing or corrupting valid records sent in the same payload. Syntax errors, `NaN` values or timestamps, and non-numeric values or timestamps MUST NOT create a series or overwrite a valid point. Numeric infinities are accepted as the pinned oracle accepts them: an infinite value is stored as such, and an `inf` timestamp is accepted by the parser and truncates out-of-range to int64 min on amd64, so it creates no series under the reference retention schema. A numeric fractional timestamp is accepted and truncated to int64 seconds as the pinned oracle does (`go-carbon` v0.19.1 `receiver/parse/plain.go` parses the field with `strconv.ParseFloat` and takes `int64(tsf)`), then grid-aligned. A later valid record for the same metric remains queryable, and missing steps in that series render as `null`.

### 4.2 Carbon pickle ingestion

**`DROP-ING-03` — Pickle protocol 2.** The pickle listener MUST accept a 4-byte network-order unsigned length prefix followed by a protocol-2 pickle payload containing `(metric, (timestamp, value))` pairs. Duplicate timestamps inside a payload are last-write-wins.

### 4.3 Timestamps, ordering, retention, and future points

**`DROP-TIME-01` — Out-of-order and duplicate timestamps.** Out-of-order points MUST be accepted and returned in timestamp order on queries. When the same metric and timestamp are written more than once, the last accepted value MUST win.

**`DROP-TIME-02` — Retention.** Under the reference `60s:24h` retention configuration, a point older than the 24-hour archive MUST NOT replace or remove recent stored samples and MUST NOT appear in a query over its old window. Recent samples MUST remain queryable.

**`DROP-TIME-03` — Future clipping.** A future-dated sample (tested at `base + 90000`) MUST NOT be visible through Graphite render queries in either the recent window or a query around the future timestamp. The suite does not require whether the sample is rejected at ingest or retained but hidden at query time.

### 4.4 Tags and `seriesByTag`

These clauses apply when a target claims the `tags` capability under the `graphite-web` profile.

**`DROP-TAG-01` — Canonical tagged names.** In a tagged metric name `name;k1=v1;k2=v2`, tag keys MUST be sorted lexicographically in the canonical series name. When a tag key is repeated, the last value in the submitted name MUST win. The rendered series `name` is the canonical tagged string, and the Graphite JSON `tags` object contains `name` plus each canonical tag.

**`DROP-TAG-02` — Tag selection and invalid segments.** `seriesByTag('name=...','key=value')` MUST return matching canonical series, and a direct query using the canonical tagged name MUST return the same points and tags. A tag segment without `key=value` form invalidates that input record and MUST NOT create a series.

### 4.5 Render response shape and grids

**`DROP-API-01` — Graphite JSON shape.** A Graphite-style render endpoint MUST accept repeated `target` query parameters plus Unix `from`, `until`, and `format=json`, and return a JSON list of objects with `target` and `datapoints` where each datapoint is `[value, timestamp]`. The runner also supports the carbonserver `metrics` response shape through the target's `render.style` setting.

**`DROP-API-02` — Query grid and null padding.** On the reference 60-second schema, an existing render series is emitted on the aligned query grid: its first slot is the first step-aligned timestamp strictly after `from`, and it continues through `until` with `null` for missing steps. Leading steps before the first stored sample are emitted as `null` (the series does not start at the first stored sample). A sample exactly at `from` is excluded by that query; the same sample is included when it lies strictly inside `(from, until]`. When `from` and `until` fall in the same step interval, the oracle's zero-length range still includes the next aligned slot as its single datapoint. An existing series queried over a window with no stored samples returns the aligned grid of `null` datapoints rather than no series. A metric that does not exist, a window entirely in the future, or a window entirely older than the effective retention window returns no series.

**`DROP-API-03` — Series identity.** Each returned series MUST have the exact Graphite target name expected by the query. Aliasing functions change the name as defined in `docs/contract/functions.md`. A target MUST NOT return duplicate series names, unexpected extra series, or missing expected series.

### 4.6 Counters and derivative semantics

**`DROP-VAL-01` — Counters are query-time transforms.** Counter metrics are stored as numeric samples. `nonNegativeDerivative` computes the difference from the previous step: the first sample is `null`, an increase yields the delta, and a decrease (reset) yields `null` rather than a negative derivative.

### 4.7 Starter Graphite function set

The starter set is normative at the exact signatures, output names, and results documented in `docs/contract/functions.md`. It covers:

**`DROP-FN-01` — Combine functions.** `sumSeries`, `averageSeries`, `maxSeries`, and `diffSeries` align operands on the query grid and ignore a missing operand for `sumSeries`, `averageSeries`, and `maxSeries`. For `diffSeries`, the pinned Graphite behavior when the first operand is missing and the subtracted operand is present is to return the present operand unchanged; implementations MUST reproduce that observed behavior.

**`DROP-FN-02` — Value and alias transforms.** `scale`, `offset`, `aliasByNode`, and unchanged raw-series naming preserve timestamps and emit the expected values and names.

**`DROP-FN-03` — Gap functions.** Gap functions operate on the aligned grid from `DROP-API-02`. `keepLastValue` carries the previous value forward across missing steps, while leading `null` steps before any stored value remain `null`. `transformNull` replaces missing steps, including leading grid `null` steps, with the specified replacement value.

**`DROP-FN-04` — Counter function.** `nonNegativeDerivative` follows [Section 4.6](#46-counters-and-derivative-semantics).

**`DROP-FN-05` — Summarize.** `summarize(metric, "2min", "sum")` groups samples into epoch-aligned two-minute buckets spanning the aligned grid and emits one value per bucket at the bucket start timestamp, including empty and trailing `null` buckets. The bucket span starts at the interval-aligned bucket containing the first grid slot and ends at the interval-aligned bucket after the grid's exclusive end (`series.end` rounded up to the next interval boundary); a bucket with no stored samples emits `null`.

**`DROP-FN-06` — Moving average profile override.** `movingAverage(metric, 2)` uses the trailing two-point window including the current step on `graphite-web`: the first point is available. Under the legacy `graphite-api` profile the expected result has `null` at the first point and lags by one step; this divergence is pinned by `profile_overrides.graphite-api` in the fixture.

**`DROP-FN-07` — Canonical function names.** Returned series names MUST match Graphite's canonical target strings exactly, including argument quoting, whitespace, and combined-function naming. Semantically equal but textually different names fail conformance.

### 4.8 ClickHouse storage assertions

These clauses apply only when a target claims the `storage` capability.

**`DROP-STO-01` — Raw stored values and duplicate collapse.** Accepted samples MUST be persisted in ClickHouse with their metric, timestamp, and numeric value before render functions run. When multiple writes share `(metric, timestamp)`, a storage assertion MUST observe the last written value exactly once. The starter assertion uses `graphite.metrics` with `ReplacingMergeTree(received_at)` and `FINAL`.

**`DROP-STO-02` — Effective retention compatibility.** A ClickHouse-backed drop-in MUST make out-of-retention samples unobservable in the same way as the configured Graphite retention policy. For the starter `60s:24h` profile this means a 24-hour effective window. Physical table TTL alone is not sufficient, because ClickHouse TTL cleanup is asynchronous and the current example DDL uses a 30-day TTL; the port must enforce the effective policy at ingest or query time.

**`DROP-STO-03` — Storage aggregation and rollup equivalence.** A ClickHouse-backed drop-in that accepts multi-archive `storage-schemas.conf` retentions and `[whisper] aggregation-file` MUST apply `storage-aggregation.conf` with the pinned go-carbon v0.19.1 / go-whisper semantics:

- Rules are matched in file order against the metric name. An unmatched metric, and every metric when `aggregation-file` is empty, uses the go-carbon default `xFilesFactor = 0.5` with `aggregationMethod = average`.
- Supported methods are `average` (`avg`), `sum`, `min`, `max`, and `last`. For a propagation from a higher-precision archive with step `h` to a lower-precision archive with step `l`, let `n = l / h` be the number of higher-archive slots in the lower interval `[start, start + l)`, where `start` is aligned to `l`. Values are taken in ascending timestamp order from the higher archive only. The aggregate is computed over the `k` known values when `float32(k) / float32(n) >= xFilesFactor` (with `xFilesFactor` converted to `float32` as go-carbon does).
- If `k = 0` or the threshold is not met, that lower interval is not updated; any previously stored lower-archive value remains. Propagation cascades to a still-coarser archive only when at least one interval in the immediately lower archive propagated, matching go-whisper.
- Materialized rollups in ClickHouse MUST be stored per archive step so raw rows and coarser-archive rows at the same timestamp cannot collapse: go-carbon-rs uses `<table>_rollups` keyed by `(metric, step, timestamp)` with `ReplacingMergeTree(received_at)` and `FINAL` last-write-wins, while raw rows remain in `<table>` under `DROP-STO-01`. Query-time aggregation over the raw rows of the next finer archive and the materialized rollup rows MUST produce the same value for any interval that meets the threshold; consumers MAY use either view as long as the observed samples match the oracle's archive.
- The observable check is the `go-carbon-rs` oracle parity scenario `storage_aggregation_rollups`, which runs the oracle and Rust subject over a multi-archive schema and `storage-aggregation.conf` fixture and compares raw and aggregated archive values exactly.

### 4.9 Configuration compatibility

**`DROP-CFG-01` — Reference configuration acceptance.** The pinned go-carbon binary MUST accept the valid reference configuration in `signals/config-valid/go-carbon.conf`, including `[common]`, `[whisper]`, `[cache] write-strategy = "max"`, TCP `2003`, pickle `2004`, tag settings, carbonserver, disabled UDP/carbonlink/gRPC, and the accompanying `storage-schemas.conf` and `storage-aggregation.conf`.

**`DROP-CFG-02` — Unsupported option rejection.** A configuration with `[cache] write-strategy = "bogus"` MUST be rejected with a non-zero validation result. The reference diagnostic includes the fragments `write-strategy` and `support only` (matched case-insensitively).

A port that claims `config.check` MUST accept the valid sample and reject the invalid sample. Its configuration checker MAY be invoked through the target's configured `config_check.command`; the suite tests the accept/reject decision and required diagnostic substrings, not internal parser structure.

Configuration samples in a signal directory are validated with that directory as the working directory so relative schema and aggregation paths resolve as they do for go-carbon.

## 5. Signal Traceability

Every starter signal maps to one or more normative clauses. The suite currently contains 16 signals.

| Signal | Clauses | Capabilities | Profiles | Purpose |
| --- | --- | --- | --- | --- |
| `plaintext-gauge` | `DROP-ING-01`, `DROP-API-02` | `ingest.plaintext`, `render` | all | Plaintext gauge values, boundary exclusion, aligned null grid |
| `pickle-ingest` | `DROP-ING-03` | `ingest.pickle`, `render` | all | Pickle protocol 2 framing and duplicate collapse |
| `timestamp-duplicates` | `DROP-TIME-01` | `ingest.plaintext`, `render` | all | Out-of-order acceptance and last-write-wins |
| `malformed-lines` | `DROP-ING-02` | `ingest.plaintext`, `render` | all | Per-line rejection without corrupting valid points |
| `out-of-retention` | `DROP-TIME-02` | `ingest.plaintext`, `render` | all | 24-hour retention does not overwrite recent samples |
| `future-clipped` | `DROP-TIME-03` | `ingest.plaintext`, `render` | all | Future sample is not visible through render |
| `tags-normalization` | `DROP-TAG-01`, `DROP-TAG-02` | `ingest.plaintext`, `render`, `tags` | `graphite-web` | Tag ordering, duplicate tags, invalid segments, `seriesByTag` |
| `function-combine` | `DROP-FN-01`, `DROP-FN-07` | `ingest.plaintext`, `render` | all | Combine operand alignment and missing-operand behavior |
| `function-transforms` | `DROP-FN-02`, `DROP-FN-07` | `ingest.plaintext`, `render` | all | Scale, offset, alias, and raw naming |
| `function-gaps` | `DROP-FN-03`, `DROP-FN-07` | `ingest.plaintext`, `render` | all | `keepLastValue` and `transformNull` on the aligned grid |
| `function-counter` | `DROP-VAL-01`, `DROP-FN-04` | `ingest.plaintext`, `render` | all | Non-negative derivative and reset suppression |
| `function-summarize` | `DROP-FN-05`, `DROP-FN-07` | `ingest.plaintext`, `render` | all | Epoch-aligned two-minute buckets spanning the aligned grid |
| `function-moving-average` | `DROP-FN-06`, `DROP-FN-07` | `ingest.plaintext`, `render` | all | Trailing window and legacy profile override |
| `config-valid` | `DROP-CFG-01` | `config.check` | all | Reference go-carbon configuration accepted |
| `config-invalid` | `DROP-CFG-02` | `config.check` | all | Unsupported cache strategy rejected |
| `clickhouse-stored-values` | `DROP-STO-01` | `ingest.plaintext`, `storage` | all | Raw ClickHouse rows and last duplicate value |

Profiles and target capabilities decide applicability. In particular, `clickhouse-stored-values` is skipped on the reference Graphite target, and `tags-normalization` is skipped on `graphite-api`.

## 6. Explicit Exclusions

The following are outside version `0.1.0` of this contract. A target is not judged on them, and a Lean model is not required to prove them to satisfy this contract:

- Carbon UDP ingest, gRPC, protobuf, msgpack, and other non-plaintext/non-pickle protocols.
- Carbonlink recent-point cache queries (`[carbonlink]` listener and cache-query protocol). go-carbon-rs is an ingestion slice with a ClickHouse read path: dashboards read recent points through graphite-api-rs directly from ClickHouse, with visibility bounded by the ingest `[clickhouse] flush-interval` (default 1s) and the graceful shutdown flush. Enabling `[carbonlink]` is a named startup error (`carbonlink.enabled`); see go-carbon-rs [ADR 0001](https://github.com/zerosoul13/go-carbon-rs/blob/main/docs/adr/0001-carbonlink-out-of-scope.md).
- Metric names containing invalid UTF-8 bytes. ClickHouse `String` columns and the Graphite HTTP/JSON query API are UTF-8, so raw non-UTF-8 metric-name bytes are not a supported drop-in surface. go-carbon-rs rejects and drops such points on plaintext and pickle input with the named `brownfield_ingest_points_rejected_total{reason="invalid_name"}` counter rather than storing raw bytes; NUL-byte and Whisper-path-overlong names refused by the oracle's store remain dropped alike. See the go-carbon-rs [compatibility matrix and deliberate deviations](https://github.com/zerosoul13/go-carbon-rs/blob/main/README.md#deliberate-deviations-and-gaps).
- Pickle protocols other than protocol 2, including streaming/incremental unpickling beyond the length-prefixed payload used by the suite.
- Physical Whisper file layout, hashing, orphan file materialization, and migration of existing Whisper data to ClickHouse.
- Rollup methods or archive-selection behavior not expressible in `storage-aggregation.conf` (for example `percentile` or `mix` aggregation methods, online migration, and backfill tooling).
- Graphite UI, composer, dashboards, events, annotations, authentication, authorization, and HTTP caching.
- Graphite functions outside the starter set in `docs/contract/functions.md`, including graphical, layout, legend, color, and image-rendering options.
- Legacy tag APIs for targets that do not expose Graphite 1.x `seriesByTag` behavior. Such targets may use the `graphite-api` profile and skip `tags-normalization`.
- Query options not exercised by the suite, including `maxDataPoints`, `consolidateBy`, line-mode variants, timezone display formatting, and non-JSON render formats.
- Whether a future-dated sample is physically accepted before wall-clock visibility; only its render visibility is constrained.
- Storage engine internals, table partitioning, compression, replication, sharding, cluster behavior, and physical TTL cleanup timing.
- Performance, latency, throughput, concurrency, memory bounds, high availability, failover, and internal operational metrics.
- Carbon TCP authentication, TLS, rate limiting, tenancy isolation, and abuse controls.
- Full go-carbon configuration coverage beyond the two starter config signals, the named reference sections, and the explicit inert-setting exclusions below:
  - Serving go-carbon's HTTP query/TSDB API (`[carbonserver]`) from `go-carbon-rs`: the reference `[carbonserver]` section is accepted for compatibility (`DROP-CFG-01`) and emits a named warning when enabled, but Graphite query/render APIs are delegated to `graphite-api-rs` over ClickHouse (BRO-4; [go-carbon-rs ADR 0001](https://github.com/zerosoul13/go-carbon-rs/blob/main/docs/adr/0001-inert-go-carbon-config-exclusions.md)).
  - `tagdb-*` synchronization and local tagdb storage in `go-carbon-rs`: tagged metric normalization is in scope (the `DROP-TAG-01`/`DROP-TAG-02` ingest split), but `tagdb-url`, `tagdb-timeout`, `tagdb-chunk-size`, `tagdb-update-interval`, and `local-dir` are excluded and emit a named `tags.tagdb` warning when `[tags] enabled = true` ([go-carbon-rs ADR 0001](https://github.com/zerosoul13/go-carbon-rs/blob/main/docs/adr/0001-inert-go-carbon-config-exclusions.md)).
  - Whisper persister/storage options in `go-carbon-rs` (`[whisper]` `data-dir`, `workers`, `max-updates-per-second`, `sparse-create`, `physical-size-factor`, `flock`, `hash-filenames`, `remove-empty-file`, `online-migration-rate`, `online-migration-global-scope`, and any `[persister]` section), `[common]` compatibility fields other than `metric-endpoint`, `[[logging]]`, and `[dump]` USR2 dump/restore: excluded under the ClickHouse sink; non-default ignored values emit named warnings, and `[persister]` is rejected with a named startup error ([go-carbon-rs ADR 0001](https://github.com/zerosoul13/go-carbon-rs/blob/main/docs/adr/0001-inert-go-carbon-config-exclusions.md)). `[whisper] aggregation-file` rollups are implemented by BRO-30 (`DROP-STO-03`), not excluded; `[dump]` remains tracked by BRO-35.
  - go-carbon metric-name rewriters: pinned go-carbon v0.19.1 has no rewriter configuration surface; a top-level `rewriter` or `rewriters` section/key is rejected at startup with a named error ([go-carbon-rs ADR 0001](https://github.com/zerosoul13/go-carbon-rs/blob/main/docs/adr/0001-inert-go-carbon-config-exclusions.md)).

## 7. Known Gaps and Integration Obligations

These items were recorded at contract version `0.1.0` and must be resolved or explicitly accepted before a release claim:

1. **Suite location (resolved).** The product owner selected the `zerosoul13/graphite-rs-stack` repository. The suite lives at its root in `conformance/`, `signals/`, `targets/`, `docs/contract/`, and `proofs/lean/`.
2. **Container execution is verified in CI; the local sandbox has no Docker/Podman runtime.** Local evidence was produced with the pinned go-carbon, Graphite-web, and legacy graphite-api processes and Whisper. The Compose definitions run in GitHub Actions on `.github/workflows/conformance.yml` in the required `rust-compose` job (`make up`, `scripts/verify.sh`, conformance against `targets/graphite-rs-stack.json`, and `make metric-smoke`); the green main run at https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50169059541 passes all 16 starter signals with exit code `0` plus `5/5` verify checks and `35/35` metric-smoke checks.
3. **ClickHouse runtime smoke runs in CI.** The storage adapter passes its unit tests, and CI runs `scripts/clickhouse_smoke.py` against the pinned ClickHouse container. A local container smoke remains optional for contributors with Docker or Podman installed.
4. **ClickHouse retention mismatch.** The example ClickHouse DDL uses a 30-day TTL while the reference retention signal requires an effective 24-hour window. See `DROP-STO-02`; implementers must enforce the configured retention policy rather than assuming the TTL removes data in time.
5. **Rust stack coverage is partial (starter slice passes).** `targets/graphite-rs-stack.json` defines the concrete Compose target and claims plaintext/pickle ingest, render, tags/`seriesByTag`, ClickHouse storage, and go-carbon config checks. `go-carbon-rs` supplies ingestion, tag normalization, effective 24-hour retention, storage writes, and go-carbon config acceptance; `graphite-api-rs` supplies the starter function set, tags/`seriesByTag`, the aligned `(from, until]` grid with leading nulls and empty-window null series (`DROP-API-02`), and future clipping. Combined local conformance passes all 16 starter signals, and the containerized CI stack passes all 16 starter signals in the same suite with exit code `0` ([run](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50169059541)). Implementation-refinement proofs are not yet checked, so no release claim may say "drop-in" until the applicable suite passes in CI and the Lean proof obligations are complete.
6. **Coverage is intentionally small.** The starter set prioritizes a reviewable weekend milestone. Additional functions, protocols, config options, and storage paths require new fixtures and a contract revision where they add or tighten obligations.
7. **Rollup equivalence is parity-evidenced but not yet a starter signal or refinement-proved.** Contract `0.2.0` adds `DROP-STO-03`. The `go-carbon-rs` parity scenario `storage_aggregation_rollups` covers the aggregation methods, `xFilesFactor` threshold, and multi-archive propagation against go-carbon v0.19.1, and `proofs/lean/ContractProofs/Aggregation.lean` models the same decisions; no starter conformance signal exercises rollups yet, and implementation refinement is not proved.

## 8. Formal Equivalence and Lean 4 Proof Obligations

For a profile `p`, let `Signals(p)` be the applicable starter signals. A target `T` satisfies this contract when:

```text
Compat_p(T) := forall s in Signals(p), Compare(expected_s(p), Observe(T, s)) = empty
```

`Observe` covers wire classification, accepted sample state, query-time series output, config acceptance, and (when claimed) raw storage rows. `Compare` is the normalization and tolerance relation in [Section 3.3](#33-equivalence-and-tolerances).

Lean 4 proofs should model these normative obligations directly, with the pinned oracle version recorded as the reference:

- **Ingest model:** prove that plaintext and pickle decoders accept the covered valid inputs (including numeric fractional timestamps truncated to int64 seconds), reject malformed/non-numeric/`NaN` inputs without affecting neighbors, and apply last-write-wins on `(metric, timestamp)`.
- **Tag model:** prove canonical tag ordering, last duplicate tag value, invalid-segment rejection, and `seriesByTag` selection.
- **Time model:** prove `(from, until]` window membership, 60-second aligned grid generation with leading and missing `null` padding (including the empty-data-window null series), out-of-order sorting, 24-hour retention behavior, and clipping of future samples from render output.
- **Function model:** prove each starter function's result, output name, missing-operand behavior, and the `graphite-web` versus `graphite-api` `movingAverage` distinction from `docs/contract/functions.md`.
- **Storage model:** prove insertion and duplicate replacement for `graphite.metrics` and prove that out-of-retention rows are unobservable in the effective query view when `storage` is claimed.
- **Storage aggregation model:** model the `storage-aggregation.conf` methods (`average`/`avg`, `sum`, `min`, `max`, `last`), the `xFilesFactor` propagation threshold, and multi-archive cascade rules, and prove the fixture aggregate values used by `storage_aggregation_rollups`.
- **Config model:** prove acceptance of the valid reference sample and rejection of the unsupported `write-strategy` sample.

A proof may abstract away implementation details, but it MUST not contradict a clause or uncovered behavior without a recorded contract change. The executable suite is the release cross-check for the Lean model.

Model-level theorems in `proofs/lean` and component proof directories do **not**
by themselves establish that the Rust implementation refines the model. A
capability may be labelled **Proven drop-in** only after an implementation
refinement proof exists and CI validates it under
[ADR 0002](../adr/0002-lean-implementation-refinement-proof-bar.md) and
[`docs/plan/lean-implementation-refinement.md`](../plan/lean-implementation-refinement.md).
Each component maintains one proof-status table per contract clause in
`docs/proof-status.md`; the README Proof Wall and clause table use only the
five shared statuses (`Proven drop-in / Tested (proof pending) / Partial / Gap /
Out of scope`).

## 9. Change Control and Review

The contract uses semantic-like versioning:

- **Patch** (`0.1.x`): wording, references, and clarifications that do not change pass/fail behavior.
- **Minor** (`0.x.0` / `1.x.0`): additive clauses, signals, or function coverage that do not weaken existing obligations.
- **Major** (`1.0.0` onward): changing or removing an obligation, changing an oracle pin, adding a profile override, or tightening behavior in a way that can fail an existing passing target.

Rules:

1. An expected-output change MUST cite the oracle version and the signal it affects, and MUST be reviewed before merge.
2. Adding a signal normally requires only a new signal directory (`fixture.json`, `expected.json`, and any sample config files it references) plus an update to the traceability table and function documentation if the signal adds function coverage.
3. `profile_overrides` are permitted only for a documented, pinned oracle divergence and must name the affected profile and signal.
4. A target is release-ready only when CI runs the applicable signals and produces exit code `0` with no failed or errored observations.
5. Product-owner approval on `BRO-1` on 2026-12-17 records this version as the reviewed contract. Any later semantic change requires a new contract version and must update the referenced port and proof tasks together.
6. An oracle pin change MUST be reviewed under this section, recorded in an ADR under `docs/adr/`, and applied together to `oracles/pins.json`, `docs/oracle-matrix.md`, the pin tables in Section 2, target `oracles` metadata, reference Dockerfiles, and component oracle build scripts. `scripts/check_oracle_pins.py` enforces this consistency in CI, and the nightly drift watch reports newer upstream releases without silently upgrading any pin.
7. A contract change, new clause, or evidence change MUST update the affected component's `docs/proof-status.md` clause table and README compatibility matrix in the same change. A **Proven drop-in** row requires a machine-checked Lean implementation-refinement proof recorded in `proofs/lean/refinement-manifest.json` with matching Rust source hashes; `scripts/proof_freshness.py` enforces the clause table schema, complete clause coverage, status vocabulary, evidence references, and the no-false-proven rule. Removing or weakening a clause's proof obligation requires an ADR amendment under this section.

Review checklist:

- [x] Primary oracle pins and local override behavior accepted.
- [x] Starter signal set and function set accepted as the milestone boundary.
- [x] Exclusions and known gaps accepted for v0.1.0.
- [x] Suite location selected: `zerosoul13/graphite-rs-stack` repository root.
- [x] Port tasks and Lean proof work linked to the approved contract version.

