# ADR 0002: Lean implementation refinement and the proof bar for "Proven drop-in"

- Status: Accepted
- Date: 2026-12-17
- Owner: Graphite Engineer (BRO-14)
- Related: `docs/contract/drop-in.md`, `docs/plan/lean-implementation-refinement.md`,
  `docs/proof-wall.json`, `scripts/proof_freshness.py`, component
  `docs/proof-status.md` tables, carbon-relay-rs issue #40, stack issue #5
- Sign-off: the BRO-14 wording sign-off card was accepted by the responsible
  user on 2026-12-17.

## Context

The Sunday proof bar requires a "drop-in" claim to be backed by the proof level
it needs. The stack has golden-signal conformance reports, Go-vs-Rust parity
tests, and model-level Lean 4 proofs in `proofs/lean` and
`graphite-api-rs/proofs/lean`. None of those is an implementation-refinement
proof: model-level theorems prove properties of a Lean model and fixtures, not
that the Rust binaries refine that model. Before BRO-14, component READMEs,
ADRs, and the drop-in contract still used "drop-in replacement", "proven", or
"released" wording that could be read as an implementation-level proof claim.

BRO-14 scope:

- inventory every contract clause and README row against the proof obligation
  it needs;
- define what implementation refinement means in Lean for this stack
  (model-to-code) and the proof plan and cost;
- close each proof or explicitly relabel the claim as partial/unproven; update
  contract change control and README matrices;
- record the decision and scope in an ADR;
- one proof-status table per component clause, checked by CI;
- no surface labelled "drop-in" without the matching proof level, with user
  sign-off on the wording.

Phase 0 (relabeling across the three component READMEs, ADRs, and contracts)
has landed, and BRO-11 added the README proof-freshness gate that rejects a
**Proven drop-in** row without an implementation-refinement proof. What was
still missing is the clause-level inventory, the definition of implementation
refinement and its plan/cost, an ADR recording the decision, and CI enforcement
of the per-clause tables.

## Decision

1. **Adopt the shared five-status vocabulary as the only proof-status
   vocabulary.** Every surface uses **Proven drop-in / Tested (proof pending) /
   Partial / Gap / Out of scope** (README Proof Wall standard, BRO-10). Each
   component banner is **Partial slice** while implementation refinement is
   unproved. **Released** is a proof claim, not a version tag, and is not used
   until every in-scope clause is **Proven drop-in**. No component may call
   itself a "proven drop-in replacement" on parity, conformance, or model-only
   Lean evidence.

2. **Define implementation refinement as a machine-checked Lean theorem linking
   the pinned Rust source to the clause model.** The definition, model-to-code
   method, trusted computing base (TCB), and what does not count are specified
   in `docs/plan/lean-implementation-refinement.md`. In brief:
   - a clause is **Proven drop-in** only when it has (a) a Lean 4 contract
     model stating the clause's normative behavior for its full domain, not
     only fixtures, (b) a machine-checked refinement theorem showing the
     Rust-derived Lean implementation satisfies that model under an explicit
     relation and TCB assumptions, with no `sorry`/`admit` and no unapproved
     axioms, (c) a machine-checkable refinement manifest entry tying the
     clause, theorem, and exact Rust source fingerprints together, and (d)
     passing behavioural evidence (parity/conformance) recorded in the README
     matrix and clause table;
   - model-only theorems, fixture examples, `native_decide` checks,
     parity/conformance tests, and ADR prose do not count as implementation
     refinement.

3. **One CI-checked proof-status table per component clause.** Each component
   owns `docs/proof-status.md`, a single table with columns
   `Clause | Requirement | Proof obligation | Lean model | Refinement | Evidence | Status`:
   - carbon-relay-rs: clauses C1–C9 of its drop-in contract;
   - go-carbon-rs: all 23 clauses of stack drop-in contract v0.1.0, with
     clauses owned by another component marked **Out of scope**;
   - graphite-api-rs: all 23 clauses of stack drop-in contract v0.1.0, with
     clauses owned by another component marked **Out of scope**.

   `scripts/proof_freshness.py` validates each table in the stack CI and in the
   component PR workflows: exact schema, complete clause coverage from
   `docs/proof-wall.json`, status vocabulary, evidence references, contract
   clause ids, and the no-false-proven rule. A **Proven drop-in** clause row
   fails unless the component manifest sets `lean_proof_level:
   "implementation"` and `implementation_refinement: true`, the refinement
   column cites a `refines_*` theorem present in the Lean proof manifest, and
   `proofs/lean/refinement-manifest.json` records that clause with its
   refinement theorem and current Rust source hashes.

4. **Scope and obligation classification.** Every in-contract clause is
   classified as either `refinement (pure)` (pure transformation: validation,
   matchers, routing/ring selection, tag canonicalization, config, function
   evaluation, grid shaping, serialization) or `refinement (stateful)`
   (listeners/framing, destinations, spool, shutdown, concurrent counters,
   ingest/storage pipeline, ClickHouse persistence). Pure clauses must reach
   pure-function refinement; stateful clauses must reach a Lean state-machine
   model plus refinement of the per-step transition function under an explicit
   scheduler/I/O TCB. Exclusions remain **Out of scope** and cite an ADR or
   contract §2/§6. No clause is silently omitted.

5. **Record the plan and cost as the planning baseline.**
   `docs/plan/lean-implementation-refinement.md` records the phased plan and
   rough cost estimates (engineer-days and CI minutes, with assumptions). The
   estimate is reviewed and revised after Phase 1 validates the Rust-to-Lean
   translation toolchain on the first pure functions; it is a planning
   baseline, not a commitment.

6. **Change control.**
   - Any change to a contract clause, its evidence, or its proof status updates
     the README matrix and the component's `docs/proof-status.md` in the same
     PR. The proof-freshness gate enforces the table and the behavior-drift
     rule enforces evidence updates.
   - Adding a **Proven drop-in** row requires the refinement manifest entry,
     the `refines_*` theorem, `lean_proof_level: "implementation"`,
     `implementation_refinement: true`, and passing behavioural evidence. A
     later change to the cited Rust source without updating the refinement
     manifest fails the gate.
   - Weakening or reclassifying an obligation (for example downgrading a
     stateful clause to a test-only claim, or excluding a clause) follows
     contract change control (`docs/contract/drop-in.md` §9), updates this ADR
     or a superseding ADR, and updates all three clause tables where
     applicable.
   - The VDC scorecard may count a capability as **Proven drop-in** only when
     its clause table row and README matrix row are both **Proven drop-in**.

## Consequences

- **Positive:** "Proven drop-in" now has a precise, machine-checked meaning;
  every contract clause has an owner-visible proof obligation and status; a
  stale or unsupported "drop-in" claim fails CI; the proof cost is explicit.
- **Negative:** the stack honestly reports 0.0% VDC and **Partial slice** banners
  until refinement proofs exist; the relay has no Lean model yet, and the
  cache/API models need generalization beyond fixtures before refinement work
  can complete; new CI checks add maintenance surface.
- **Neutral:** behavioural parity and conformance remain the executable
  cross-check for models and implementations; the oracle remains the reference
  for contract wording, and model-to-oracle equivalence remains empirical, not
  a Lean theorem about upstream Go code.

## Follow-ups

- carbon-relay-rs #40: build the relay contract model and pure-core refinement
  proofs (C1–C9).
- graphite-rs-stack #5: cross-repo tracking for implementation-refinement
  proofs; extend the proof manifest and Charon/Aeneas translation pipeline.
- Refresh the VDC scorecard and README Proof Wall index when the first clause
  reaches **Proven drop-in**; until then no score movement is possible.
