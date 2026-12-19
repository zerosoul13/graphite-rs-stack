import RustImpl.GraphiteApiRs.GridPolicy.Funs

/-!
# `DROP-TIME-03` implementation refinement: future render clipping

This module links the Charon/Aeneas-generated Lean implementation of
`graphite-api-rs`'s pure render-grid core (`crates/grid-policy/src/lib.rs`,
namespace `RustImpl.GraphiteApiRs.GridPolicy`) to the `DROP-TIME-03` contract
model (`future_sample_not_visible` in `ContractProofs.Model`). TCB assumptions
are listed in `proofs/lean/refinement-manifest.json`.
-/

namespace Contract.Refinement

open Aeneas Aeneas.Std Result ControlFlow Error
open RustImpl.GraphiteApiRs.GridPolicy

/-- `DROP-TIME-03` clamp: render queries never extend past the reference now. -/
theorem clamp_until_le_reference_now (upper reference_now : Std.I64) :
    clamp_until upper reference_now ⦃ res => res.val ≤ reference_now.val ⦄ := by
  unfold clamp_until
  by_cases h : upper > reference_now
  · simp only [h, ↓reduceIte, WP.spec_ok]
    exact Int.le_refl _
  · simp only [h, ↓reduceIte, WP.spec_ok]
    exact Int.le_of_not_gt h

/-- `DROP-TIME-03`: after clamping `until` to the reference now, no future
point can be assigned to a render bucket. -/
theorem refines_DROP_TIME_03
    (upper reference_now timestamp lo : Std.I64) (step : Std.U64)
    (clamped : Std.I64)
    (hclamp : clamp_until upper reference_now = ok clamped)
    (hfuture : reference_now.val < timestamp.val) :
    ∀ result,
      bucket_for_point timestamp lo clamped step = ok result → result = none := by
  have hclamp_le : clamped.val ≤ reference_now.val := by
    have hspec := clamp_until_le_reference_now upper reference_now
    rw [hclamp] at hspec
    simpa [WP.spec_ok] using hspec
  have hlt : clamped.val < timestamp.val := lt_of_le_of_lt hclamp_le hfuture
  intro result hres
  unfold bucket_for_point at hres
  by_cases h1 : timestamp ≤ lo
  · simp only [h1, ↓reduceIte] at hres
    simpa using hres.symm
  · have hgt : timestamp > clamped := hlt
    simp only [h1, hgt, ↓reduceIte] at hres
    simpa using hres.symm

end Contract.Refinement
