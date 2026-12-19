# Adversarial parity corpus and runner (BRO-48)

Hostile, deterministic oracle-vs-Rust parity checks for the three drop-in
components and the end-to-end stack query path. The point is falsification:
each case is compared against the pinned oracle binaries/sources on identical
inputs, and every mismatch is recorded with an exact oracle output, exact Rust
output, a verdict, and a disposition.

Pinned oracles (see [`oracles/pins.json`](../oracles/pins.json)):

| Component | Oracle pin | Rust subject |
| --- | --- | --- |
| `api` | Graphite-web 1.1.10 (`6d5d845`) and graphite-api 1.1.3 (`00a0e5b`) | `graphite-api-rs` |
| `cache` | go-carbon v0.19.1 (`9a857e8`) + Whisper 1.1.10 (`51f798f`) | `go-carbon-rs` |
| `relay` | carbon-relay-ng v1.5.22 (`e1c18be`) | `carbon-relay-rs` |
| `stack` | go-carbon v0.19.1 (`9a857e8`) + Whisper 1.1.10 (`51f798f`) + Graphite-web 1.1.10 (`6d5d845`) | `go-carbon-rs` + ClickHouse + `graphite-api-rs` |

The runner emits the evidence `oracle_pins` metadata from
[`oracles/pins.json`](../oracles/pins.json) at run time; `tests/test_adversarial.py`
fails if this table or the emitted metadata drifts from the manifest.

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
  Whisper path/filename, empty dot segments, leading dot, `/`, and trailing
  dot; including the QA DEF-006 repro names).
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
cache, and stack components (`CLICKHOUSE_USER`/`CLICKHOUSE_PASSWORD` are sent
when set, otherwise ClickHouse's default user is used). `Makefile` exposes
`make adversarial`.

### Disposition gate and CI wiring

`--gate` evaluates every case after applying `dispositions.json` and exits
non-zero on any unexpected divergence. A non-passing case is accepted only with
an explicit disposition: `tracked` (with `issue` and `note`), `out-of-scope`
(with `note`), or `deliberate-out-of-scope` (with `note`). A `deliberate_difference`
verdict requires `deliberate-out-of-scope`; a divergence whose disposition says
`fixed` (a regression), or has no disposition, fails the gate. The runner still
writes the full evidence artifact with a `gate` section (`status`, `checked`,
`unexpected`, `accepted`). `--gate-only REPORT` applies the same gate to an
existing evidence artifact without running oracles (use `--dispositions` for a
custom policy). Unit fixtures for the gate live in
`tests/fixtures/adversarial/` (`unexpected_divergence.json`,
`clean_with_dispositions.json`, `expected_dispositions.json`), and
`tests/test_adversarial.py` asserts both accepted tracked/deliberate evidence
and the failure fixture.

CI runs the full corpus in the nightly `adversarial-corpus` job in
`.github/workflows/nightly-drift-watch.yml` (also runnable via
`workflow_dispatch`), passing `--gate`; it uploads
`reports/nightly/adversarial.json` and `reports/nightly/adversarial.log` as the
`nightly-adversarial` artifact and fails on unexpected divergences.
`scripts/drift_watch.py` classifies the gated artifact as a regression if it
fails.

The first gated nightly run on current component heads surfaced three legacy
`graphite-api` 1.1.3 render divergences that were not yet dispositioned:
`gaps-keepLastValue-limit` (legacy trailing-gap limit uses `< limit` while Rust
and graphite-web fill up to `limit`), `divide-missing-divisor` (legacy HTTP 500
vs Rust HTTP 200 null series), and `time-relative` (legacy ignores the request
`now` and uses wall-clock time; Rust honors `now`). All three are explicitly
tracked under BRO-50 (render argument/error and legacy wall-clock `now` edges),
so the gate accepts them while still failing any new divergence.

Oracle prerequisites for the nightly job (all pinned by `oracles/pins.json`):

- **Oracle binaries** (Go): build the Go oracles with the component build scripts at the pinned commits:
  - Go 1.24.x: run `scripts/build-oracle.sh` in a `go-carbon-rs` checkout
    (`go-carbon v0.19.1` + `whisperdump` from the component's
    `scripts/oracle/whisperdump`).
  - Go 1.26: run `scripts/build-oracle.sh` in a `carbon-relay-rs` checkout
    (`carbon-relay-ng v1.5.22`).
  - Copy `go-carbon`, `whisperdump`, and `carbon-relay-ng` into one
    `--oracle-bin-dir`.
- **Rust subjects** (Rust 1.95.0): build current component `main` with
  `cargo build --locked --release --bin go-carbon-rs`,
  `--bin graphite-api`, and `--bin carbon-relay` from `go-carbon-rs`,
  `graphite-api-rs`, and `carbon-relay-rs` checkouts.
- **Graphite-web 1.1.10 oracle (API + stack components)**: requires **Python
  3.9** because the pinned Django 2.2.28 dependency does not support newer
  Pythons. Install the pinned web dependencies (`Django==2.2.28`,
  `django-tagging==0.4.6`, `pytz==2024.2`, `pyparsing==2.4.7`, `six==1.16.0`,
  `sqlparse==0.5.5`, `urllib3==1.26.20`, `cairocffi==1.7.1`,
  `whitenoise==4.1.4`) and `Whisper 1.1.10` (tarball SHA-256
  `f6535b4e73766ea745606f8a9b16080efa69e5756cda5f7b9d1457dd9515d99a`) into a
  Python 3.9 venv. Extract the `Graphite-web 1.1.10` source tarball (SHA-256
  `1ac42a2871ea58b76b42aa3671affb87c7a92616e949bf1312fca831075a501b`) and pass
  `--python-web`, that venv's `site-packages` as `--python-web-site-packages`,
  and the extracted source root as `--graphite-web-src`.
- **Legacy graphite-api 1.1.3 oracle**: requires Python 3.11 (`structlog
  26.1.0` requires Python >= 3.10); install `Flask==2.0.3`, `Werkzeug==2.0.3`,
  `Jinja2==3.0.3`, `MarkupSafe==2.1.5`, `itsdangerous==2.0.1`, `click==8.0.4`,
  `blinker==1.9.0`, `PyYAML==6.0.5`, `cairocffi==1.7.1`, `pyparsing==3.3.4`,
  `pytz==2026.6`, `six==1.17.0`, `structlog==26.1.0`, `tzlocal==2.1`, and
  `gunicorn==23.0.0` into a Python 3.11 venv. Check out `brutasse/graphite-api`
  at `00a0e5bae2c03b9b824b6e22341525ef7ee0a91c` and pass the checkout as
  `--graphite-api-oracle-dir` and that venv's interpreter as `--python-api`.
- **ClickHouse**: HTTP endpoint at `--clickhouse-url` (the nightly job uses the
  stack-pinned `clickhouse/clickhouse-server:26.3.78.119` service); the runner
  creates and drops its own per-run databases.

Checks that run in CI without oracle binaries:

```bash
python3 -m unittest tests.test_adversarial -v
python3 adversarial/run.py --gate-only reports/adversarial.json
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
| cache | 10 | 10 | 0 | 0 |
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
  path/filename components are dropped like go-carbon v0.19.1; untagged names
  normalize to the oracle's Whisper-path identity (empty dot segments collapse,
  leading dots drop, `/` becomes `.`, trailing dot preserved; BRO-51/DEF-006).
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

Out of contract scope (recorded, not claimed): `maxDataPoints` and
`noNullPoints` (contract §6), non-JSON formats, and the ADR 0005 burst-intake
difference during a destination outage (observed 45/50 delivered by oracle vs
50/50 by Rust for a 50-line outage burst).

Known coverage gaps in this corpus: go-carbon config accept/reject edges are
coordinated with BRO-32 and exercised by the existing conformance
`config-valid`/`config-invalid` signals; multi-archive rollup scenarios remain
covered by the go-carbon-rs parity harness (`reports/parity-report.json`).
