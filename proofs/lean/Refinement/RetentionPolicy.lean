import RustImpl.GoCarbonRs.RetentionPolicy.Funs

/-!
# `DROP-TIME-02` implementation refinement: retention archive selection

This module links the Charon/Aeneas-generated Lean implementation of
`go-carbon-rs`'s pure retention-policy core (`crates/retention-policy/src/lib.rs`,
namespace `RustImpl.GoCarbonRs.RetentionPolicy`) to a general contract model for
`DROP-TIME-02` over the full slice/timestamp domain.

The model uses mathematical saturating `i64` arithmetic (`modelMaxRetention`,
`modelAge`) and states the first-archive-covering-age decision independently of
the translated loop. TCB assumptions are listed in
`proofs/lean/refinement-manifest.json`.
-/

namespace Contract.Refinement

open Aeneas Aeneas.Std Result ControlFlow Error
open RustImpl.GoCarbonRs.RetentionPolicy

@[simp] theorem ret_iscalar_lt_eq {ty} (a b : IScalar ty) : (a < b) = (a.val < b.val) := rfl
@[simp] theorem ret_iscalar_le_eq {ty} (a b : IScalar ty) : (a ≤ b) = (a.val ≤ b.val) := rfl

def modelI64Max : Int := 9223372036854775807
def modelI64Min : Int := -9223372036854775808
def modelMaxRetention (seconds_per_point points : Int) : Int :=
  let product := seconds_per_point * points
  if product > modelI64Max then modelI64Max
  else if product < modelI64Min then modelI64Min
  else product
def modelAge (now timestamp : Int) : Int :=
  let diff := now - timestamp
  if diff > modelI64Max then modelI64Max
  else if diff < modelI64Min then modelI64Min
  else diff
def modelEntryMax (retentions : Slice Retention) (k : Nat) : Int :=
  match retentions.val[k]? with
  | some r => modelMaxRetention r.seconds_per_point.val r.points.val
  | none => 0
def RefinesArchiveChoice (retentions : Slice Retention) (age : Int) :
    Option Std.Usize → Prop
  | some j =>
      j.val < retentions.length ∧
      age ≤ modelEntryMax retentions j.val ∧
      ∀ k, k < j.val → modelEntryMax retentions k < age
  | none =>
      ∀ k, k < retentions.length → modelEntryMax retentions k < age

theorem i64_max_val : core.num.I64.MAX.val = modelI64Max := by
  unfold core.num.I64.MAX modelI64Max; simp [IScalar.ofInt, I64.rMax]
theorem i64_min_val : core.num.I64.MIN.val = modelI64Min := by
  unfold core.num.I64.MIN modelI64Min; simp [IScalar.ofInt, I64.rMin]

@[step] theorem max_retention_spec (r : Retention) :
    Retention.max_retention r ⦃ res =>
      res.val = modelMaxRetention r.seconds_per_point.val r.points.val ⦄ := by
  unfold Retention.max_retention core.num.I64.saturating_mul modelMaxRetention
  simp only [WP.spec_ok]
  by_cases h1 : r.seconds_per_point.val * r.points.val > 9223372036854775807
  · simp [h1, modelI64Max, I64.rMax]
  · have h1m : ¬ (r.seconds_per_point.val * r.points.val > modelI64Max) := by simpa [modelI64Max] using h1
    by_cases h2 : r.seconds_per_point.val * r.points.val < -9223372036854775808
    · have h2m : r.seconds_per_point.val * r.points.val < modelI64Min := by simpa [modelI64Min] using h2
      simp [h1, h2, h1m, h2m, modelI64Min, I64.rMin]
    · have h2m : ¬ (r.seconds_per_point.val * r.points.val < modelI64Min) := by simpa [modelI64Min] using h2
      simp [h1, h2, h1m, h2m, WP.spec_ok, I64.ofInt_val_eq]

