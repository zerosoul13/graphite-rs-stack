import RustImpl.GoCarbonRs.TimestampPolicy.Funs

/-!
# `DROP-ING-02` implementation refinement: fractional-timestamp truncation

This module links the Charon/Aeneas-generated Lean implementation of
`go-carbon-rs`'s pure timestamp-policy core
(`crates/timestamp-policy/src/lib.rs`, namespace
`RustImpl.GoCarbonRs.TimestampPolicy`) to a general contract model for
`DROP-ING-02` over binary64 timestamp fields.

The model defines the accepted/truncated timestamp mathematically; the
receiver extracts the sign bit, biased exponent, and fraction, treats NaN as
malformed, and applies Go's amd64 `int64(float64)` conversion. TCB assumptions
are listed in `proofs/lean/refinement-manifest.json`.
-/

namespace Contract.Refinement

open Aeneas Aeneas.Std Result ControlFlow Error
open RustImpl.GoCarbonRs.TimestampPolicy


theorem magnitude_lt_div (fraction magnitude : U64) (k : Nat) (hfrac : fraction.val < 2^52)
    (hm : magnitude.val = (2^52 + fraction.val) / 2^k) : magnitude.val < 2^63 := by
  rw [hm]
  have hle : (2^52 + fraction.val) / 2^k ≤ 2^52 + fraction.val := Nat.div_le_self _ _
  norm_num at hle hfrac ⊢
  omega
