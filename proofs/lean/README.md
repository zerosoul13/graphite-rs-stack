# Lean 4 contract proofs

This directory contains the Lean 4 proof targets for the drop-in contract (v0.4.0, semantic revision of v0.3.0 / approved v0.1.0) in [`docs/contract/drop-in.md`](../../docs/contract/drop-in.md) and the starter function contract in [`docs/contract/functions.md`](../../docs/contract/functions.md).

The toolchain is pinned by `lean-toolchain` (`leanprover/lean4:v4.37.1`) and
`refinement-toolchain.json`. The Pure Rust contract models have no external
dependencies; the implementation-refinement modules import the pinned Aeneas
Lean backend (`../aeneas-lean`, built from the Aeneas release in
`refinement-toolchain.json` against mathlib `v4.37.1`).

Pinned translation/refinement toolchain:

| Component | Pin |
| --- | --- |
| Lean | `leanprover/lean4:v4.37.1` |
| Aeneas | `nightly-2026.12.18-ab0f217` (commit `ab0f2177190919e93e9ad19ede397c239ab229eb`) |
| Charon | `0.1.343` (commit `bea3fcc27f625ee05ffe2a1acd1d761e8d2f32b9`, bundled with the Aeneas release) |
| Rust nightly for Charon | `nightly-2026-11-25` (`rustc-dev`, `llvm-tools`, `rust-src`) |
| Aeneas Lean backend | mathlib `v4.37.1` + `aeneas-lean-4.37.1.patch` (two Lean 4.37 API updates, no semantics change) |

Materialize the pinned backend and frozen Lake dependencies (network needed on
the first run; CI caches `~/.cache/graphite-rs-stack/refinement`,
`~/.cache/mathlib`, and the built Aeneas package):

```bash
python3 scripts/setup_refinement_toolchain.py
cd proofs/lean
lake build
```

The build exits `0` with `ContractProofs.*`, the generated `RustImpl.*`
translation, and the `Refinement.*` proofs checked by Lean. The executable
golden-signal suite remains the oracle cross-check for these models.

## Implementation-refinement translation

`scripts/translate_refinement.py` re-runs the pinned Charon/Aeneas toolchain on
the selected pure Rust cores (entries in `refinement-toolchain.json`), checks
the generated Lean into `RustImpl/<Component>/<Module>/` (`Types.lean`,
`Funs.lean`), and fails on drift. Hand-written external-function models live in
`FunsExternal.lean`; the Aeneas template is only used to verify every external
declaration is modeled. Run it against a component checkout:

```bash
python3 scripts/translate_refinement.py --component-dir ../go-carbon-rs
# regenerate checked-in translation files after an intentional pure-core change:
python3 scripts/translate_refinement.py --component-dir ../go-carbon-rs --write
```

CI runs this translation-sync check in `.github/workflows/proof-freshness.yml`
(and in the affected component workflow) and runs
`python3 scripts/proof_freshness.py --lean-only --require-lean-build` for the
proof project. The refinement manifest
(`proofs/lean/refinement-manifest.json`) records each clause's refinement
theorem, model theorems, Rust source paths and SHA-256s, translated Lean files,
and TCB assumptions; `scripts/proof_freshness.py` fails on hash drift, missing
theorems, or missing TCB assumptions.

## Translation coverage limits (observed on Aeneas `nightly-2026.12.18-ab0f217`)

- `f64` binary operations (`+`, `-`, `/`) fail in Aeneas (`Invalid inputs for binop`)
  and emit `sorry`; `DROP-FN-01` combine arithmetic is therefore not translatable
  as written.
- `str::find`/`contains` pattern internals are unimplemented and abort
  translation; `alloc::string::String` is an opaque Aeneas type, so
  `DROP-TAG-01`'s allocation-heavy `normalize` does not translate without a
  large custom standard-library model and a buffer-based pure-core rewrite.
- `BTreeMap` has no direct Aeneas model; `DROP-API-02`'s `grid_from_points`
  also mixes `f64` aggregation, so only integer geometry sub-pieces translate
  (which would narrow the clause).
