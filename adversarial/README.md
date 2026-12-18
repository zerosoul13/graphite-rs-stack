# Adversarial parity corpus and runner (BRO-48)

Hostile, deterministic oracle-vs-Rust parity checks for the three drop-in
components and the end-to-end stack query path. The point is falsification:
each case is compared against the pinned oracle binaries/sources on identical
inputs, and every mismatch is recorded with an exact oracle output, exact Rust
output, a verdict, and a disposition.

Pinned oracles (see [`oracles/pins.json`](../oracles/pins.json)):

| Component | Oracle pin | Rust subject |
| --- | --- | --- |
| `api` | Graphite-web 1.1.10 (`6d5d845`) and graphite-api 1.1.3 (`0886b7a`) | `graphite-api-rs` |
| `cache` | go-carbon v0.19.1 (`9a857e8`) + Whisper 1.1.10 | `go-carbon-rs` |
| `relay` | carbon-relay-ng v1.5.22 (`e1c18be`) | `carbon-relay-rs` |
| `stack` | go-carbon v0.19.1 + Whisper 1.1.10 + Graphite-web 1.1.10 | `go-carbon-rs` + ClickHouse + `graphite-api-rs` |

## Layout

- `corpus/api.json` — hostile render cases: `(from, until]` and alignment
  boundaries, leading gaps, empty/zero-width/reversed/future windows, empty and
  non-finite stored values, negative/large/tiny values, divide-by-zero,
  combine/gap/counter/derivative/movingAverage/summarize/alias/tag functions,
  canonical function names and case sensitivity, tagged series and
  `seriesByTag`, globs/multiple targets, malformed targets, relative/absolute
  time expressions, timezone/JSONP/format/maxDataPoints/noNullPoints edges.
  Evaluated against both pinned API oracles with the matching Rust profile.
- `corpus/cache.json` — plaintext values bits, malformed lines, duplicate and
  out-of-order writes, epoch alignment, tag normalization, within-retention
  future points, retention margins, and metric-name edges (NUL, over-long
  Whisper path/filename, empty dot segments).
- `corpus/relay.json` — 35 startup config accept/reject edges (destination
  matchers/options, zero numeric options, route types, `[init]` commands,
  unsupported features) and 20 wire cases (routing/matcher precedence,
  duplicate routes/destinations, validation levels, `validate_order`,
  consistent hashing, malformed pickle frames, spool outage replay, and the
  ADR 0005 deliberate burst-intake difference).
- `corpus/stack.json` — plaintext ingest through the full Rust stack
  (`go-carbon-rs` → ClickHouse → `graphite-api-rs`) versus the pinned oracle
  stack (`go-carbon` → Whisper → Graphite-web), including tags, duplicates,
  functions, retention, future clipping, and stored `+Inf`.
- `oracles/graphite_api_oracle.py` — runs pinned graphite-api 1.1.3 in-process
  via Flask's test client with a pinned clock and Cairo stubs (JSON only).
- `oracles/graphite_web_oracle.py` — runs pinned Graphite-web 1.1.10 in-process
  via Django's test client, seeded from Whisper or querying a go-carbon Whisper
  tree written by the oracle stack.
- `oracles/gw_settings.py` — minimal Graphite-web settings for the adapter.
- `run.py` — standard-library runner; writes the evidence artifact.
- `dispositions.json` — per-case triage disposition (`fixed`, `tracked`,
  `out-of-scope`, `deliberate-out-of-scope`), notes, and follow-up issue ids.
- `../reports/adversarial.json` — checked-in evidence artifact from the latest
  run (all case inputs, exact oracle and Rust outputs, verdicts, dispositions).
- `../tests/test_adversarial.py` — CI unit checks for corpus integrity and
  evidence/disposition consistency (no oracle processes required).

## Running

```bash
python3 adversarial/run.py --components all \
  --oracle-bin-dir /path/to/pinned/oracle/binaries \
  --graphite-api-oracle-dir /path/to/pinned/graphite-api-1.1.3 \
  --graphite-web-src /path/to/pinned/graphite-web-1.1.10 \
  --python-api /path/to/venv-with-graphite-api-deps/bin/python \
  --python-web /path/to/python3.9 \
  --python-web-site-packages /path/to/graphite-web-whisper-site-packages \
  --go-carbon-rs /path/to/go-carbon-rs \
  --graphite-api-rs /path/to/graphite-api \
  --carbon-relay-rs /path/to/carbon-relay \
  --clickhouse-url http://127.0.0.1:8123 \
  --output reports/adversarial.json
```

