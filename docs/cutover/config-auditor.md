# Config compatibility auditor

`scripts/audit_config.py` reads an existing `carbon-relay-ng` / `carbon-relay-rs`
TOML config, a `go-carbon` / `go-carbon-rs` TOML config, or a legacy
`graphite-api` YAML/Python config and classifies **every option** it finds:

| Status | Meaning | Fails audit? |
| --- | --- | --- |
| `accepted` | Parsed and effective in the Rust component. | No |
| `mapped` | Accepted, but provided by a different Rust/ClickHouse mechanism (the detail names the mapping, e.g. an environment variable or another service). | No |
| `inert` | Accepted by the parser but has no runtime effect. A known difference; details give the reason/ADR/gap. | No |
| `rejected` | Unsupported, invalid, or unknown. Carries a named `error` and an exact detail; the Rust component would fail startup or would silently ignore the option. | **Yes** |

Unknown options are always reported. `carbon-relay-rs` parses TOML without
`deny_unknown_fields`; an option it does not know would be silently dropped, so
the auditor rejects unknown top-level/route/instrumentation/init/AMQP options
with `relay.unknown-option` (or `relay.unknown-route-option`) instead of letting
them pass. `go-carbon-rs` uses `deny_unknown_fields`; unknown keys and sections
are rejected with `go-carbon.unknown-key` / `go-carbon.unknown-section`.

## Usage

```sh
python3 scripts/audit_config.py PATH [PATH ...] [--kind auto|relay|go-carbon|graphite-api] [--json]
```

- Dialect is auto-detected from filename and TOML/YAML shape; pass `--kind`
  when a file is ambiguous (for example a relay config named `config.conf`).
- Exit status: `0` = no rejected options; `1` = at least one rejected option (or
  a parse/read error, which is reported as a rejected `<parse>` / `<file>`
  finding); `2` = command-line usage error.
- `--json` emits `{"schema": 1, "ok": bool, "results": [{"path", "kind",
  "findings": [{"option", "status", "detail", "error", "value"}], "summary":
  {"accepted", "mapped", "inert", "rejected", "ok"}}]}`.
- Sensitive leaf names (`password`, `apikey`, `secret`, `token`) are redacted
  in output; their presence is still reported.

Example:

```sh
python3 scripts/audit_config.py deploy/carbon-relay/relay.ini
```

```text
PASS deploy/carbon-relay/relay.ini (relay)
  accepted instance — relay instance id (value: brownfield-stack)
  inert    log_level — accepted by the relay parser but has no effect (open gap relay.config.inert-fields) (value: info)
  accepted listen_addr — relay setting (value: 0.0.0.0:2003)
  ...
  accepted route[0].destinations[0].spool — disk spool during outages (value: true)
  summary: 12 accepted, 0 mapped, 1 inert, 0 rejected
RESULT: PASS — no rejected options
```

## What each dialect checks

### `relay` (carbon-relay-ng v1.5.22 / `carbon-relay-rs`)

Models `crates/relay/src/config.rs`, `main.rs` and `imperatives.rs`:

- Top-level settings: `instance` (non-empty required), listeners, timeouts,
  validation levels, `validate_order`, `prometheus_addr` (additive extension),
  `instrumentation`, `route`, `init.cmds`.
- `inert` upstream settings: `log_level`, `pid_file`, `max_procs`,
  `bad_metrics_max_age`, `first_only`; `admin_addr` / `http_addr` empty is
  accepted, non-empty is `inert` with the "ignored with a warning" note.
- Fail-closed features: non-empty `blocklist` / `blacklist`, `aggregation`,
  `rewriter` and `amqp.amqp_enabled=true` are `rejected` with
  `relay.unsupported.feature` and the relay's named error
  (`unsupported config: blocklist`, `...: aggregation`, `...: rewriter`,
  `...: amqp`). Disabled AMQP tables are `inert`.
- Routes: `sendAllMatch`, `sendFirstMatch`, `consistentHashing`,
  `consistentHashing-v2` and `grafanaNet` are accepted; other types (for
  example `kafkaMdm`, `pubSub`, `cloudWatch`) are `rejected` with
  `relay.unsupported.route-type` and every option of that route is listed as
  rejected.