- `DROP-CFG-02` translates after factoring a dependency-free pure crate
  (`crates/config-policy`). Its only external declaration is
  `core::str PartialEq<str> for str`, modeled as structural `Str = Slice U8`
  equality in `FunsExternal.lean`; TOML parsing and diagnostic formatting stay
  in the explicit TCB.

## Proof scope and what is proved

The stack Lean project has 130 theorems/lemmas with 0 `sorry` and 0
`native_decide`. Of these, 124 in `ContractProofs/Model.lean`,
`ContractProofs/Functions.lean`, and `ContractProofs/Aggregation.lean` are
model-level **specification checks**: they establish properties of the Lean
contract model and fixtures, not that any Rust code refines the model. The
remaining 6 are in `Refinement/ConfigPolicy.lean`: `refines_DROP_CFG_02` is the
only implementation-refinement proof in this repository; `model_accepted_iff`
and `model_rejected_iff` are its model theorems, and `str_val_*_iff` are helper
lemmas. Every row in the table below other than `DROP-CFG-02` is a model-level
specification check only.

`ContractProofs/Model.lean` models the normative ingest, tag, time, and aligned-grid semantics (including leading nulls and empty-data-window null grids). `ContractProofs/Functions.lean` models the starter Graphite functions, canonical target names, tag selection, configuration decisions, and effective ClickHouse storage semantics. `ContractProofs/Aggregation.lean` models the `DROP-STO-03` storage-aggregation methods, `xFilesFactor` threshold, and multi-archive cascade.

| Contract clause | Lean targets |
| --- | --- |
| `DROP-ING-01` | `parse_finite_some`, `applyRecord_valid_updates`, `insert_last_write_wins` |
| `DROP-ING-02` | `nan_value_rejected`, `nonnumeric_value_rejected`, `nan_timestamp_rejected`, `nonnumeric_timestamp_rejected`, `fractional_timestamp_truncated`, `malformed_record_isolated`, `applyRecord_preserves_other_metric` |
| `DROP-TIME-01` | `insert_last_write_wins`, `insert_twice_last_wins`, `insert_dedupes_timestamp`, `insert_preserves_other_timestamp`, `effectiveSamples_sorted` |
| `DROP-TIME-02` | `old_sample_not_visible`, `old_ingest_preserves_recent_value`, `storage_old_point_not_rendered` |
| `DROP-TIME-03` | `future_sample_not_visible` |
| `DROP-TAG-01` | `canonical_last_duplicate_wins`, `canonical_sorted`, `lookupTag_sortByKey`, `canonical_web1_last_duplicate_wins`, `canonical_web1_sorted` |
| `DROP-TAG-02` | `invalid_segment_rejected`, `invalid_segment_rejects_record`, `selectByTags_mem_iff`, `invalid_tagged_name_rejected`, `seriesByTag_host_web1`, `seriesByTag_name_selects_all_matching`, `seriesByTag_invalid_name_empty` |
| `DROP-API-02` | `lo_boundary_excluded`, `hi_boundary_included`, `above_hi_excluded`, `grid_offsets_example`, `window_grid_offsets_example`, `empty_data_window_renders_aligned_null_grid`, `leading_null_grid_example`, `existing_series_single_null_window_example`, `retention_outside_window_renders_empty_example`, `render_grid_null_padding_example` |
| `DROP-API-03` / `DROP-FN-07` | `canonical_combine_names`, `canonical_transform_names`, `canonical_gap_names`, `canonical_counter_name`, `canonical_summarize_name`, `canonical_moving_average_name`, `canonical_tagged_names`, `alias_node_zero`, `alias_node_one`, `raw_name_unchanged` |
| `DROP-VAL-01` / `DROP-FN-04` | `derivative_increase`, `derivative_reset`, `fixture_nonNegativeDerivative` |
| `DROP-FN-01` | `sumOpt_left_missing`, `sumOpt_right_missing`, `averageOpt_left_missing`, `maxOpt_left_missing`, `diffOpt_left_missing`, `diffOpt_both`, `fixture_sumSeries`, `fixture_averageSeries`, `fixture_maxSeries`, `fixture_diffSeries` |
| `DROP-FN-02` | `mapPresent_preserves_timestamps`, `fixture_scale`, `fixture_offset`, `scale_preserves_gaps`, `alias_node_zero`, `alias_node_one`, `raw_name_unchanged` |
| `DROP-FN-03` | `fixture_keepLastValue`, `fixture_transformNull` |
| `DROP-FN-05` | `summarize_epoch_alignment`, `summarize_emits_empty_bucket`, `summarize_trailing_null_buckets`, `fixture_summarize` |
| `DROP-FN-06` | `fixture_movingAverage_graphiteWeb`, `fixture_movingAverage_graphiteApi`, `movingAverage_profile_divergence` |
| `DROP-STO-01` | `storage_duplicate_last_write_wins`, `storage_duplicate_effective_row_count` |
| `DROP-STO-02` | `storage_old_point_not_rendered` |
| `DROP-STO-03` | `aggregationMethod_average_fixture`, `aggregationMethod_sum_fixture`, `aggregationMethod_last_fixture`, `aggregationMethod_max_fixture`, `aggregationMethod_min_fixture`, `xff_three_of_five_at_half_propagates`, `xff_three_of_five_at_six_tenths_propagates`, `xff_three_of_five_below_eight_tenths`, `xff_two_of_five_below_half`, `fixture_average_rollup`, `fixture_sum_rollup`, `fixture_last_rollup`, `fixture_max_rollup`, `fixture_min_rollup`, `fixture_boundary_rollup`, `fixture_strict_no_rollup`, `fixture_half_no_rollup`, `cascade_stops_when_lower_fails`, `cascade_continues_when_lower_propagates` |
| `DROP-CFG-01` | `reference_config_shape`, `reference_config_accepted` |
| `DROP-CFG-02` | model: `invalid_write_strategy_rejected`, `model_accepted_iff`, `model_rejected_iff`; implementation refinement: `refines_DROP_CFG_02` (`Refinement/ConfigPolicy.lean`, generated `RustImpl/GoCarbonRs/ConfigPolicy`) |

