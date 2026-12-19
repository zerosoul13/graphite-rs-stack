-- Hand-written model for the external Rust standard-library function used by
-- the Aeneas-generated DROP-TIME-02 pure core.
--
-- List Aeneas TCB dependencies introduced here:
--   * `core::num::{i64}::saturating_mul` is modeled as mathematical saturating
--     signed 64-bit multiplication on `Std.I64.val`.
module
public import Aeneas
public import RustImpl.GoCarbonRs.RetentionPolicy.Types
@[expose] public section
open Aeneas Aeneas.Std Result ControlFlow Error
set_option linter.dupNamespace false
set_option linter.hashCommand false
set_option linter.unusedVariables false
set_option linter.style.whitespace false
set_option linter.style.setOption false
set_option linter.style.longLine false
set_option linter.internalConstructors false

set_option maxHeartbeats 1000000
set_option maxRecDepth 2048
open RustImpl.GoCarbonRs.RetentionPolicy

/-- Model of Rust `i64::saturating_mul`: multiply in mathematical integers and
clamp to the signed 64-bit range. -/
@[rust_fun "core::num::{i64}::saturating_mul"]
def core.num.I64.saturating_mul (left right : Std.I64) : Result Std.I64 :=
  let product := left.val * right.val
  if h1 : product > 9223372036854775807 then
    ok core.num.I64.MAX
  else if h2 : product < -9223372036854775808 then
    ok core.num.I64.MIN
  else
    ok (I64.ofIntCore product (by
      have hbits : IScalarTy.I64.numBits = 64 := rfl
      rw [hbits]
      norm_num
      constructor <;> omega))
