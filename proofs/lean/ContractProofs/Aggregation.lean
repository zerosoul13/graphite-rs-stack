/-!
# Formal model of storage-aggregation rollups (`DROP-STO-03`)

This module models go-whisper's `storage-aggregation.conf` aggregation methods
and `xFilesFactor` propagation threshold for the integer fixture values used by
the `go-carbon-rs` `storage_aggregation_rollups` parity scenario.

Values are exact integers, and `xFilesFactor` is represented in hundredths
(`0.5` → `50`, `0.6` → `60`, `0.8` → `80`) so comparisons stay kernel-checked.
The model records the contract semantics only; it does not prove that the Rust
implementation refines these definitions.
-/

namespace Contract

inductive AggregationMethod where
  | average
  | sum
  | last
  | max
  | min

def sumValues : List Int → Int
  | [] => 0
  | value :: rest => value + sumValues rest

def averageValues : List Int → Int
  | [] => 0
  | values => sumValues values / Int.ofNat values.length

def lastValue : List Int → Option Int
  | [] => none
  | [value] => some value
  | _ :: rest => lastValue rest

def maxValue : List Int → Option Int
  | [] => none
  | value :: rest =>
      some (rest.foldl (fun current next => if next > current then next else current) value)

def minValue : List Int → Option Int
  | [] => none
  | value :: rest =>
      some (rest.foldl (fun current next => if next < current then next else current) value)

def aggregateValues (method : AggregationMethod) (values : List Int) : Option Int :=
  match method with
  | .average =>
      if values.isEmpty then none else some (averageValues values)
  | .sum => some (sumValues values)
  | .last => lastValue values
  | .max => maxValue values
  | .min => minValue values

/-- `known / total >= xffPercent / 100`, evaluated without division. -/
def xFilesFactorMet (known total xffPercent : Nat) : Bool :=
  known * 100 ≥ total * xffPercent

def propagateAggregate (method : AggregationMethod) (known : List Int)
    (total xffPercent : Nat) : Option Int :=
  if known.isEmpty then
    none
  else if xFilesFactorMet known.length total xffPercent then
    aggregateValues method known
  else
    none

/-- A cascade to the next lower archive only receives a value when the lower
archive propagation succeeded; otherwise the chain stops. -/
def propagateChain (method : AggregationMethod) (known : List Int)
    (total xffPercent : Nat) (lowerPropagated : Bool) : Option Int :=
  if lowerPropagated then propagateAggregate method known total xffPercent else none

theorem aggregationMethod_average_fixture :
    aggregateValues .average [10, 20, 30, 40, 50] = some 30 := by
  decide

theorem aggregationMethod_sum_fixture :
    aggregateValues .sum [10, 20, 30, 40, 50] = some 150 := by
  decide

theorem aggregationMethod_last_fixture :
    aggregateValues .last [10, 20, 30, 40, 50] = some 50 := by
  decide

theorem aggregationMethod_max_fixture :
    aggregateValues .max [10, 20, 30, 40, 50] = some 50 := by
  decide

theorem aggregationMethod_min_fixture :
    aggregateValues .min [10, 20, 30, 40, 50] = some 10 := by
  decide

theorem xff_three_of_five_at_half_propagates :
    xFilesFactorMet 3 5 50 = true := by
  decide

theorem xff_three_of_five_at_six_tenths_propagates :
    xFilesFactorMet 3 5 60 = true := by
  decide

theorem xff_three_of_five_below_eight_tenths :
    xFilesFactorMet 3 5 80 = false := by
  decide

theorem xff_two_of_five_below_half :
    xFilesFactorMet 2 5 50 = false := by
  decide

theorem fixture_average_rollup :
    propagateAggregate .average [10, 20, 30, 40, 50] 5 50 = some 30 := by
  decide

theorem fixture_sum_rollup :
    propagateAggregate .sum [10, 20, 30, 40, 50] 5 50 = some 150 := by
  decide

theorem fixture_last_rollup :
    propagateAggregate .last [10, 20, 30, 40, 50] 5 50 = some 50 := by
  decide

theorem fixture_max_rollup :
    propagateAggregate .max [10, 20, 30, 40, 50] 5 50 = some 50 := by
  decide

theorem fixture_min_rollup :
    propagateAggregate .min [10, 20, 30, 40, 50] 5 50 = some 10 := by
  decide

theorem fixture_boundary_rollup :
    propagateAggregate .average [10, 20, 30] 5 60 = some 20 := by
  decide

theorem fixture_strict_no_rollup :
    propagateAggregate .average [10, 20, 30] 5 80 = none := by
  decide

theorem fixture_half_no_rollup :
    propagateAggregate .average [10, 20] 5 50 = none := by
  decide

theorem cascade_stops_when_lower_fails :
    propagateChain .average [10, 20] 5 50 false = none := rfl

theorem cascade_continues_when_lower_propagates :
    propagateChain .average [10, 20, 30] 5 60 true = some 20 := by
  decide

end Contract
