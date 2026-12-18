-- Hand-written model for the external Rust standard-library function used by
-- the Aeneas-generated DROP-CFG-02 pure core.
--
-- List Aeneas TCB dependencies introduced here:
--   * `core::str::traits::{impl core::cmp::PartialEq<str> for str}::eq` is
--     modeled as structural equality of `Str = Slice U8` (`decide (a = b)`).
--     This is the standard Aeneas representation of Rust `str` bytes; the
--     Rust input domain is valid UTF-8 `&str`, which is a subset.
module
public import Aeneas
public import RustImpl.GoCarbonRs.ConfigPolicy.Types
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
open RustImpl.GoCarbonRs.ConfigPolicy

/-- Model of Rust `core::str::traits::{impl PartialEq<str> for str}::eq` as
byte-slice equality on `Str = Slice U8`. -/
@[rust_fun "core::str::traits::{core::cmp::PartialEq<str, str>}::eq"]
def Str.Insts.CoreCmpPartialEqStr.eq (a b : Str) : Result Bool :=
  ok (decide (a = b))
