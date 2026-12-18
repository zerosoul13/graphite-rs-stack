# Starter Graphite Function Contract

| Field | Value |
| --- | --- |
| Contract version | `0.3.0` (revision of approved `0.1.0`; aligned-grid revision under BRO-49, 2026-12-18) |
| Parent contract | `docs/contract/drop-in.md` |
| Scope | Starter query functions covered end to end by the golden-signal suite |

## 1. Conventions

Every function below is queried through the Graphite render API with repeated `target` parameters and absolute Unix `from`/`until` bounds. Fixture offsets are relative to the run timebase. On the reference 60-second schema, returned series use the aligned grid described in `DROP-API-02`: the series starts at the first step-aligned slot strictly after `from` (leading steps before the first stored sample become `null`), missing steps become `null`, and the grid continues through `until`. An existing series over a window with no stored samples returns the aligned grid of `null` datapoints rather than no series.

Output series names are part of the contract. The runner compares them exactly, including Graphite's canonical spacing, quoting, and argument text. `aliasByNode` is the one starter function that deliberately replaces the name.

For a full drop-in claim, all functions in this document MUST behave as specified for the applicable profile. Profile differences for `movingAverage` and tag selection are explicit.

## 2. Function Summary

| Expression | Output series name | Signal |
| --- | --- | --- |
| `sumSeries(a,b)` | `sumSeries(a,b)` | `function-combine` |
| `averageSeries(a,b)` | `averageSeries(a,b)` | `function-combine` |
| `maxSeries(a,b)` | `maxSeries(a,b)` | `function-combine` |
| `diffSeries(a,b)` | `diffSeries(a,b)` | `function-combine` |
| `scale(metric,factor)` | `scale(metric,factor)` | `function-transforms` |
| `offset(metric,delta)` | `offset(metric,delta)` | `function-transforms` |
| `aliasByNode(metric,node)` | selected metric node text | `function-transforms` |
| `keepLastValue(metric)` | `keepLastValue(metric)` | `function-gaps` |
| `transformNull(metric,default)` | `transformNull(metric,default)` | `function-gaps` |
| `nonNegativeDerivative(metric)` | `nonNegativeDerivative(metric)` | `function-counter` |
| `summarize(metric,"2min","sum")` | `summarize(metric, "2min", "sum")` | `function-summarize` |
| `movingAverage(metric,2)` | `movingAverage(metric,2)` | `function-moving-average` |
| `seriesByTag('name=...', ...)` | canonical tagged series name | `tags-normalization` |

## 3. Combine Functions

### 3.1 Fixture and query

`signals/function-combine` writes:

| Metric | Offset | Value |
| --- | ---: | ---: |
| `gold.function.a` | `-240` | `11` |
| `gold.function.a` | `-180` | `12` |
| `gold.function.a` | `-120` | `13` |
| `gold.function.a` | `-60` | `14` |
| `gold.function.b` | `-180` | `21` |
| `gold.function.b` | `-120` | `22` |
| `gold.function.b` | `-60` | `23` |
| `gold.function.b` | `0` | `24` |

The render query is `from = -240`, `until = 0`. The response grid is `-180`, `-120`, `-60`, `0` (the point exactly at `from = -240` is excluded).

### 3.2 Normative results

| Target | `-180` | `-120` | `-60` | `0` |
| --- | ---: | ---: | ---: | ---: |
| `sumSeries(gold.function.a,gold.function.b)` | `33` | `35` | `37` | `24` |
| `averageSeries(gold.function.a,gold.function.b)` | `16.5` | `17.5` | `18.5` | `24` |
| `maxSeries(gold.function.a,gold.function.b)` | `21` | `22` | `23` | `24` |
| `diffSeries(gold.function.a,gold.function.b)` | `-9` | `-9` | `-9` | `24` |

Rules:

