import ContractProofs.Model

/-!
# Formal model of the starter Graphite function contract (v0.3.0)

This module models the observable decisions in `docs/contract/functions.md`
and the parent contract clauses `DROP-FN-01` through `DROP-FN-07`, plus the
configuration and storage decisions used by the starter suite.

Numeric fixture values are integers or half-integers. To keep proofs purely
kernel-checked, every contract number `x` is represented exactly by `2*x` in
`FixtureValue`. Thus `scale(...,2)` multiplies a fixture value by `2`,
`offset(...,5)` adds `10`, `transformNull(...,-1)` fills `-2`, and averaging
divides an even sum by `2`.

The executable suite remains the oracle cross-check. These proofs establish
the contract's own consistency and provide proof targets for the Rust ports;
they do not prove that an implementation refines the model.
-/

namespace Contract

/-! ## Values and series used by the starter fixtures -/

abbrev FixtureValue := Int
abbrev FixtureSeries := List (Timestamp × Option FixtureValue)

/-! ## `DROP-FN-01`: combine functions -/

def sumOpt : Option FixtureValue → Option FixtureValue → Option FixtureValue
  | none, none => none
  | some a, none => some a
  | none, some b => some b
  | some a, some b => some (a + b)

def averageOpt : Option FixtureValue → Option FixtureValue → Option FixtureValue
  | none, none => none
  | some a, none => some a
  | none, some b => some b
  | some a, some b => some ((a + b) / 2)

def maxOpt : Option FixtureValue → Option FixtureValue → Option FixtureValue
  | none, none => none
  | some a, none => some a
  | none, some b => some b
  | some a, some b => some (max a b)

/-- `diffOpt` models the two observed starter combinations. The contract only
claims the both-present and missing-first/present-second cases for `diffSeries`;
the remaining absent cases are intentionally unclaimed and return `none`. -/
def diffOpt : Option FixtureValue → Option FixtureValue → Option FixtureValue
  | some a, some b => some (a - b)
  | none, some b => some b
  | _, _ => none

def combineSeries (op : Option FixtureValue → Option FixtureValue → Option FixtureValue) :
    FixtureSeries → FixtureSeries → FixtureSeries
  | [], _ => []
  | _, [] => []
  | (ts, a) :: as, (_, b) :: bs => (ts, op a b) :: combineSeries op as bs

theorem sumOpt_left_missing (b : Option FixtureValue) : sumOpt none b = b := by
  cases b <;> rfl

theorem sumOpt_right_missing (a : Option FixtureValue) : sumOpt a none = a := by
  cases a <;> rfl

theorem averageOpt_left_missing (b : Option FixtureValue) : averageOpt none b = b := by
  cases b <;> rfl

theorem maxOpt_left_missing (b : Option FixtureValue) : maxOpt none b = b := by
  cases b <;> rfl

theorem diffOpt_left_missing (b : Option FixtureValue) : diffOpt none b = b := by
  cases b <;> rfl

theorem diffOpt_both (a b : FixtureValue) : diffOpt (some a) (some b) = some (a - b) := rfl

/-- `signals/function-combine` input on the four-point output grid, in half-units. -/
def combineFixtureA : FixtureSeries :=
  [(-180, some 24), (-120, some 26), (-60, some 28), (0, none)]

def combineFixtureB : FixtureSeries :=
  [(-180, some 42), (-120, some 44), (-60, some 46), (0, some 48)]

theorem fixture_sumSeries :
    combineSeries sumOpt combineFixtureA combineFixtureB =
      [(-180, some 66), (-120, some 70), (-60, some 74), (0, some 48)] := by
  decide

theorem fixture_averageSeries :
    combineSeries averageOpt combineFixtureA combineFixtureB =
      [(-180, some 33), (-120, some 35), (-60, some 37), (0, some 48)] := by
  decide

theorem fixture_maxSeries :
    combineSeries maxOpt combineFixtureA combineFixtureB =
      [(-180, some 42), (-120, some 44), (-60, some 46), (0, some 48)] := by
  decide

theorem fixture_diffSeries :
    combineSeries diffOpt combineFixtureA combineFixtureB =
      [(-180, some (-18)), (-120, some (-18)), (-60, some (-18)), (0, some 48)] := by
  decide

/-! ## `DROP-FN-02`: value and alias transforms -/

def mapPresent (f : FixtureValue → FixtureValue) : FixtureSeries → FixtureSeries
  | [] => []
  | (ts, some value) :: rest => (ts, some (f value)) :: mapPresent f rest
  | (ts, none) :: rest => (ts, none) :: mapPresent f rest

