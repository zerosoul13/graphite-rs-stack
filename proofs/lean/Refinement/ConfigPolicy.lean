import RustImpl.GoCarbonRs.ConfigPolicy.Funs

/-!
# `DROP-CFG-02` implementation refinement: cache write-strategy validation

This module links the Charon/Aeneas-generated Lean implementation of
`go-carbon-rs`'s pure config-policy core (`crates/config-policy/src/lib.rs`,
namespace `RustImpl.GoCarbonRs.ConfigPolicy`) to a general contract model for
`DROP-CFG-02` over the full `&str` input domain.

The contract model is independent of the Aeneas implementation. The model
operates on byte strings (`List U8`) and is linked to Rust `Str = Slice U8` via
`s.val`; the literal byte constants encode the contract's fixture strings.
The only external standard-library function is `str` equality, modeled in
`RustImpl.GoCarbonRs.ConfigPolicy.FunsExternal`.

TCB assumptions for this refinement are listed in
`proofs/lean/refinement-manifest.json`.
-/

namespace Contract.Refinement

open Aeneas Aeneas.Std Result ControlFlow Error
open RustImpl.GoCarbonRs.ConfigPolicy

/-- Byte encoding of the supported write-strategy values. -/
def maxStrategyBytes : List U8 := (toStr "max").val
def sortedStrategyBytes : List U8 := (toStr "sorted").val
def noopStrategyBytes : List U8 := (toStr "noop").val

/-- Normative `DROP-CFG-02` model decision over an arbitrary byte string. -/
inductive WriteStrategyDecision where
  | accepted
  | rejected (diagnostics : List String)
  deriving DecidableEq

/-- Contract model `M_DROP-CFG-02`: `max`, `sorted`, and `noop` are supported;
every other strategy is rejected with the required diagnostic fragments
`write-strategy` and `support only`. -/
def modelCheckWriteStrategy (bytes : List U8) : WriteStrategyDecision :=
  if bytes = maxStrategyBytes ∨ bytes = sortedStrategyBytes ∨
      bytes = noopStrategyBytes
  then .accepted
  else .rejected ["write-strategy", "support only"]

/-- Model theorem: the accepted domain is exactly the three supported strategies. -/
theorem model_accepted_iff (bytes : List U8) :
    modelCheckWriteStrategy bytes = .accepted ↔
      (bytes = maxStrategyBytes ∨ bytes = sortedStrategyBytes ∨
        bytes = noopStrategyBytes) := by
  unfold modelCheckWriteStrategy
  by_cases h : bytes = maxStrategyBytes ∨ bytes = sortedStrategyBytes ∨
      bytes = noopStrategyBytes
  · simp [h]
  · simp [h]

/-- Model theorem: every rejected strategy gets the two contract diagnostic fragments. -/
theorem model_rejected_iff (bytes : List U8) :
    modelCheckWriteStrategy bytes = .rejected ["write-strategy", "support only"] ↔
      ¬ (bytes = maxStrategyBytes ∨ bytes = sortedStrategyBytes ∨
        bytes = noopStrategyBytes) := by
  unfold modelCheckWriteStrategy
  by_cases h : bytes = maxStrategyBytes ∨ bytes = sortedStrategyBytes ∨
      bytes = noopStrategyBytes
  · simp [h]
  · simp [h]

/-- The observable refinement relation `R_DROP-CFG-02` between the translated
implementation result and the model decision. -/
def RefinesWriteStrategy
    (impl : Result (core.result.Result Unit WriteStrategyDiagnostic))
    (bytes : List U8) : Prop :=
  match modelCheckWriteStrategy bytes with
  | .accepted => impl = ok (core.result.Result.Ok ())
  | .rejected diagnostics =>
      ∃ d : WriteStrategyDiagnostic,
        impl = ok (core.result.Result.Err d) ∧
        diagnostics = ["write-strategy", "support only"] ∧
        d.key = toStr "cache.write-strategy" ∧
        d.hint = toStr "support only"

theorem str_val_max_iff (s : Str) : s.val = maxStrategyBytes ↔ s = toStr "max" := by
  unfold maxStrategyBytes
  exact (Slice.eq_iff s (toStr "max")).symm

theorem str_val_sorted_iff (s : Str) :
    s.val = sortedStrategyBytes ↔ s = toStr "sorted" := by
  unfold sortedStrategyBytes
  exact (Slice.eq_iff s (toStr "sorted")).symm

theorem str_val_noop_iff (s : Str) : s.val = noopStrategyBytes ↔ s = toStr "noop" := by
  unfold noopStrategyBytes
  exact (Slice.eq_iff s (toStr "noop")).symm

/-- `DROP-CFG-02` refinement: the mechanically translated Rust pure core
refines the general contract model for every valid byte string. -/
theorem refines_DROP_CFG_02 (s : Str) :
    RefinesWriteStrategy (check_write_strategy s) s.val := by
  unfold RefinesWriteStrategy
  by_cases hmax : s = toStr "max"
  · have hmodel : modelCheckWriteStrategy s.val = .accepted := by
      unfold modelCheckWriteStrategy
      simp [hmax, maxStrategyBytes]
    rw [hmodel]
    simp [check_write_strategy, Str.Insts.CoreCmpPartialEqStr.eq, hmax]
  · have hmaxv : s.val ≠ maxStrategyBytes := fun h => hmax ((str_val_max_iff s).mp h)
    by_cases hsorted : s = toStr "sorted"
    · have hmodel : modelCheckWriteStrategy s.val = .accepted := by
        unfold modelCheckWriteStrategy
        simp [hsorted, maxStrategyBytes, sortedStrategyBytes]
      rw [hmodel]
      simp [check_write_strategy, Str.Insts.CoreCmpPartialEqStr.eq, hsorted]
    · have hsortedv : s.val ≠ sortedStrategyBytes :=
        fun h => hsorted ((str_val_sorted_iff s).mp h)
      by_cases hnoop : s = toStr "noop"
      · have hmodel : modelCheckWriteStrategy s.val = .accepted := by
          unfold modelCheckWriteStrategy
          simp [hnoop, maxStrategyBytes, sortedStrategyBytes, noopStrategyBytes]
        rw [hmodel]
        simp [check_write_strategy, Str.Insts.CoreCmpPartialEqStr.eq, hnoop]
      · have hnoopv : s.val ≠ noopStrategyBytes :=
          fun h => hnoop ((str_val_noop_iff s).mp h)
        have hmodel : modelCheckWriteStrategy s.val =
            .rejected ["write-strategy", "support only"] := by
          unfold modelCheckWriteStrategy
          simp [hmaxv, hsortedv, hnoopv]
        rw [hmodel]
        simp only [check_write_strategy, Str.Insts.CoreCmpPartialEqStr.eq, bind_ok]
        simp [hmax, hsorted, hnoop]

end Contract.Refinement