- Operands are aligned by timestamp on the query grid.
- `sumSeries`, `averageSeries`, and `maxSeries` ignore an absent operand. At offset `0`, only `gold.function.b = 24` exists, so all three return `24` rather than `null`.
- When both operands exist, `diffSeries(a,b)` returns `a - b`.
- When the first operand is absent and the second is present, the pinned Graphite oracle returns the present second operand unchanged (`24` at offset `0`). Implementations MUST reproduce this observed edge behavior; it is not a normal signed subtraction with an implicit zero.
- The signal requires exact series order: `sumSeries`, `averageSeries`, `maxSeries`, `diffSeries`.

## 4. Value and Alias Transforms

### 4.1 Fixture and query

`signals/function-transforms` writes `gold.function.gauge` at offsets `-180`, `-120`, `-60`, and `0` with values `10`, `20`, `30`, and `40`. The query is `from = -240`, `until = 0`.

### 4.2 Normative results

| Target | Output series name | `-180` | `-120` | `-60` | `0` |
| --- | --- | ---: | ---: | ---: | ---: |
| `scale(gold.function.gauge,2)` | `scale(gold.function.gauge,2)` | `20` | `40` | `60` | `80` |
| `offset(gold.function.gauge,5)` | `offset(gold.function.gauge,5)` | `15` | `25` | `35` | `45` |
| `aliasByNode(gold.function.gauge,0)` | `gold` | `10` | `20` | `30` | `40` |
| `aliasByNode(gold.function.gauge,1)` | `function` | `10` | `20` | `30` | `40` |

Rules:

- `scale` multiplies every present value by the factor and preserves `null` steps and timestamps.
- `offset` adds the delta to every present value and preserves `null` steps and timestamps.
- `aliasByNode` leaves values and timestamps unchanged and replaces the output series name with the zero-based dot-separated component at `node`.
- The signal requires exact series order as listed above.

## 5. Gap Functions

### 5.1 Fixture and query

`signals/function-gaps` writes `gold.function.gaps` at `-240 = 10`, `-120 = 20`, and `0 = 30`. The query is `from = -300`, `until = 0`, producing the grid `-240`, `-180`, `-120`, `-60`, `0`.

### 5.2 Normative results

| Target | `-240` | `-180` | `-120` | `-60` | `0` |
| --- | ---: | ---: | ---: | ---: | ---: |
| `keepLastValue(gold.function.gaps)` | `10` | `10` | `20` | `20` | `30` |
| `transformNull(gold.function.gaps,-1)` | `10` | `-1` | `20` | `-1` | `30` |

Rules:

- `keepLastValue` carries the most recent non-null value across missing steps; leading grid `null` slots before any stored value remain `null`. Only the default behavior without a max-gap argument is in scope.
- `transformNull` replaces each missing step, including leading grid `null` slots, with the supplied numeric replacement; present values are unchanged.
- The signal requires exact series order: `keepLastValue`, then `transformNull`.

## 6. Counter Derivative

### 6.1 Fixture and query

`signals/function-counter` writes `gold.function.counter` at `-240 = 100`, `-180 = 110`, `-120 = 105`, `-60 = 120`, and `0 = 130`. The query is `from = -300`, `until = 0`, producing the grid `-240` through `0`.

### 6.2 Normative results

| Target | `-240` | `-180` | `-120` | `-60` | `0` |
| --- | ---: | ---: | ---: | ---: | ---: |
| `nonNegativeDerivative(gold.function.counter)` | `null` | `10` | `null` | `15` | `10` |

Rules:

- The first output step is `null` because there is no preceding sample.
- An increase produces `current - previous` (`110 - 100 = 10`, then after the reset `120 - 105 = 15`, `130 - 120 = 10`).
- A decrease is treated as a counter reset and produces `null` (`105 < 110` at offset `-120`).

## 7. Summarize

### 7.1 Fixture and query

`signals/function-summarize` writes `gold.summarize.counter` at `-240 = 100`, `-180 = 110`, `-120 = 105`, `-60 = 120`, and `0 = 130`. The query is `from = -300`, `until = 0` with target `summarize(gold.summarize.counter,"2min","sum")`.

### 7.2 Normative result

Output name: `summarize(gold.summarize.counter, "2min", "sum")` (note Graphite adds a space after each comma and preserves quotes).