theorem mapPresent_preserves_timestamps (f : FixtureValue → FixtureValue)
    (series : FixtureSeries) :
    (mapPresent f series).map Prod.fst = series.map Prod.fst := by
  induction series with
  | nil => rfl
  | cons head rest ih =>
      rcases head with ⟨ts, value⟩
      cases value <;> simp [mapPresent, ih]

def scaleSeries (series : FixtureSeries) (factor : FixtureValue) : FixtureSeries :=
  mapPresent (fun value => value * factor) series

def offsetSeries (series : FixtureSeries) (delta : FixtureValue) : FixtureSeries :=
  mapPresent (fun value => value + delta) series

def gaugeFixture : FixtureSeries :=
  [(-180, some 20), (-120, some 40), (-60, some 60), (0, some 80)]

theorem fixture_scale :
    scaleSeries gaugeFixture 2 =
      [(-180, some 40), (-120, some 80), (-60, some 120), (0, some 160)] := by
  decide

theorem fixture_offset :
    offsetSeries gaugeFixture 10 =
      [(-180, some 30), (-120, some 50), (-60, some 70), (0, some 90)] := by
  decide

theorem scale_preserves_gaps :
    scaleSeries [(-60, none), (0, some 20)] 2 = [(-60, none), (0, some 40)] := by
  decide

def splitDotAux (current : List Char) : List Char → List (List Char)
  | [] => [current.reverse]
  | '.' :: rest => current.reverse :: splitDotAux [] rest
  | char :: rest => splitDotAux (char :: current) rest

def splitDot (name : String) : List String :=
  (splitDotAux [] name.toList).map String.ofList

def aliasByNode (name : String) (node : Nat) : String :=
  (splitDot name).getD node name

def rawSeriesName (name : String) : String := name

theorem alias_node_zero :
    aliasByNode "gold.function.gauge" 0 = "gold" := by decide

theorem alias_node_one :
    aliasByNode "gold.function.gauge" 1 = "function" := by decide

theorem raw_name_unchanged :
    rawSeriesName "gold.function.gauge" = "gold.function.gauge" := rfl

/-! ## `DROP-FN-03`: gap functions -/

def keepLastValueAux : Option FixtureValue → FixtureSeries → FixtureSeries
  | _, [] => []
  | _, (ts, some value) :: rest =>
      (ts, some value) :: keepLastValueAux (some value) rest
  | last, (ts, none) :: rest =>
      (ts, last) :: keepLastValueAux last rest

def keepLastValue (series : FixtureSeries) : FixtureSeries :=
  keepLastValueAux none series

def transformNullSeries (fill : FixtureValue) : FixtureSeries → FixtureSeries
  | [] => []
  | (ts, some value) :: rest => (ts, some value) :: transformNullSeries fill rest
  | (ts, none) :: rest => (ts, some fill) :: transformNullSeries fill rest

def gapsFixture : FixtureSeries :=
  [(-240, some 20), (-180, none), (-120, some 40), (-60, none), (0, some 60)]

theorem fixture_keepLastValue :
    keepLastValue gapsFixture =
      [(-240, some 20), (-180, some 20), (-120, some 40), (-60, some 40), (0, some 60)] := by
  decide

theorem fixture_transformNull :
    transformNullSeries (-2) gapsFixture =
      [(-240, some 20), (-180, some (-2)), (-120, some 40), (-60, some (-2)), (0, some 60)] := by
  decide

/-! ## `DROP-VAL-01` and `DROP-FN-04`: counter derivative -/

def nonNegativeDerivativeAux : Option FixtureValue → FixtureSeries → FixtureSeries
  | _, [] => []
  | previous, (ts, some current) :: rest =>
      let output :=
        match previous with
        | none => none
        | some prior => if prior ≤ current then some (current - prior) else none
      (ts, output) :: nonNegativeDerivativeAux (some current) rest
  | previous, (ts, none) :: rest =>
      (ts, none) :: nonNegativeDerivativeAux previous rest

def nonNegativeDerivative (series : FixtureSeries) : FixtureSeries :=
  nonNegativeDerivativeAux none series

theorem derivative_increase (prior current ts : Int) (rest : FixtureSeries)
    (h : prior ≤ current) :
    nonNegativeDerivativeAux (some prior) ((ts, some current) :: rest) =
      (ts, some (current - prior)) :: nonNegativeDerivativeAux (some current) rest := by
  simp [nonNegativeDerivativeAux, h]