theorem magnitude_lt_shl (fraction magnitude : U64) (k : Nat) (hfrac : fraction.val < 2^52) (hk : k ≤ 10)
    (hm : magnitude.val = ((2^52 + fraction.val) <<< k) % U64.size) : magnitude.val < 2^63 := by
  have hsize : U64.size = 2^64 := by rw [U64.size_def, U64.numBits_def, UScalarTy.U64_numBits_eq]
  rw [hm, hsize, Nat.shiftLeft_eq]
  have h1 : 2^52 + fraction.val < 2^53 := by norm_num; omega
  have h2 : 2^k ≤ 2^10 := Nat.pow_le_pow_right (by norm_num) hk
  have h1' : 2^52 + fraction.val ≤ 2^53 - 1 := by omega
  have hlt : (2^52 + fraction.val) * 2^k < 2^63 := by
    have hmul := Nat.mul_le_mul h1' h2
    have h2' : (2^53 - 1) * 2^10 = 2^63 - 1024 := by norm_num
    rw [h2'] at hmul
    omega
  rw [Nat.mod_eq_of_lt (lt_trans hlt (by norm_num))]
  exact hlt
theorem shl_magnitude_val (fraction magnitude : U64) (k : Nat) (hfrac : fraction.val < 2^52) (hk : k ≤ 10)
    (hm : magnitude.val = ((2^52 + fraction.val) <<< k) % U64.size) :
    magnitude.val = (2^52 + fraction.val) * 2^k := by
  have hsize : U64.size = 2^64 := by rw [U64.size_def, U64.numBits_def, UScalarTy.U64_numBits_eq]
  rw [hm, hsize, Nat.shiftLeft_eq]
  have h1 : 2^52 + fraction.val < 2^53 := by norm_num; omega
  have h2 : 2^k ≤ 2^10 := Nat.pow_le_pow_right (by norm_num) hk
  have h1' : 2^52 + fraction.val ≤ 2^53 - 1 := by omega
  have hlt : (2^52 + fraction.val) * 2^k < 2^63 := by
    have hmul := Nat.mul_le_mul h1' h2
    have h2' : (2^53 - 1) * 2^10 = 2^63 - 1024 := by norm_num
    rw [h2'] at hmul
    omega
  rw [Nat.mod_eq_of_lt (lt_trans hlt (by norm_num))]

@[simp] theorem iscalar_lt_eq {ty} (a b : IScalar ty) : (a < b) = (a.val < b.val) := rfl
@[simp] theorem iscalar_le_eq {ty} (a b : IScalar ty) : (a ≤ b) = (a.val ≤ b.val) := rfl
@[simp] theorem uscalar_lt_eq {ty} (a b : UScalar ty) : (a < b) = (a.val < b.val) := rfl
@[simp] theorem uscalar_le_eq {ty} (a b : UScalar ty) : (a ≤ b) = (a.val ≤ b.val) := rfl

theorem uscalar_ofNat_val {ty : UScalarTy} (n : Nat) (h : n ≤ UScalar.cMax ty) :
    (UScalar.ofNat (ty := ty) n h).val = n := by
  unfold UScalar.ofNat UScalar.ofNatCore UScalar.val
  simp
theorem uscalar_ofNat_congr {ty : UScalarTy} (x : UScalar ty) (n : Nat)
    (h1 : x.val ≤ UScalar.cMax ty) (h : n ≤ UScalar.cMax ty) (hv : x.val = n) :
    UScalar.ofNat (ty := ty) x.val h1 = UScalar.ofNat (ty := ty) n h := by
  unfold UScalar.ofNat UScalar.ofNatCore UScalar.val
  simp [hv]
theorem uscalar_eq_ofNat_iff {ty : UScalarTy} (x : UScalar ty) (n : Nat)
    (h : n ≤ UScalar.cMax ty) :
    (x = UScalar.ofNat (ty := ty) n h) ↔ x.val = n := by
  constructor
  · intro he; subst he; exact uscalar_ofNat_val n h
  · intro hv
    exact (UScalar.ofNat_self_val x (by omega)).symm.trans
      (uscalar_ofNat_congr x n (by omega) h hv)
theorem u64_bne_zero (x : U64) : (x != 0#u64) = true ↔ x.val ≠ 0 := by
  simp [bne, uscalar_eq_ofNat_iff]
theorem hcast_u16_i64_val (x : U16) : (UScalar.hcast .I64 x).val = (x.val : Int) := by
  have h := UScalar.hcast_inBounds_spec .I64 x (by scalar_tac)
  simpa [WP.spec_ok, lift] using h
theorem hcast_i64_u32_val (x : I64) (h0 : 0 ≤ x.val) (hmax : x.val ≤ 4294967295) :
    (IScalar.hcast .U32 x).val = x.val.toNat := by
  have h := IScalar.hcast_inBounds_spec .U32 x (by scalar_tac)
  simp only [WP.spec_ok, lift] at h
  have h' : ((IScalar.hcast .U32 x).val : Int) = x.val := by simpa using h
  omega
theorem hcast_u32_le52 (x : I64) (h0 : ¬ x.val < 0) (h : x.val ≤ 52) :
    (IScalar.hcast .U32 x).val = x.val.toNat := hcast_i64_u32_val x (by omega) (by omega)
theorem hcast_u32_between (x : I64) (h0 : ¬ x.val < 0) (h1 : ¬ x.val ≤ 52) (h2 : ¬ 63 ≤ x.val) :
    (IScalar.hcast .U32 x).val = x.val.toNat := hcast_i64_u32_val x (by omega) (by omega)

theorem hcast_u64_i64_val (x : U64) (h : x.val < 2^63) :
    (UScalar.hcast .I64 x).val = (x.val : Int) := by
  have hb : x.val ≤ IScalar.max .I64 := by
    rw [IScalar.max_IScalarTy_I64_eq, I64.max_eq]; omega
  have hh := UScalar.hcast_inBounds_spec .I64 x hb
  simpa [WP.spec_ok, lift] using hh
theorem ts_i64_min_val : core.num.I64.MIN.val = -9223372036854775808 := by
  unfold core.num.I64.MIN; simp [IScalar.ofInt, I64.rMin]
theorem u16_2047 : (2047#u16).val = 2047 := by decide
theorem u64_0 : (0#u64).val = 0 := by decide
theorem i64_0 : (0#i64).val = 0 := by decide
theorem i64_52 : (52#i64).val = 52 := by decide
theorem i64_63 : (63#i64).val = 63 := by decide
theorem i64_1023 : (1023#i64).val = 1023 := by decide
theorem u32_52 : (52#u32).val = 52 := by decide
theorem U64_size_eq : U64.size = 2^64 := by rw [U64.size_def, U64.numBits_def, UScalarTy.U64_numBits_eq]
theorem nat_shl52 : (1 <<< 52) % U64.size = 2^52 := by rw [U64_size_eq, Nat.shiftLeft_eq]; norm_num
theorem nat_shr_eq (a sh : Nat) : a >>> sh = a / 2^sh := by rw [Nat.shiftRight_eq_div_pow]
theorem nat_shl_eq (a sh : Nat) (h : a * 2^sh < 2^64) : (a <<< sh) % 2^64 = a * 2^sh := by
  rw [Nat.shiftLeft_eq]; exact Nat.mod_eq_of_lt h

def modelTimestamp (negative : Bool) (exponent fraction : Nat) : Option Int :=
  if exponent = 2047 then
    if fraction = 0 then some (-9223372036854775808) else none
  else if exponent = 0 then some 0
  else
    let unbiased : Int := (exponent : Int) - 1023
    if unbiased < 0 then some 0
    else if 63 ≤ unbiased then some (-9223372036854775808)
    else
      let significand : Nat := 2 ^ 52 + fraction
      let magnitude : Int :=
        if unbiased ≤ 52 then
          Int.ofNat (significand / 2 ^ (52 - unbiased.toNat))
        else
          Int.ofNat (significand * 2 ^ (unbiased.toNat - 52))
      if negative then some (-magnitude) else some magnitude
def RefinesTimestampChoice (negative : Bool) (exponent fraction : Nat) :
    TimestampDecision → Prop
  | TimestampDecision.Rejected => modelTimestamp negative exponent fraction = none
  | TimestampDecision.Accepted ts =>
      ∃ value, modelTimestamp negative exponent fraction = some value ∧ ts.val = value
theorem refines_DROP_ING_02 (negative : Bool) (exponent : Std.U16) (fraction : Std.U64)
    (hfrac : fraction.val < 2 ^ 52) :
    classify_timestamp_fields negative exponent fraction ⦃ r =>
      RefinesTimestampChoice negative exponent.val fraction.val r ⦄ := by
  unfold classify_timestamp_fields RefinesTimestampChoice modelTimestamp
  step*
  all_goals (try simp_all only [uscalar_ofNat_val, uscalar_eq_ofNat_iff, u64_bne_zero, ts_i64_min_val,
    u16_2047, u64_0, i64_0, i64_52, i64_63, i64_1023, u32_52, hcast_u16_i64_val,
    Nat.shiftRight_eq_div_pow, nat_shl52, ↓reduceIte, ne_eq, not_false_eq_true, not_not, iscalar_lt_eq, iscalar_le_eq, uscalar_lt_eq, uscalar_le_eq, IScalar.min_IScalarTy_I64_eq, I64.min_eq, hcast_i64_u32_val, hcast_u32_le52, hcast_u32_between])
  all_goals try (rw [← unbiased_post] at *; clear unbiased_post)
  all_goals (try simp_all only [uscalar_ofNat_val, uscalar_eq_ofNat_iff, u64_bne_zero, ts_i64_min_val,
    u16_2047, u64_0, i64_0, i64_52, i64_63, i64_1023, u32_52, hcast_u16_i64_val,
    Nat.shiftRight_eq_div_pow, nat_shl52, ↓reduceIte, ne_eq, not_false_eq_true, not_not, iscalar_lt_eq, iscalar_le_eq, uscalar_lt_eq, uscalar_le_eq, IScalar.min_IScalarTy_I64_eq, I64.min_eq, hcast_i64_u32_val, hcast_u32_le52, hcast_u32_between])
  all_goals try omega
  all_goals try (have h63 : ¬ ((63 : Int) ≤ unbiased.val) := by omega
                 rw [if_neg h63])
  -- branch unbiased ≤ 52: rewrite the negative-cast value using its bound
  all_goals
    try (
      have hb : magnitude.val < 2^63 :=
        magnitude_lt_div fraction magnitude (52 - (unbiased.val).toNat) hfrac magnitude_post
      rw [hcast_u64_i64_val magnitude hb]
      simp only [magnitude_post])
  -- branch 53 ≤ unbiased < 63: rewrite shift to multiplication
  all_goals
    try (
      have hu0 : 0 ≤ unbiased.val := by omega
      have hult : unbiased.val < 63 := by omega
      have hk : ((unbiased.val : Int).toNat - 52) ≤ 10 := by
        have hto : (((unbiased.val : Int).toNat : Int) = unbiased.val) := Int.toNat_of_nonneg hu0
        omega
      have hv := shl_magnitude_val fraction magnitude ((unbiased.val : Int).toNat - 52) hfrac hk magnitude_post
      have hb : magnitude.val < 2^63 := by
        rw [hv]
        have h1 : 2^52 + fraction.val < 2^53 := by norm_num; omega
        have h2 : 2^((unbiased.val : Int).toNat - 52) ≤ 2^10 := Nat.pow_le_pow_right (by norm_num) hk
        have h1' : 2^52 + fraction.val ≤ 2^53 - 1 := by omega
        have hmul := Nat.mul_le_mul h1' h2
        have h2' : (2^53 - 1) * 2^10 = 2^63 - 1024 := by norm_num
        rw [h2'] at hmul
        omega
      rw [hcast_u64_i64_val magnitude hb, hv])
  all_goals try simp only [magnitude_post]
  all_goals try omega
  all_goals try rfl
  all_goals try simp
end Contract.Refinement