## Modeling choices

- **Exact fixture arithmetic.** Every starter value is an integer or half-integer, so function fixtures encode a contract number `x` as the exact integer `2*x` (`FixtureValue`). This keeps the proofs kernel-checked without floating-point or opaque rational arithmetic. The expected fixture theorems match the values in `signals/*/expected.json` after dividing by two.
- **Starter boundary.** `diffSeries` models the two combinations pinned by the contract (`some a, some b` and `none, some b`). Its absent-second-operand case is outside the starter signal and is not claimed. `movingAverage` models the all-present fixture; gap behavior for other moving-average inputs is outside the starter contract.
- **Configuration model.** `checkConfig` abstracts the decision required by the suite: the reference sample with `write-strategy = "max"` and ports 2003/2004 is accepted, and `write-strategy = "bogus"` is rejected with the required `write-strategy` and `support only` diagnostics.
- **Storage model.** `insertSample` represents arrival-ordered `ReplacingMergeTree(received_at)` rows observed with `FINAL`: the latest write for a `(metric, timestamp)` pair is the effective row and earlier duplicates are not observable.
- **Storage aggregation model.** `Aggregation.lean` represents the fixture values as exact integers and `xFilesFactor` in hundredths, so the threshold `known / total >= xff` is checked with integer cross-multiplication. The real port compares `float32` ratios; the model captures the decision boundary and exact fixture aggregates rather than floating-point rounding.

## Not proved here

These proofs establish consistency of the contract model and the starter fixture expectations (model-level specification checks), plus the single listed implementation-refinement theorem. They do **not** prove that the pinned go-carbon/Graphite-web oracle, the other Rust ports, or the Compose stack refine the model. Only `DROP-CFG-02` has a machine-checked implementation-refinement theorem tied to Rust source hashes; all other clauses remain model-level specification checks with no implementation refinement. Pickle decoding semantics beyond the suite's protocol-2 fixture, and any clause listed as excluded in the parent contract, remain future work.