theorem derivative_reset (prior current ts : Int) (rest : FixtureSeries)
    (h : current < prior) :
    nonNegativeDerivativeAux (some prior) ((ts, some current) :: rest) =
      (ts, none) :: nonNegativeDerivativeAux (some current) rest := by
  have hnot : ¬ prior ≤ current := Int.not_le.mpr h
  simp [nonNegativeDerivativeAux, hnot]

def counterFixture : FixtureSeries :=
  [(-240, some 200), (-180, some 220), (-120, some 210), (-60, some 240), (0, some 260)]

theorem fixture_nonNegativeDerivative :
    nonNegativeDerivative counterFixture =
      [(-240, none), (-180, some 20), (-120, none), (-60, some 30), (0, some 20)] := by
  decide

/-! ## `DROP-FN-05`: summarize -/

def bucketStart (timestamp width : Timestamp) : Timestamp :=
  Int.ediv timestamp width * width

/-- `summarize` over the aligned grid: buckets span from the bucket containing
the first grid timestamp through the bucket containing the last grid timestamp,
emitting `none` for empty buckets and trailing buckets. -/
def summarizeSpan (width : Timestamp) (series : FixtureSeries) : FixtureSeries :=
  match series with
  | [] => []
  | (firstTs, _) :: rest =>
      let lastTs := rest.foldl (fun acc entry => max acc entry.1) firstTs
      let start := bucketStart firstTs width
      let endBucket := bucketStart lastTs width
      let count :=
        if start ≤ endBucket then ((endBucket - start) / width).toNat + 1 else 0
      (List.range count).map (fun k =>
        let bucket := start + Int.ofNat k * width
        let values :=
          (series.filter (fun entry => bucketStart entry.1 width = bucket)).filterMap
            (fun entry => entry.2)
        (bucket, if values.isEmpty then none else some values.sum))

theorem summarize_epoch_alignment :
    bucketStart (-240) 120 = -240 ∧
      bucketStart (-180) 120 = -240 ∧
      bucketStart (-120) 120 = -120 ∧
      bucketStart (-60) 120 = -120 ∧
      bucketStart 0 120 = 0 := by
  decide

/-- An all-null series still emits its aligned bucket as `null` rather than
dropping the bucket. -/
theorem summarize_emits_empty_bucket :
    summarizeSpan 120 [(-60, none)] = [(-120, none)] := by decide

/-- Buckets span the aligned grid, including an empty interior bucket and a
trailing null bucket with no stored samples. -/
theorem summarize_trailing_null_buckets :
    summarizeSpan 120
      [(-240, some 420), (-180, some 450), (0, some 260), (60, none), (120, none)] =
      [(-240, some 870), (-120, none), (0, some 260), (120, none)] := by
  decide

theorem fixture_summarize :
    summarizeSpan 120 counterFixture =
      [(-240, some 420), (-120, some 450), (0, some 260)] := by
  decide

/-! ## `DROP-FN-06`: movingAverage profiles -/

inductive Profile where
  | graphiteWeb
  | graphiteApi

/-- A trailing two-point average including the current step. The starter fixture
has no gaps; non-starter gap behavior is deliberately outside this model. -/
def trailingAverage2 (previous current : Option FixtureValue) : Option FixtureValue :=
  match previous, current with
  | none, some value => some value
  | some prior, some value => some ((prior + value) / 2)
  | _, _ => none

def movingAverageWebAux : Option FixtureValue → FixtureSeries → FixtureSeries
  | _, [] => []
  | previous, (ts, current) :: rest =>
      (ts, trailingAverage2 previous current) :: movingAverageWebAux current rest

def movingAverageGraphiteWeb (series : FixtureSeries) : FixtureSeries :=
  movingAverageWebAux none series

def movingAverageLegacyAux (previousInput previousOutput : Option FixtureValue) :
    FixtureSeries → FixtureSeries
  | [] => []
  | (ts, current) :: rest =>
      (ts, previousOutput) ::
        movingAverageLegacyAux current (trailingAverage2 previousInput current) rest

def movingAverageGraphiteApi (series : FixtureSeries) : FixtureSeries :=
  movingAverageLegacyAux none none series

def movingAverage (profile : Profile) (series : FixtureSeries) : FixtureSeries :=
  match profile with
  | .graphiteWeb => movingAverageGraphiteWeb series
  | .graphiteApi => movingAverageGraphiteApi series

theorem fixture_movingAverage_graphiteWeb :
    movingAverage .graphiteWeb counterFixture =
      [(-240, some 200), (-180, some 210), (-120, some 215), (-60, some 225), (0, some 250)] := by
  decide