- GrafanaNet: route-level `spool` is `inert` (accepted and ignored, same as
  upstream); empty `schemasFile` is `rejected` with
  `relay.invalid-grafana-net`.
- Carbon routes: destination options `flush`, `reconn`, `connbuf`, `iobuf`,
  `pickle`, `spool`, `spoolbuf`, `spoolmaxbytesperfile`, `spoolsyncevery`,
  `spoolsyncperiod`, `unspoolsleep` and matchers (`prefix`, `notPrefix`, `sub`,
  `notSub`, `regex`, `notRegex`). `spoolsleep` is `inert` (ADR 0005). Unknown
  destination options are `rejected` (`relay.unsupported.destination-option`);
  malformed words/values are `rejected` (`relay.invalid-destination`).
  `consistentHashing*` requires at least two destinations and forbids
  destination matchers.
- `[init] cmds`: `addRoute` for supported route types and options is accepted;
  unsupported commands (e.g. `addBlock`, `addDest`, unsupported route types,
  unknown options) are `rejected` with `relay.unsupported.init-command`.

### `go-carbon` (go-carbon v0.19.1 shape / `go-carbon-rs` pinned `4c77347`)

Models `crates/carbon/src/config.rs` of `go-carbon-rs`:

- Typed sections with `deny_unknown_fields`, kebab-case keys: `[common]`,
  `[whisper]`, `[cache]`, `[tcp]`, `[udp]`, `[pickle]`, `[tags]`,
  `[pprof]`, `[prometheus]`, `[clickhouse]`, and `[receiver.<name>]`.
- Rejections mirror the binary's named errors: `common.metric-endpoint`
  outside `""`/`"local"`, `whisper.enabled=false`, `workers=0`, empty
  `schemas-file`, non-empty `quotas-file`, `compressed=true`,
  `online-migration=true`, invalid `cache.write-strategy`, non-zero
  `cache.bloom-size`, `tcp.compression`, `carbonlink`/`grpc`/`tracing`
  enabled, `pprof.enabled=true`, invalid ClickHouse URL/identifiers/batch/TTL,
  invalid receiver protocols/compression, Prometheus endpoint/label conflicts,
  and wrong value types.
- Mappings: `common.metric-endpoint` → native `[prometheus]`; `[carbonserver]`
  → `graphite-api` (accepted but not served by `go-carbon-rs`; emits a named
  `carbonserver.enabled` warning when enabled).