theorem saturating_sub_spec (left right : Std.I64) :
    saturating_sub left right ⦃ res => res.val = modelAge left.val right.val ⦄ := by
  unfold saturating_sub
  simp only [lift]
  change WP.spec (Std.bind (ok (I64.checked_sub left right)) (fun o => match o with
    | none => if right < 0#i64 then ok core.num.I64.MAX else ok core.num.I64.MIN
    | some value => ok value)) (fun res => res.val = modelAge left.val right.val)
  rw [bind_ok]
  generalize hc : left.checked_sub right = c
  have hs := I64.checked_sub_bv_spec left right
  have hc' : core.num.checked_sub_IScalar left right = c := hc
  rw [hc'] at hs
  cases c with
  | none =>
    simp only at hs
    have hne : ¬ (I64.min ≤ left.val - right.val ∧ left.val - right.val ≤ I64.max) := hs
    have hbits : IScalarTy.I64.numBits = 64 := rfl
    have hlb := IScalar.hBounds left
    have hrb := IScalar.hBounds right
    rw [hbits] at hlb hrb
    norm_num at hlb hrb
    simp only [I64.min_eq, I64.max_eq] at hne
    by_cases hr : right < 0#i64
    · have hr' : right.val < 0 := by simpa using hr
      simp only [hr, ↓reduceIte, WP.spec_ok]
      have hdiff : left.val - right.val > modelI64Max := by rw [modelI64Max]; omega
      have hm : modelAge left.val right.val = modelI64Max := by
        unfold modelAge; rw [if_pos hdiff]
      rw [hm, i64_max_val]
    · have hr' : ¬ right.val < 0 := by simpa using hr
      simp only [hr, ↓reduceIte, WP.spec_ok]
      have hdiff : left.val - right.val < modelI64Min := by rw [modelI64Min]; omega
      have hnotmax : ¬ left.val - right.val > modelI64Max := by rw [modelI64Max]; omega
      have hm : modelAge left.val right.val = modelI64Min := by
        unfold modelAge; rw [if_neg hnotmax, if_pos hdiff]
      rw [hm, i64_min_val]
  | some value =>
    simp only at hs
    simp only [WP.spec_ok]
    obtain ⟨_hmin, _hmax, hval, _hbv⟩ := hs
    have hm : modelAge left.val right.val = left.val - right.val := by
      unfold modelAge
      have hmin := _hmin; have hmax := _hmax
      simp only [I64.min_eq, I64.max_eq] at hmin hmax
      have hnotmax : ¬ left.val - right.val > modelI64Max := by rw [modelI64Max]; omega
      have hnotmin : ¬ left.val - right.val < modelI64Min := by rw [modelI64Min]; omega
      rw [if_neg hnotmax, if_neg hnotmin]
    rw [hm, hval]

theorem modelEntryMax_eq_of_index (retentions : Slice Retention) (p : Nat) (hplt : p < retentions.length)
    (r : Retention) (hr : r = retentions.val[p]'(hplt)) :
    modelEntryMax retentions p = modelMaxRetention r.seconds_per_point.val r.points.val := by
  unfold modelEntryMax
  rw [hr]
  have hget : retentions.val[p]? = some (retentions.val[p]'(hplt)) := List.getElem?_eq_getElem hplt
  simp [hget]

theorem archive_loop_spec (retentions : Slice Retention) (age : Std.I64) :
    ∀ index : Std.Usize,
      index.val ≤ retentions.length →
      (∀ k, k < index.val → modelEntryMax retentions k < age.val) →
      archive_index_for_loop retentions age index ⦃ res =>
        match res with
        | some j =>
            index.val ≤ j.val ∧ j.val < retentions.length ∧
            age.val ≤ modelEntryMax retentions j.val ∧
            ∀ k, k < j.val → modelEntryMax retentions k < age.val
        | none =>
            ∀ k, k < retentions.length → modelEntryMax retentions k < age.val
      ⦄ := by
  intro index hinv hprev
  unfold archive_index_for_loop
  apply loop.spec_decr_nat
    (fun (p : Std.Usize) => retentions.length - p.val)
    (fun (p : Std.Usize) => index.val ≤ p.val ∧ p.val ≤ retentions.length ∧
      ∀ k, k < p.val → modelEntryMax retentions k < age.val)
    (fun res => match res with
      | some j => index.val ≤ j.val ∧ j.val < retentions.length ∧
          age.val ≤ modelEntryMax retentions j.val ∧
          ∀ k, k < j.val → modelEntryMax retentions k < age.val
      | none => ∀ k, k < retentions.length → modelEntryMax retentions k < age.val)
    (fun p => archive_index_for_loop.body retentions age p)
    index
  · intro p hp
    unfold archive_index_for_loop.body
    by_cases hlt : p.val < retentions.length
    · have hcmp : p < retentions.len := by simpa [Slice.len_val] using hlt
      simp only [hcmp, ↓reduceIte]
      step*
      all_goals simp only [ret_iscalar_le_eq, ret_iscalar_lt_eq] at *
      · -- done (some p)
        rcases hp with ⟨hip, hple, hprevp⟩
        refine ⟨hip, hlt, ?_, ?_⟩
        · have hrval : r = retentions.val[p.val]'(by omega) := by simpa using r_post
          have hme : modelEntryMax retentions p.val =
              modelMaxRetention r.seconds_per_point.val r.points.val :=
            modelEntryMax_eq_of_index retentions p.val hlt r hrval
          rw [hme, i1_post.symm]
          omega
        · intro k hk
          exact hprevp k hk
      · -- cont (p + 1)
        rcases hp with ⟨hip, hple, hprevp⟩
        have hlt_age : i1.val < age.val := by omega
        refine ⟨?_, ?_, ?_, ?_⟩
        · rw [index1_post]; omega
        · rw [index1_post]; omega
        · intro k hk
          rw [index1_post] at hk
          by_cases hkp : k < p.val
          · exact hprevp k hkp
          · have hkeq : k = p.val := by omega
            subst hkeq
            have hrval : r = retentions.val[p.val]'(by omega) := by simpa using r_post
            have hme : modelEntryMax retentions p.val =
                modelMaxRetention r.seconds_per_point.val r.points.val :=
              modelEntryMax_eq_of_index retentions p.val hlt r hrval
            rw [hme, i1_post.symm]
            exact hlt_age
        · rw [index1_post]; omega
    · have hcmp : ¬ p < retentions.len := by simpa [Slice.len_val] using hlt
      have hge : retentions.length ≤ p.val := by omega
      simp only [hcmp, ↓reduceIte]
      step*
  · exact ⟨le_refl _, hinv, hprev⟩


theorem refines_DROP_TIME_02 (retentions : Slice Retention) (timestamp now : Std.I64) :
    archive_index_for retentions timestamp now ⦃ res =>
      RefinesArchiveChoice retentions (modelAge now.val timestamp.val) res ⦄ := by
  unfold archive_index_for
  apply WP.spec_bind (Pₘ := fun age : Std.I64 => age.val = modelAge now.val timestamp.val)
    (Pₖ := fun res : Option Std.Usize =>
      RefinesArchiveChoice retentions (modelAge now.val timestamp.val) res)
  · exact saturating_sub_spec now timestamp
  · intro age hage
    refine WP.spec_mono
      (archive_loop_spec retentions age 0#usize (by simp) (by
        intro k hk
        have hk' : k < 0 := by simpa using hk
        omega)) ?_
    intro res hres
    rw [← hage]
    cases res with
    | none => exact hres
    | some j => exact ⟨hres.2.1, hres.2.2.1, hres.2.2.2⟩
end Contract.Refinement