theorem fixture_movingAverage_graphiteApi :
    movingAverage .graphiteApi counterFixture =
      [(-240, none), (-180, some 200), (-120, some 210), (-60, some 215), (0, some 225)] := by
  decide

theorem movingAverage_profile_divergence :
    movingAverage .graphiteWeb counterFixture ≠ movingAverage .graphiteApi counterFixture := by
  decide

/-! ## `DROP-FN-07`: canonical output names -/

def canonicalBinaryName (function left right : String) : String :=
  function ++ "(" ++ left ++ "," ++ right ++ ")"

def canonicalUnaryName (function metric : String) : String :=
  function ++ "(" ++ metric ++ ")"

def canonicalScaleName (metric factor : String) : String :=
  "scale(" ++ metric ++ "," ++ factor ++ ")"

def canonicalOffsetName (metric delta : String) : String :=
  "offset(" ++ metric ++ "," ++ delta ++ ")"

def canonicalTransformNullName (metric fill : String) : String :=
  "transformNull(" ++ metric ++ "," ++ fill ++ ")"

def canonicalMovingAverageName (metric window : String) : String :=
  "movingAverage(" ++ metric ++ "," ++ window ++ ")"

def canonicalSummarizeName (metric interval aggregation : String) : String :=
  "summarize(" ++ metric ++ ", \"" ++ interval ++ "\", \"" ++ aggregation ++ "\")"

theorem canonical_combine_names :
    canonicalBinaryName "sumSeries" "gold.function.a" "gold.function.b" =
        "sumSeries(gold.function.a,gold.function.b)" ∧
      canonicalBinaryName "averageSeries" "gold.function.a" "gold.function.b" =
        "averageSeries(gold.function.a,gold.function.b)" ∧
      canonicalBinaryName "maxSeries" "gold.function.a" "gold.function.b" =
        "maxSeries(gold.function.a,gold.function.b)" ∧
      canonicalBinaryName "diffSeries" "gold.function.a" "gold.function.b" =
        "diffSeries(gold.function.a,gold.function.b)" := by
  decide

theorem canonical_transform_names :
    canonicalScaleName "gold.function.gauge" "2" = "scale(gold.function.gauge,2)" ∧
      canonicalOffsetName "gold.function.gauge" "5" = "offset(gold.function.gauge,5)" := by
  decide

theorem canonical_gap_names :
    canonicalUnaryName "keepLastValue" "gold.function.gaps" =
        "keepLastValue(gold.function.gaps)" ∧
      canonicalTransformNullName "gold.function.gaps" "-1" =
        "transformNull(gold.function.gaps,-1)" := by
  decide

theorem canonical_counter_name :
    canonicalUnaryName "nonNegativeDerivative" "gold.function.counter" =
      "nonNegativeDerivative(gold.function.counter)" := by
  decide

theorem canonical_summarize_name :
    canonicalSummarizeName "gold.summarize.counter" "2min" "sum" =
      "summarize(gold.summarize.counter, \"2min\", \"sum\")" := by
  decide

theorem canonical_moving_average_name :
    canonicalMovingAverageName "gold.moving.counter" "2" =
      "movingAverage(gold.moving.counter,2)" := by
  decide

/-! ## `DROP-TAG-01` and `DROP-TAG-02`: tagged series and `seriesByTag` -/

def tagNameKey : TagKey := 0
def tagHostKey : TagKey := 1
def tagRegionKey : TagKey := 2

def canonicalWeb1 : List Tag :=
  [(tagNameKey, "gold.tagged.cpu"), (tagHostKey, "web1"), (tagRegionKey, "us")]

def canonicalWeb2 : List Tag :=
  [(tagNameKey, "gold.tagged.cpu"), (tagHostKey, "web2"), (tagRegionKey, "us")]

def rawWeb1Tags : List Tag :=
  [(tagRegionKey, "us"), (tagHostKey, "web2"), (tagHostKey, "web1")]

theorem canonical_web1_last_duplicate_wins :
    lookupTag (canonicalizeTags ((tagNameKey, "gold.tagged.cpu") :: rawWeb1Tags)) tagHostKey =
      some "web1" := by
  exact canonical_last_duplicate_wins ((tagNameKey, "gold.tagged.cpu") :: rawWeb1Tags)
    tagHostKey "web1"

theorem canonical_web1_sorted :
    isSortedByKey (canonicalizeTags ((tagNameKey, "gold.tagged.cpu") :: rawWeb1Tags)) = true :=
  canonical_sorted _

