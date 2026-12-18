# Plan: Lean implementation refinement for the drop-in proof bar

- Status: planning baseline (BRO-14, 2026-12-17)
- Decision record: [`docs/adr/0002-lean-implementation-refinement-proof-bar.md`](../adr/0002-lean-implementation-refinement-proof-bar.md)
- Cross-repo tracking: [graphite-rs-stack #5](https://github.com/zerosoul13/graphite-rs-stack/issues/5),
  [carbon-relay-rs #40](https://github.com/zerosoul13/carbon-relay-rs/issues/40),
  [graphite-api-rs #2](https://github.com/zerosoul13/graphite-api-rs/issues/2)
- Per-clause proof-status tables:
  [carbon-relay-rs](https://github.com/zerosoul13/carbon-relay-rs/blob/main/docs/proof-status.md),
  [go-carbon-rs](https://github.com/zerosoul13/go-carbon-rs/blob/main/docs/proof-status.md),
  [graphite-api-rs](https://github.com/zerosoul13/graphite-api-rs/blob/main/docs/proof-status.md)

## 1. Problem

The stack currently has three kinds of evidence:

1. **Behavioural evidence:** golden-signal conformance (`conformance/`), Go
   oracle parity (`crates/parity` in carbon-relay-rs, `go-carbon-parity` in
   go-carbon-rs), and Rust unit/integration tests.
2. **Model-level Lean proofs:** `proofs/lean` in this repository and
   `graphite-api-rs/proofs/lean`, checked with `lake build`, no `sorry`.
3. **Documentation:** contracts, ADRs, README compatibility matrices, and the
   VDC scorecard.

Model-level Lean proves properties of a model and its contract examples. It
does **not** prove that the Rust binaries refine that model. Parity and
conformance tests are samples, not proofs. Until BRO-14, "drop-in" surfaces did
not distinguish these levels; the README Proof Wall (BRO-10) and the
proof-freshness gate (BRO-11) now require the five-status vocabulary and refuse
**Proven drop-in** without implementation refinement.

## 2. What implementation refinement means for this stack

### 2.1 Terms

For a contract clause `c`:

- **Contract model `M_c`** — Lean 4 definitions and specification theorems
  expressing clause `c`'s normative behavior over its full input domain
  (not only golden fixtures). For a pure clause, `M_c` is a function `Inputs →
  Outputs` (or a relation when representations differ). For a stateful clause,
  `M_c` is a labeled transition system with initial states, enabled transitions,
  observations (delivered points, counters, startup errors, exit state), and
  the clause's safety/liveness properties under an explicit scheduler and I/O
  model.
- **Rust implementation `I_c`** — the exact Rust source implementing clause
  `c`, pinned by file path and SHA-256 in the refinement manifest.
- **Refinement relation `R_c`** — an explicit Lean relation between the
  implementation model and the contract model. For pure clauses, equality of
  observable output values (with explicit representation maps, e.g. `f64` →
  `Rat` only where exact, byte strings, error variants). For stateful clauses,
  a forward simulation relation: every implementation step is matched by zero
  or more model steps with related observations, preserving the clause
  invariants and delivering every point the model requires (at-least-once
  duplicates permitted only where the contract permits them).

### 2.2 Acceptance test for "implementation refinement proved"

A clause may be marked **Proven drop-in** only when all of the following exist
and CI verifies them:

1. **General model.** The clause model `M_c` covers the clause's domain, not
   only fixture instances. Fixture theorems may stay as regression checks, but
   do not substitute for a general statement.
2. **Translation or checked link.** A Lean implementation definition `I_c` is
   derived mechanically from the Rust source for the supported Rust subset
   using pinned Charon/Aeneas (or an accepted equivalent), **or** the Rust code
   is factored into a small pure core that the pinned toolchain translates.
   Hand-written Lean mirrors are not sufficient. If neither is possible for a
   clause, the clause cannot be marked **Proven drop-in**; it stays
   **Partial**, **Gap**, or **Out of scope** with a recorded reason.
3. **Machine-checked refinement theorem.** A theorem named `refines_<clause>`
   (or `refines_<function>`) in the pinned Lean toolchain proves `R_c I_c M_c`
   for the full precondition domain of clause `c`, with:
   - zero `sorry`/`admit` in the proof scope;
   - no axioms beyond Lean's kernel and the explicitly listed TCB assumptions
     (declared in the refinement manifest and documented below);
   - `native_decide` only for concrete finite regression lemmas, never as the
     refinement theorem itself.
4. **Refinement manifest entry.** `proofs/lean/refinement-manifest.json` maps
   each proven clause to its component, clause id, refinement theorem,
   model theorems, translated source file paths, and SHA-256 hashes of those
   Rust files. The proof-freshness gate checks the entry and fails if the Rust
   source hash drifted or the theorem is missing.
5. **Behavioural evidence.** Passing parity/conformance evidence exists and is
   cited in the README compatibility matrix and the component clause table, as
   required by the README Proof Wall standard.
6. **Manifest flags.** `docs/proof-wall.json` sets the component's
   `lean_proof_level: "implementation"` and `implementation_refinement: true`.

What does **not** count as implementation refinement:

- model-only theorems, even if general over the model;
- golden-fixture or contract-example theorems (including `native_decide`);
- parity tests, conformance signals, fuzzing, or property tests (these remain
  the executable cross-check);
- a hand-maintained Lean copy of Rust logic with no mechanical link;
- ADR, README, or contract claims.

### 2.3 Model-to-code method

**Pure clauses** (`refinement (pure)`):

- Pin `leanprover/lean4:v4.37.1`, Charon, and Aeneas versions in the stack repo
  and CI image.
- Run Charon/Aeneas on the Rust module into a Lean namespace
  (`RustImpl.<Component>.<Module>`); keep the generated Lean output in the
  repository so `lake build` checks it without needing network at proof time.
- State preconditions for the supported subset (e.g. bounded lengths, UTF-8
  invariants, `f64` finiteness) as Lean hypotheses; reject preconditions that
  the Rust code does not enforce.
- Prove `refines_* : ∀ x, P(x) → R (I_c x) (M_c x)`.
- Treat dependencies that cannot be translated (Rust `regex` engine, `md-5`,
  `snap`, `serde`/`toml`) as named TCB components with an explicit Lean
  interface and assumptions, or replace the dependency call with a verified
  pure model where the clause permits.

**Stateful clauses** (`refinement (stateful)`):

- Model the component's state as a Lean transition system (Table, Routes, Ring,
  Destination, Spool, listener framing, ingest pipeline, HTTP render, ClickHouse
  read/write step).
- Factor Rust per-step transition functions into a pure core where practical
  and translate them with the same toolchain; prove a forward simulation
  relation from each translated step to the model transition, under explicit
  scheduler and I/O assumptions.
- State liveness/delivery properties in the model (for example: every accepted
  in-contract point is eventually handed to a destination or spooled; shutdown
  flushes accepted points; at-least-once replay never drops a spooled point).
- Anything the prover cannot model (OS scheduling fairness, TCP delivery, disk
  durability, ClickHouse `ReplacingMergeTree(received_at)`/`FINAL` semantics,
  wall clock) is an explicit TCB assumption, named per clause in the refinement
  manifest. A clause whose required property depends on an unverifiable
  assumption outside the documented TCB stays **Partial** or **Out of scope**,
  not **Proven drop-in**.

### 2.4 Trusted computing base (TCB)

Shared TCB for the stack:

- Lean 4 kernel and pinned toolchain (`leanprover/lean4:v4.37.1`), plus the
  pinned Charon/Aeneas translation tools and their Rust parser;
- Rust toolchain and dependencies actually linked into each binary (including
  `regex`, `md-5`, `snap`, `serde`/`toml`, `crossbeam-channel`, `ureq`,
  `clickhouse` client code);
- the Go oracles as reference definitions of the contract (their behavior is
  pinned empirically; a Lean proof about the model does not prove the upstream
  Go binary);
- OS processes/threads, scheduler, TCP/UDP sockets, filesystem durability,
  clock, and ClickHouse server behavior where a clause's proof assumes them.

Each refinement manifest entry lists the TCB assumptions it uses. Adding an
assumption requires review in the same PR as the theorem.

### 2.5 How the model relates to the Go oracle

The oracle defines the contract; the Lean model is written from the contract.
Proving that the model equals the Go oracle is outside Lean (upstream Go source
is not modeled). The existing parity and conformance suites remain the
empirical cross-check between model and oracle. A proof therefore establishes
"Rust refines the contract model"; "the contract model matches the pinned
oracle" remains backed by conformance/parity evidence and the contract review
process, and is stated as an assumption in the refinement manifest.

## 3. Clause inventory and current proof status

Authoritative clause-level status lives in each component's
`docs/proof-status.md`, validated by `scripts/proof_freshness.py`. Summary as
of 2026-12-17:

| Component | Contract | Clauses in table | Owned in-scope | Out of scope | Pure | Stateful | Lean model today | Status today |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| carbon-relay-rs | `docs/contract/drop-in.md` C1–C9 | 9 | 9 | 0 | 3 (C2, C3, C8) | 6 (C1, C4, C5, C6, C7, C9) | none | 6 Tested (proof pending), 3 Partial |
| go-carbon-rs | stack contract v0.1.0 (23 clauses) | 23 | 12 | 11 (API, VAL, FN) | 4 (TAG-01/02, CFG-01/02) | 8 (ING-01/02/03, TIME-01/02/03, STO-01/02) | 11 clauses model scope only; DROP-ING-03 has none | 12 Tested (proof pending) |
| graphite-api-rs | stack contract v0.1.0 (23 clauses) | 23 | 14 | 9 (ING, TIME-01/02, STO, CFG) | 14 (API, TIME-03, TAG, VAL, FN) | 0 | 12 clauses model scope only, mostly fixtures/examples; gaps listed in `docs/lean-proofs.md` | 9 Tested (proof pending), 5 Partial |

All three banners are **Partial slice** and VDC is **0.0%** (0 proven). No
clause table row is **Proven drop-in**, so each row's `Refinement` column is
`none` and its status is capped at **Tested (proof pending)** or **Partial**.

## 4. Phased plan

### Phase 0 — relabel and gate (done, 2026-12-17)

- README banners and matrices relabeled to the five-status vocabulary; all
  three component banners are **Partial slice**.
- ADR 0001 notes and contracts state that Lean proofs are model scope only.
- README proof-freshness gate (BRO-11) enforces matrix vocabulary, evidence,
  freshness, and rejects **Proven drop-in** without implementation refinement.
- BRO-14 wording sign-off accepted by the responsible user on 2026-12-17.
- Per-clause proof-status tables added and enforced; this ADR and plan record
  the definition, scope, decision, and cost.

### Phase 1 — toolchain and first pure refinement (target: first Proven clause)

- Pin Charon/Aeneas versions, add a translation job and generated-Lean check;
  define `proofs/lean/refinement-manifest.json` schema and gate validation
  (the gate already validates manifest entries for any **Proven drop-in** row).
- Generalize existing models where cheap, then land the first pure refinement
  proofs: graphite-api-rs `DROP-API-02` (grid) and `DROP-FN-01` (combine);
  go-carbon-rs `DROP-CFG-01/02` and `DROP-TAG-01` (ingest tag normalization);
  carbon-relay-rs `C2` validation.
- Validate estimates below against actual translation friction (regex,
  HashMap, floats, strings) before committing Phase 2 scope.

#### Phase 1 spike actuals (BRO-47, 2026-12-18)

The spike validated the chain end to end on one pure clause:

- **Toolchain pins.** `proofs/lean/refinement-toolchain.json` pins Lean
  `v4.37.1`, Aeneas `nightly-2026.12.18-ab0f217`
  (`ab0f2177190919e93e9ad19ede397c239ab229eb`), Charon `0.1.343`
  (`bea3fcc27f625ee05ffe2a1acd1d761e8d2f32b9`, bundled with that Aeneas
  release and matching its `charon-pin`), and Rust `nightly-2026-11-25` with
  `rustc-dev`, `llvm-tools`, `rust-src`. Aeneas at this pin targets Lean
  4.36.0; `proofs/lean/aeneas-lean-4.37.1.patch` updates its mathlib requirement
  to `v4.37.1` and fixes two removed Lean 4.37 API calls without changing
  translation semantics.
- **Translation friction observed.** Aeneas 2026.12.18 aborts with
  `Invalid inputs for binop` on `f64` arithmetic (`DROP-FN-01`), aborts on
  `str::find`/pattern internals and has an opaque `String` model
  (`DROP-TAG-01`), and `grid_from_points` uses `f64` and `BTreeMap`
  (`DROP-API-02`), leaving only narrowed sub-pieces. `DROP-CFG-02` translated
  cleanly after factoring a dependency-free `crates/config-policy` core; the
  only external declaration is `core::str PartialEq<str> for str`, modeled as
  structural equality of `Str = Slice U8` in `FunsExternal.lean` and listed as
  TCB.
- **First Proven clause.** `go-carbon-rs DROP-CFG-02` has general model
  `modelCheckWriteStrategy`, model theorems `model_accepted_iff` and
  `model_rejected_iff`, and `refines_DROP_CFG_02` in
  `proofs/lean/Refinement/ConfigPolicy.lean`, tied to Rust source hashes in
  `proofs/lean/refinement-manifest.json`. TCB assumptions (TOML/serde parsing,
  validation ordering, diagnostic formatting, Aeneas/Charon translation, the
  str-equality model, and the oracle's semantic authority) are listed in that
  manifest entry.
- **CI.** `proof-freshness.yml` adds a Charon/Aeneas translation-sync job and
  makes the Lean build materialize the pinned Aeneas backend with a cached
  mathlib `v4.37.1` olean cache. Measured in stack CI: the Lean proof job
  completed in 4m42s (Aeneas build 3m03s from the mathlib cache; 713 MB cache
  artifact saved), the translation-sync job took 28s, and the component
  translation-sync job took 33s; translation itself is about one second locally.
- **Effort vs. baseline.** Setup plus the first clause's proof landed in one
  working session: the Aeneas/Lean 4.37 compatibility patch (two API calls)
  and the mathlib dependency were the only unexpected setup friction; the
  pure-core factoring and proof were small. The 5–8 + 5–10 engineer-day
  baseline is conservative for a single trivial predicate clause; it remains
  reasonable for Phase 2 clauses that need general string, float, or
  state-machine models. Phase 2 estimates are unchanged, with the added CI
  cost of caching mathlib/Aeneas oleans (~500 MB compressed mathlib cache and
  ~4 min cold Aeneas build).

### Phase 2 — pure-core refinement across all components

- carbon-relay-rs: contract model for C2/C3/C8 (and pure cores of C1/C4/C9),
  translation with pinned dependencies in TCB; close C8 inert-field gap or
  exclude it before claiming C8.
- go-carbon-rs: general models for all owned clauses; pure refinement for
  TAG-01/02 and CFG-01/02; model and refine pickle decoding (`DROP-ING-03`);
  close fixture-only gaps.
- graphite-api-rs: generalize aliasByNode/alias, summarize, movingAverage
  xFilesFactor, general String tag canonicalization, `seriesByTag` selection,
  `divideSeries`/`minSeries`, canonical name theorems; refine all 14 pure
  clauses.
- Update clause tables and manifests; move rows to **Proven drop-in** only
  when every gate condition holds. VDC rises per proven+tested capability.

### Phase 3 — stateful refinement

- carbon-relay-rs: Table/Route/Destination/Connection/Spool state machines,
  C1 input framing/timeouts, C4 grafanaNet route behavior, C5 delivery/drop
  reasons, C6 spool crash/outage replay, C7 shutdown, C9 counters under an
  explicit scheduler model.
- go-carbon-rs: ingest listener + pipeline state machine, retention/future
  clipping, ClickHouse persistence/duplicate collapse, at-least-once/drop
  semantics with explicit I/O assumptions.
- graphite-api-rs: HTTP request lifecycle, ClickHouse query path, profile
  configuration, future clipping; confirm no owned stateful gap remains.

### Phase 4 — review and scorecard movement

- Re-review this ADR's assumptions and cost; update the VDC scorecard and stack
  Proof Wall index; only then can a component consider a **Released** banner.

## 5. Cost estimate (planning baseline)

Assumptions: one experienced Rust + Lean engineer familiar with the codebase;
estimates include modeling, proof writing, review, and CI integration but not
new feature work or oracle/contract renegotiation; ranges reflect toolchain
uncertainty (Charon/Aeneas coverage of the Rust subset, float/string/regex
modeling). Measured in engineer-days.

| Work item | Estimate (engineer-days) | Notes |
| --- | --- | --- |
| Setup: pin Charon/Aeneas, translation harness, refinement manifest schema + gate checks, CI caching | 5–8 | Shared across components; revisit pinning if toolchain lacks coverage |
| carbon-relay-rs pure core (C2, C3, pure cores of C1/C4/C8/C9) | 18–30 | No relay Lean model exists yet; includes contract model from scratch and dependency TCB (regex, ring hash) |
| carbon-relay-rs stateful (C1, C4, C5, C6, C7, C9) | 25–40 | Spool/outage/shutdown and concurrent counters dominate; requires scheduler/I/O TCB |
| go-carbon-rs pure (TAG-01/02, CFG-01/02, general models; pickle DROP-ING-03 model + decode) | 12–20 | Existing model covers 11 clauses at model scope; pickle has no model |
| go-carbon-rs stateful (ING-01/02, TIME-01/02/03, STO-01/02) | 16–28 | Ingest pipeline, ClickHouse `FINAL`/replacement and retention TCB |
| graphite-api-rs model generalization + pure refinement (14 clauses) | 20–32 | Close partial rows: aliasByNode, summarize, movingAverage xFilesFactor, general tag canonicalization, selection, `divideSeries`/`minSeries` |
| graphite-api-rs stateful/query path (HTTP, ClickHouse SQL, future clip boundaries, config) | 4–8 | Mostly TCB statement plus refinement of query shaping |
| CI: additional proof/translation/build time per PR | 5–10 min/push | Cached after setup; keep proof jobs under 20 min |
| **Total** | **100–166 engineer-days** | ~20–33 weeks for one engineer; with three engineers in parallel roughly 10–16 weeks wall clock |

First **Proven drop-in** clause is expected 5–10 engineer-days after setup
validation (graphite-api-rs `DROP-API-02`/`DROP-FN-01`, go-carbon-rs
`DROP-CFG-01/02`/`DROP-TAG-01`, or relay `C2`). Full in-contract Proven coverage
across all three components is a multi-month effort; the plan deliberately keeps
model-only and tested-only work honestly labelled until each refinement theorem
lands.

### Cost drivers and risks

- **Rust-to-Lean translation coverage.** Charon/Aeneas target a subset of Rust;
  `regex`, `HashMap`, floats, and complex string handling may not translate
  directly. Mitigation: factor small pure cores, state dependency interfaces as
  explicit TCB assumptions, and never hand-wave a clause to Proven. If a pure
  core cannot be factored, that clause remains Partial/Out of scope.
- **Model fidelity.** A general Lean model and a fixture-checked model can
  diverge; broadening models needs oracle/conformance review. Contract changes
  follow `docs/contract/drop-in.md` §9.
- **Concurrency.** Scheduler fairness, TCP, disk durability, and ClickHouse
  behavior are assumed; stateful proofs establish conditional safety/liveness,
  not a proof about real wall-clock interleavings.
- **Maintenance.** Refinement theorems tie to Rust source hashes; every
  behaviour change touching a proven clause must update the manifest and proof
  in the same PR (the gate fails otherwise). Budget steady-state maintenance.
- **Toolchain availability in CI.** Lean 4 builds already run; Charon/Aeneas
  needs a pinned build and cache; fallback is to keep model-only status while
  tooling is stabilized rather than weaken the bar.

## 6. How the gate enforces this

- `scripts/proof_freshness.py` validates every component's
  `docs/proof-status.md`: exact columns, all manifest-listed clauses present
  once, status vocabulary, requirement text, evidence references, and
  status-specific link rules.
- For any **Proven drop-in** clause row, the gate requires the component's
  `lean_proof_level == "implementation"`, `implementation_refinement == true`,
  a `refines_*` theorem referenced in the row that exists in the scanned Lean
  proof, and a matching `proofs/lean/refinement-manifest.json` entry whose
  `source_files` exist and match their recorded SHA-256 hashes.
- README compatibility-matrix rows and clause-table rows are cross-checked
  through the same component flags; the VDC scorecard movement rule requires
  both to show **Proven drop-in**.
- Local reproduction:

  ```bash
  python3 scripts/proof_freshness.py            # stack check
  make proof-check                              # same
  python3 scripts/proof_freshness.py --lean-only --require-lean-build
  # component mode (as run in component CI):
  python3 scripts/proof_freshness.py --stack-dir ../graphite-rs-stack \
    --component relay --component-dir relay=../carbon-relay-rs --offline
  ```