- Inert compatibility settings: `[whisper]` storage settings replaced by
  ClickHouse (`data-dir`, `workers`, `hash-filenames`, …; non-default values
  emit named warnings), `[common]` user/log/graph prefix/max-cpu/
  metric-interval (non-default values emit named warnings), `[tags]` tagdb
  settings (normalization works when `enabled=true`; no tagdb sync, named
  `tags.tagdb` warning), `[dump]` (not implemented; `enabled=true` warns and
  tracks BRO-35), `[[logging]]` (not applied; emits a named warning), disabled
  `[carbonlink]` / `[grpc]` / `[tracing]` keys. All of these warnings are
  recorded in [go-carbon-rs ADR 0001](https://github.com/zerosoul13/go-carbon-rs/blob/main/docs/adr/0001-inert-go-carbon-config-exclusions.md).
  `[whisper] aggregation-file` is applied for multi-archive rollups (BRO-30).
- Named section rejections: `[persister]` and `rewriter`/`rewriters` are
  rejected as `go-carbon.rejected.<section>`; go-carbon v0.19.1 has no such
  configuration surface.
- `[clickhouse]` is the accepted storage mapping (replaces Whisper). URL must
  be plain `http://`, without query/fragment or embedded credentials.

### `graphite-api` (legacy 1.1.3 YAML/Python)

`graphite-api-rs` does **not** parse legacy YAML/Python configuration files;
starting it with `GRAPHITE_API_CONFIG` is an explicit startup error. Therefore
the auditor always reports the file itself as `rejected`
(`graphite-api.config-file-not-parsed`, or `graphite-api.python-config-not-parsed`
for `.py`), then classifies every key:

- `mapped` to the environment contract: `finders` (`WhisperFinder` →
  ClickHouse `CLICKHOUSE_URL`/`CLICKHOUSE_DATABASE`/`CLICKHOUSE_TABLE`),
  built-in `functions` (`SeriesFunctions`/`PieFunctions` → fixed starter
  function set), `whisper.directories`, `max_range_seconds` →
  `MAX_RANGE_SECONDS`, `default_step_seconds` → `DEFAULT_STEP_SECONDS`,
  `profile`/`graphite_api_profile` → `GRAPHITE_API_PROFILE`,
  `http_addr`/`bind_addr`/`listen` → `HTTP_ADDR`,
  `prometheus_addr`/`metrics_addr` → `PROMETHEUS_ADDR`, and
  `clickhouse.{url,database,table,user,password}` → `CLICKHOUSE_*`.
- `rejected`: `search_index`, `time_zone` (graphite-api-rs is UTC),
  `carbon`, `sentry_dsn`, `allowed_origins`, `cache`, `statsd`,
  `render_errors`, `logging`, custom finders/functions, and unknown options.

## Named errors

Every rejected finding carries a stable `error` name and a human detail.

| Error name | Example cause |
| --- | --- |
| `relay.unsupported.feature` | `blocklist`, `aggregation`, `rewriter`, `amqp_enabled = true` |
| `relay.unsupported.route-type` | `type = "kafkaMdm"` on a route |
| `relay.unsupported.destination-option` | `destinations = ["sink:2003 foo=1"]` |
| `relay.unknown-option` / `relay.unknown-route-option` | Would be silently ignored by the relay parser |
| `relay.unsupported.init-command` | `addBlock ...` in `[init] cmds` |
| `relay.invalid-destination` / `relay.invalid-route` | Bad destination number/keyword, hashed route with matcher or <2 destinations |
| `relay.empty-instance` | Missing/empty `instance` |
| `go-carbon.unknown-section` / `go-carbon.unknown-key` | `deny_unknown_fields` failure |
| `go-carbon.rejected.<section>` | Named rejected section (`persister`, `rewriter`, `rewriters`) |
| `go-carbon.rejected.<section>.<key>` | Named `go-carbon-rs` validation error (e.g. `go-carbon.rejected.cache.write-strategy`) |
| `go-carbon.invalid-type` | Wrong TOML value type for a typed field |
| `graphite-api.config-file-not-parsed` | Any legacy YAML file |
| `graphite-api.unsupported.<section>` | `cache`, `statsd`, `time_zone`, `carbon`, … |
| `<kind>.parse-error` | Unsupported/malformed syntax; never silently skipped |

## Fixtures and tests

| Fixture | Purpose |
| --- | --- |
| `deploy/carbon-relay/relay.ini` | Starter relay config: accepted plus inert `log_level` |
| `deploy/go-carbon/go-carbon.conf` | Starter stack ingest config: accepted, mapped `carbonserver`/metrics, inert Whisper fields |
| `signals/config-valid/go-carbon.conf` | Golden-signal valid config: passes |
| `signals/config-invalid/go-carbon.conf` | Golden-signal invalid config: rejected on `cache.write-strategy` and `whisper.enabled` |
| `cutover/fixtures/relay-mixed.conf` | All four categories: inert upstream options, spoolsleep, blocklist, kafkaMdm route, AMQP |
| `cutover/fixtures/go-carbon-mixed.toml` | Compression/bloom/strategy rejections, mapped `[carbonserver]`, unknown section |
| `cutover/fixtures/graphite-api.yaml` | Legacy YAML mapped to environment variables and rejected unsupported options |

Unit tests live in `tests/test_cutover_audit.py` and run in CI with the stack
unit-test matrix (Python 3.9 and 3.13):
`python3 -m unittest discover -s tests -v`.

The auditor is a static model. It does not replace
`go-carbon-rs -config ... -check-config`, does not open schema files, and does
not compile regexes; run both before cutover.