def invalidTaggedSegments : List RawTagSegment :=
  [.pair tagNameKey "gold.tagged.invalid", .pair tagHostKey "web1", .invalid]

theorem invalid_tagged_name_rejected :
    parseTags invalidTaggedSegments = none := by
  decide

def taggedSeries : List (Metric × List Tag) :=
  [("gold.tagged.cpu", canonicalWeb1), ("gold.tagged.cpu", canonicalWeb2)]

def queryHostWeb1 : List Tag :=
  [(tagNameKey, "gold.tagged.cpu"), (tagHostKey, "web1")]

def queryCpuName : List Tag :=
  [(tagNameKey, "gold.tagged.cpu")]

def queryInvalidName : List Tag :=
  [(tagNameKey, "gold.tagged.invalid")]

theorem seriesByTag_host_web1 :
    selectByTags queryHostWeb1 taggedSeries =
      [("gold.tagged.cpu", canonicalWeb1)] := by
  decide

theorem seriesByTag_name_selects_all_matching :
    selectByTags queryCpuName taggedSeries = taggedSeries := by
  decide

theorem seriesByTag_invalid_name_empty :
    selectByTags queryInvalidName taggedSeries = [] := by
  decide

def joinWith (separator : String) : List String → String
  | [] => ""
  | [item] => item
  | item :: rest => item ++ separator ++ joinWith separator rest

def tagKeyText : TagKey → String
  | 0 => "name"
  | 1 => "host"
  | 2 => "region"
  | _ => "other"

def nonNameTagText (tag : Tag) : Option String :=
  if tag.1 == tagNameKey then none
  else some (tagKeyText tag.1 ++ "=" ++ tag.2)

def canonicalTaggedName (metric : String) (tags : List Tag) : String :=
  let rendered := (tags.filterMap nonNameTagText)
  match rendered with
  | [] => metric
  | _ => metric ++ ";" ++ joinWith ";" rendered

theorem canonical_tagged_names :
    canonicalTaggedName "gold.tagged.cpu" canonicalWeb1 =
        "gold.tagged.cpu;host=web1;region=us" ∧
      canonicalTaggedName "gold.tagged.cpu" canonicalWeb2 =
        "gold.tagged.cpu;host=web2;region=us" := by
  decide

/-! ## `DROP-CFG-01` and `DROP-CFG-02`: configuration decisions -/

inductive WriteStrategy where
  | max
  | bogus

inductive ConfigCheckResult where
  | accepted
  | rejected (diagnostics : List String)

structure ConfigSample where
  writeStrategy : WriteStrategy
  plaintextPort : Nat
  picklePort : Nat
  udpEnabled : Bool

def referenceConfig : ConfigSample :=
  { writeStrategy := .max, plaintextPort := 2003, picklePort := 2004, udpEnabled := false }

def invalidWriteStrategyConfig : ConfigSample :=
  { referenceConfig with writeStrategy := .bogus }

def checkConfig (config : ConfigSample) : ConfigCheckResult :=
  match config.writeStrategy with
  | .max => .accepted
  | .bogus => .rejected ["write-strategy", "support only"]

theorem reference_config_shape :
    referenceConfig.plaintextPort = 2003 ∧
      referenceConfig.picklePort = 2004 ∧
      referenceConfig.udpEnabled = false := by
  decide

theorem reference_config_accepted :
    checkConfig referenceConfig = .accepted := rfl

theorem invalid_write_strategy_rejected :
    checkConfig invalidWriteStrategyConfig = .rejected ["write-strategy", "support only"] := rfl

/-! ## `DROP-STO-01` and `DROP-STO-02`: effective ClickHouse storage -/

/-- A `ReplacingMergeTree(received_at)` table with `FINAL` exposes the last write
for each `(metric, timestamp)`, which is the same effective state produced by
`insertSample` when writes are applied in arrival order. -/
theorem storage_duplicate_last_write_wins (store : MetricStore) (ts : Timestamp)
    (first second : Value) :
    lookupValue (insertSample (insertSample store ts first) ts second) ts = some second :=
  insert_twice_last_wins store ts first second

theorem storage_duplicate_effective_row_count (store : MetricStore) (ts : Timestamp)
    (value : Value) :
    countAt (insertSample store ts value) ts = 1 :=
  insert_dedupes_timestamp store ts value

theorem storage_old_point_not_rendered (now lo hi ts : Timestamp)
    (h : ts < now - RetentionSeconds) :
    renderVisible now lo hi ts = false :=
  old_sample_not_visible now lo hi ts h

end Contract