| Bucket start | Sum |
| --- | ---: |
| `-240` | `210` (`100 + 110`) |
| `-120` | `225` (`105 + 120`) |
| `0` | `130` |

Rules:

- Buckets are aligned to the epoch grid at the configured 120-second interval; the run timebase alignment guarantees deterministic boundaries.
- Buckets span the aligned grid: the first bucket starts at the interval-aligned bucket containing the first grid slot, and the last bucket is the interval-aligned bucket covering the grid's exclusive end. Every bucket in that span is emitted at its bucket start timestamp, including empty and trailing buckets with a `null` value.
- Aggregation is `sum`; other summarize functions and intervals are outside this starter contract.
- The starter fixture's grid ends at bucket start `0` (its last stored step), so its three buckets are all populated; the empty-bucket and trailing-null-bucket rules are exercised by the BRO-49 adversarial corpus and regression tests.

## 8. Moving Average

### 8.1 Fixture and query

`signals/function-moving-average` writes `gold.moving.counter` at `-240 = 100`, `-180 = 110`, `-120 = 105`, `-60 = 120`, and `0 = 130`. The query is `movingAverage(gold.moving.counter,2)` with `from = -300`, `until = 0`.

### 8.2 Normative results by profile

| Profile | `-240` | `-180` | `-120` | `-60` | `0` |
| --- | ---: | ---: | ---: | ---: | ---: |
| `graphite-web` (primary) | `100` | `105` | `107.5` | `112.5` | `125` |
| `graphite-api` (legacy override) | `null` | `100` | `105` | `107.5` | `112.5` |

Rules:

- On `graphite-web`, the two-point average is trailing and includes the current step. The first step averages only the available sample, so it is `100`.
- On `graphite-api`, the first output step is `null` and each later value lags by one step. This is a pinned oracle divergence, not a target-selectable mode. Targets select it only through their profile.
- The override lives under `profile_overrides.graphite-api` in `signals/function-moving-average/expected.json`.

## 9. Tag Selection: `seriesByTag`

### 9.1 Fixture and query

`signals/tags-normalization` writes the following raw plaintext names:

| Raw input | Canonical series | Values at `-120`, `-60` |
| --- | --- | --- |
| `gold.tagged.cpu;region=us;host=web2;host=web1` | `gold.tagged.cpu;host=web1;region=us` | `10`, `12` |
| `gold.tagged.cpu;region=us;host=web2` | `gold.tagged.cpu;host=web2;region=us` | `20`, `22` |
| `gold.tagged.invalid;host=web1;broken` | rejected | none |

The queries use `from = -180`, `until = -60`, producing the two-point grid `-120`, `-60`.

### 9.2 Normative results

- `seriesByTag('name=gold.tagged.cpu','host=web1')` returns one series named `gold.tagged.cpu;host=web1;region=us` with tags `{"name": "gold.tagged.cpu", "host": "web1", "region": "us"}` and points `-120 = 10`, `-60 = 12`.
- `seriesByTag('name=gold.tagged.cpu')` returns both `host=web1` and `host=web2` canonical series with their corresponding values and tag maps. Order is not constrained by this signal.
- Querying `gold.tagged.cpu;host=web1;region=us` directly returns the same single series and points.
- `seriesByTag('name=gold.tagged.invalid')` returns no series; the input with the bare `broken` segment is rejected.

`seriesByTag` is in scope for the `graphite-web` profile and targets claiming the `tags` capability. It is excluded from the legacy `graphite-api` profile, which skips `tags-normalization`.

## 10. Coverage and Change Control

This starter set intentionally covers 13 function/tag expressions across six signals. Functions such as `sumSeries` with wildcards, nested functions other than the listed combinations, `group`, `averageSeries` with multiple lists, `movingMedian`, `movingSum`, `weightedAverage`, `transform`, graphical functions, and non-JSON render formats are excluded until added by a contract revision.

Any addition or semantic change follows `docs/contract/drop-in.md` Section 9. Adding a new function normally requires a new fixture and expected file, a row in the function summary, and traceability to a clause in the parent contract.

