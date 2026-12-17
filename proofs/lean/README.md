# Lean 4 contract proofs

This directory contains the Lean 4 proof targets for the approved v0.1.0 drop-in contract in [`docs/contract/drop-in.md`](../../docs/contract/drop-in.md) and the starter function contract in [`docs/contract/functions.md`](../../docs/contract/functions.md).

The toolchain is pinned by `lean-toolchain` (`leanprover/lean4:v4.37.1`). There are no external Lean dependencies. Build with:

```bash
cd proofs/lean
lake build
```

The build exits `0` with `ContractProofs.Model` and `ContractProofs.Functions` checked by Lean. The executable golden-signal suite remains the oracle cross-check for these models.

## What is proved

`ContractProofs/Model.lean` models the normative ingest, tag, time, and grid semantics. `ContractProofs/Functions.lean` models the starter Graphite functions, canonical target names, tag selection, configuration decisions, and effective ClickHouse storage semantics.

| Contract clause | Lean targets |
| --- | --- |
| `DROP-ING-01` | `parse_finite_some`, `applyRecord_valid_updates`, `insert_last_write_wins` |
| `DROP-ING-02` | `nonfinite_value_rejected`, `nonnumeric_value_rejected`, `noninteger_timestamp_rejected`, `malformed_record_isolated`, `applyRecord_preserves_other_metric` |
| `DROP-TIME-01` | `insert_last_write_wins`, `insert_twice_last_wins`, `insert_dedupes_timestamp`, `insert_preserves_other_timestamp`, `effectiveSamples_sorted` |
| `DROP-TIME-02` | `old_sample_not_visible`, `old_ingest_preserves_recent_value`, `storage_old_point_not_rendered` |
| `DROP-TIME-03` | `future_sample_not_visible` |
| `DROP-TAG-01` | `canonical_last_duplicate_wins`, `canonical_sorted`, `lookupTag_sortByKey`, `canonical_web1_last_duplicate_wins`, `canonical_web1_sorted` |
| `DROP-TAG-02` | `invalid_segment_rejected`, `invalid_segment_rejects_record`, `selectByTags_mem_iff`, `invalid_tagged_name_rejected`, `seriesByTag_host_web1`, `seriesByTag_name_selects_all_matching`, `seriesByTag_invalid_name_empty` |
| `DROP-API-02` | `lo_boundary_excluded`, `hi_boundary_included`, `above_hi_excluded`, `empty_window_renders_empty`, `grid_offsets_example`, `render_grid_null_padding_example` |
| `DROP-API-03` / `DROP-FN-07` | `canonical_combine_names`, `canonical_transform_names`, `canonical_gap_names`, `canonical_counter_name`, `canonical_summarize_name`, `canonical_moving_average_name`, `canonical_tagged_names`, `alias_node_zero`, `alias_node_one`, `raw_name_unchanged` |
| `DROP-VAL-01` / `DROP-FN-04` | `derivative_increase`, `derivative_reset`, `fixture_nonNegativeDerivative` |
| `DROP-FN-01` | `sumOpt_left_missing`, `sumOpt_right_missing`, `averageOpt_left_missing`, `maxOpt_left_missing`, `diffOpt_left_missing`, `diffOpt_both`, `fixture_sumSeries`, `fixture_averageSeries`, `fixture_maxSeries`, `fixture_diffSeries` |
| `DROP-FN-02` | `mapPresent_preserves_timestamps`, `fixture_scale`, `fixture_offset`, `scale_preserves_gaps`, `alias_node_zero`, `alias_node_one`, `raw_name_unchanged` |
| `DROP-FN-03` | `fixture_keepLastValue`, `fixture_transformNull` |
| `DROP-FN-05` | `summarize_epoch_alignment`, `summarize_ignores_empty_steps`, `fixture_summarize` |
| `DROP-FN-06` | `fixture_movingAverage_graphiteWeb`, `fixture_movingAverage_graphiteApi`, `movingAverage_profile_divergence` |
| `DROP-STO-01` | `storage_duplicate_last_write_wins`, `storage_duplicate_effective_row_count` |
| `DROP-STO-02` | `storage_old_point_not_rendered` |
| `DROP-CFG-01` | `reference_config_shape`, `reference_config_accepted` |
| `DROP-CFG-02` | `invalid_write_strategy_rejected` |

## Modeling choices

- **Exact fixture arithmetic.** Every starter value is an integer or half-integer, so function fixtures encode a contract number `x` as the exact integer `2*x` (`FixtureValue`). This keeps the proofs kernel-checked without floating-point or opaque rational arithmetic. The expected fixture theorems match the values in `signals/*/expected.json` after dividing by two.
- **Starter boundary.** `diffSeries` models the two combinations pinned by the contract (`some a, some b` and `none, some b`). Its absent-second-operand case is outside the starter signal and is not claimed. `movingAverage` models the all-present fixture; gap behavior for other moving-average inputs is outside the starter contract.
- **Configuration model.** `checkConfig` abstracts the decision required by the suite: the reference sample with `write-strategy = "max"` and ports 2003/2004 is accepted, and `write-strategy = "bogus"` is rejected with the required `write-strategy` and `support only` diagnostics.
- **Storage model.** `insertSample` represents arrival-ordered `ReplacingMergeTree(received_at)` rows observed with `FINAL`: the latest write for a `(metric, timestamp)` pair is the effective row and earlier duplicates are not observable.

## Not proved here

These proofs establish consistency of the contract model and the starter fixture expectations. They do **not** prove that the pinned go-carbon/Graphite-web oracle, the Rust ports, or the Compose stack refine the model. Implementation refinement proofs, pickle decoding semantics beyond the suite's protocol-2 fixture, and any clause listed as excluded in the parent contract remain future work.