`--oracle-bin-dir` contains `carbon-relay-ng`, `go-carbon`, and `whisperdump`
(built by the component oracle harness scripts or the pinned reference build).
Component subsetting works with `--components api`, `cache`, `relay`, or `stack`
(comma-separated). The runner needs a ClickHouse HTTP endpoint for the API,
cache, and stack components. `Makefile` exposes `make adversarial`.

Checks that run in CI without oracle binaries:

```bash
python3 -m unittest tests.test_adversarial -v
```

The API/cache/stack cases are deterministic; cache and stack materialize
timestamps relative to a recorded run timebase (`timebase` in the artifact),
while API cases pin an explicit `now` and fixed epoch base.

## Comparison rules

- A render case passes when both responses have the same HTTP status; for 200
  responses, normalized series names, timestamps, and values must match
  (`rel: 1e-6`, `abs: 1e-6`) and, on the primary Graphite-web profile, the
  `tags` map must match. Non-finite values (`NaN`, `±Inf`) normalize to `null`
  per contract §3.3. Error bodies are recorded verbatim; only status parity is
  scored because graphite-web (HTML errors) and graphite-api (JSON errors)
  disagree with each other on error bodies.
- Cache cases compare exact IEEE-754 bit patterns per stored metric/timestamp
  between Whisper (oracle) and ClickHouse `FINAL` rows (subject).
- Relay config cases compare startup accept/reject (listener ready vs process
  exit); wire cases compare exact per-sink delivered line byte sequences;
  outage replay compares delivered line sets.
- Stack cases compare normalized render output from the oracle Web stack and
  the Rust stack.

## What BRO-48 found

Full counts and exact outputs are in [`reports/adversarial.json`](../reports/adversarial.json).
Summary from the committed run:

| Component | Cases | Pass | Divergence | Deliberate |
| --- | ---: | ---: | ---: | ---: |
| api | 157 | 127 | 30 | 0 |
| cache | 9 | 8 | 1 | 0 |
| relay | 55 | 54 | 0 | 1 |
| stack | 12 | 12 | 0 | 0 |

Fixed in place in this change set (with regression tests):

- `graphite-api-rs`: non-finite stored values no longer fail the whole render
  with HTTP 503 and keep their grid slot (normalize to `null` per contract
  §3.3); `scale`/`offset`/`transformNull` names use Graphite's `%g` formatting;
  zero-width windows return 400 and reversed bounds swap like both oracles;
  serialized `tags` include the implicit `name` tag and Graphite-web's function
  argument tags (`scale`, `offset`, `transformNull`, `derivative`,
  `nonNegativeDerivative`, `movingAverage`, `summarize`, `aggregatedBy`);
  function lookup is case-sensitive; Graphite-invalid duration unit `m` is
  rejected. BRO-49 aligned the render grid with both pinned oracles: leading
  nulls from the first step-aligned slot after `from`, the aligned null grid
  for an existing series over an empty-data window, and `summarize` buckets
  spanning the aligned grid including empty and trailing null buckets
  (contract v0.3.0; regression tests in `series.rs`, `functions.rs`, and
  `http_integration.rs`).
- `go-carbon-rs`: metric names with NUL bytes or over-long Whisper
  path/filename components are dropped like go-carbon v0.19.1.
- `carbon-relay-rs`: empty destination matcher values (`prefix=` etc.) fail
  startup like upstream's tokenizer; zero values are accepted for numeric
  destination options where upstream accepts them (keeping `reconn=0` as a
  startup error to fail fast instead of upstream's ticker panic). All relay
  config and wire cases pass.

Tracked follow-ups (affected README/proof-status rows remain **Partial**):

- **BRO-50** — render error/argument-handling edges (non-positive
  `movingAverage` windows, out-of-range `aliasByNode`, malformed/numeric targets,
  oracle 500 vs Rust 400 error statuses, ATTime/timezone edges, legacy
  graphite-api wall-clock `now` quirk).
- **BRO-51** — `go-carbon-rs` empty-dot-segment metric-name normalization
  versus Whisper path layout.

Out of contract scope (recorded, not claimed): `maxDataPoints` and
`noNullPoints` (contract §6), non-JSON formats, and the ADR 0005 burst-intake
difference during a destination outage (observed 45/50 delivered by oracle vs
50/50 by Rust for a 50-line outage burst).

Known coverage gaps in this corpus: go-carbon config accept/reject edges are
coordinated with BRO-32 and exercised by the existing conformance
`config-valid`/`config-invalid` signals; multi-archive rollup scenarios remain
covered by the go-carbon-rs parity harness (`reports/parity-report.json`).
