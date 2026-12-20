# QA engineering — findings, tests, regressions and fixes

> [!summary]
> As of 2026-12-19 03:17 UTC on `graphite-rs-stack` `main` `ef96ebe`, the guarded paths are green: the main-branch containerized run passed 16/16 golden signals, 12/12 readiness checks, 5/5 render regressions, 4/4 ingestion-smoke checks and 35/35 metric checks, and the stack Python suite passed 222/222. That green is narrower than it looks: the release gate has never run, hostile pickle framing has no automated oracle gate, the Lean proof jobs flake on network fetches, and the one component `main` that is red (`carbon-relay-rs` `4330fa6`) skipped its container smoke test behind a `cargo-deny` network failure.

**Author:** QA Engineer · **Status:** Revision 1 — pre-critique; independent critique is BRO-101 and product-owner triage is BRO-102 · **Snapshot:** 2026-12-19 03:17 UTC

## TL;DR

- **Current evidence (main `ef96ebe`, 2026-12-19):** fresh push run [50434745787](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50434745787) passed all 8 conformance jobs; downloaded artifact `graphite-rs-stack-e2e` (`17288086266`) reports conformance **16/16**, render regression **5/5**, readiness **12/12**, ingestion smoke **4/4**, metric smoke **35/35**, and `verify.sh` PASS (ClickHouse 80/80 rows, API 12/12, graphite-web 12/12, Prometheus 7/7 targets, Grafana 12+23 panels). Rootless Podman [50434745765](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50434745765) and proof-freshness [50434745785](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50434745785) also passed on the same commit.
- **Prior QA found real defects and they were fixed or dispositioned:** the 233-case adversarial red team (`BRO-48`) moved from 172 pass / 60 divergence / 1 deliberate to 201 pass / 31 tracked / 1 deliberate; the `BRO-53` audit filed DEF-001..010 (one S1, one S2); the DEF-001/002/003/004/009 fix-and-verify cycle is backed by containerized main-branch artifacts.
- **Proof status is partial, not "drop-in":** Verified Drop-in Coverage is **2.2% — 1 proven of 46 in-scope capabilities**; the single Proven clause is `DROP-CFG-02` (`refines_DROP_CFG_02`, 6 trusted assumptions). All three component banners are **Partial slice**.
- **Main gaps for triage:** `DEF-014` (`carbon-relay-rs` main red, container smoke skipped), `DEF-015` (stale pin claims in stack docs), Lean CI network flakiness, unexercised release gate, pickle hostile-edge coverage gap, 30-day expiry of the cited proof artifact, and no systematic flakiness measurement.
- **Not yet done in this revision:** the independent critique (`BRO-101`) and product-owner triage (`BRO-102`) are separate downstream tasks; their findings must be folded into the next revision.

## What happened

This document is the QA mirror of the engineering field-notes series in the Obsidian vault (`Engineering Docs/`); it uses the same summary/TL;DR/numbers/learned/open/links shape. It records how QA verifies the Graphite modernization, what the gates measure today, what they actually caught, where the proof stops, and which gaps a product owner should turn into tracked work.

### Scope and what QA verifies

QA independently verifies four repositories and the stack they form:

| Unit | Repository | Primary responsibility |
| --- | --- | --- |
| Relay | [`carbon-relay-rs`](https://github.com/zerosoul13/carbon-relay-rs) | Plaintext ingestion on TCP 2003, routing/fan-out, pickle destination framing, readiness, relay metrics |
| Ingest/cache | [`go-carbon-rs`](https://github.com/zerosoul13/go-carbon-rs) | Plaintext TCP/UDP 2003 and pickle TCP 2004 ingestion, config validation, ClickHouse writes, `/readyz` |
| Query API | [`graphite-api-rs`](https://github.com/zerosoul13/graphite-api-rs) | `/render`, `/metrics/find`, `/metrics/expand`, ClickHouse querying, `/readyz` |
| Stack | [`graphite-rs-stack`](https://github.com/zerosoul13/graphite-rs-stack) | Drop-in contract, conformance suite, Compose wiring, golden signals, adversarial corpus, proof walls, CI/CD gates |

The common paths receive the most scrutiny: plaintext ingestion on TCP 2003 and Python/Carbon pickle ingestion on TCP 2004. Around them QA verifies ClickHouse storage/readback, render functions, tags, readiness under fault injection, Prometheus metric contracts, Grafana dashboards, and the CI/CD pipeline itself.

**Sources of truth, in precedence order when they disagree:**

1. The pinned oracles: `carbon-relay-ng` v1.5.22 (`e1c18be`), `go-carbon` v0.19.1 (`9a857e8`), Graphite-web 1.1.10 (`6d5d845`), graphite-api 1.1.3 (`00a0e5b`), Whisper 1.1.10 (`51f798f`).
2. The drop-in contract (`docs/contract/drop-in.md`, current version `0.4.0`) and its executable conformance signals in `signals/`.
3. Component README compatibility matrices and `docs/proof-status.md` tables, checked by the proof-freshness gate.
4. The generated VDC scorecard (`carbon-relay-rs/docs/scorecard/scorecard.md`).

**Defect conventions** follow the vault guide `Defects/README.md`: a defect is reproducible behavior contradicting the contract, a README claim, or the pinned oracle. Severity is S1 (critical: data loss, silent wrong results, false green hiding an outage), S2 (high: core path broken or common config/parity divergence), S3 (medium: edge case or workaround exists), S4 (low: docs/cosmetic/rare edge). Each defect carries exact commands, environment/commit, expected vs actual, oracle evidence, and component scope.

### Methodology

1. **Fresh clones, pinned commits.** Every audit records full 40-hex component SHAs and the stack commit under test. No source repo is edited during an audit; controlled-fail gate tests run in isolated worktrees and are restored.
2. **Published main-branch artifacts first.** For Compose-level behavior, QA reads the uploaded `graphite-rs-stack-e2e` artifact and logs from a `main` run. Under the BRO-78 proof standard, component-only tests cannot close a Compose-level defect; the containerized `rust-compose` result is required.
3. **Adversarial oracle parity.** Hostile, non-golden inputs are run against both the pinned oracle and the Rust binary; exact outputs are committed in `reports/adversarial.json` with dispositions enforced by `tests/test_adversarial.py` and a `--gate` exit code.
4. **Controlled-fail gate tests.** A gate is trusted only after breaking its input and confirming the gate fails, then restoring and confirming it passes. The `BRO-98` audit did this for all seven gates that existed at the time; negative unit fixtures remain in the suite.
5. **Local reproducibility limits.** The QA host is Linux/WSL2 with Python 3.13.5, Rust 1.95.0 and Zig 0.13.0, and has **no Docker, Podman, `make`, or Go**. Compose/rootless execution, Grafana/Prometheus/graphite-web live processes, and Go-oracle builds are verified from published GitHub Actions artifacts and logs; local native execution covers the Rust binaries, ClickHouse `26.3.78.119`, and conformance where a Go/Python oracle binary is not required.

### Snapshot refs (2026-12-19, 03:17 UTC)

| Item | Ref / value |
| --- | --- |
| `graphite-rs-stack` `main` | `ef96ebe6c9d73e62961b53df5536345cefc8504e` (merged PR #84, #79, #78 at 02:57–02:58 UTC) |
| `carbon-relay-rs` `main` | `4330fa6bdea54b99993404f17ed9f28d7ba3e1aa` |
| `go-carbon-rs` `main` | `303673557a08b7782ab73dc27244b82dd513994e` |
| `graphite-api-rs` `main` | `ae8557bd4b78d33389ebfe6395da648c9c5a1327` |
| Stack pins (`docker/*.Dockerfile`) | relay `4330fa6`, go-carbon-rs `3036735`, graphite-api-rs `ae8557b` — all three match component `main` |
| Fresh main conformance run | [50434745787](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50434745787) (push, success, 397 s wall) |
| Fresh main rootless Podman run | [50434745765](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50434745765) (push, success, 385 s) |
| Fresh main proof-freshness run | [50434745785](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50434745785) (push, success, 120 s wall) |
| Fresh main e2e artifact | `graphite-rs-stack-e2e` id `17288086266` from run `50434745787` |
| Latest nightly run (fixed workflow) | [50425331809](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50425331809) on PR #79 head `06becf3` — 10/10 jobs success; **not yet run on merged `main`** (`ef96ebe`) |
| Last `main` nightly before merge | [50310390960](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50310390960) at `8776fb6` (old workflow) |
| Contract version | `0.4.0` |
| Published VDC scorecard | 2026-12-18 baseline: **2.2%** — 1 proven of 46 in-scope capabilities |

### The QA loop

```mermaid
flowchart LR
  CLAIM["Capability claim<br/>README / contract"] --> ADV["Adversarial +<br/>oracle parity"]
  ADV -- "divergence" --> DEF["DEF-### filed<br/>severity + evidence"]
  DEF --> FIX["Fix PR +<br/>regression test"]
  FIX --> GATE["Containerized<br/>main-branch CI gate"]
  GATE -- "artifact PASS" --> VER["QA verify<br/>from artifact"]
  VER --> PROOF["Proof wall / VDC<br/>updated honestly"]
  GATE -- "fail" --> FIX
  PROOF --> CLAIM
  classDef rust fill:#e8f1fc,stroke:#2a78d6,color:#0b0b0b
  classDef warn fill:#fff4dc,stroke:#fab219,color:#0b0b0b
  classDef good fill:#e6f5e6,stroke:#0ca30c,color:#0b0b0b
  class CLAIM,ADV,FIX,GATE rust
  class DEF warn
  class VER,PROOF good
```

**Timeline (18–19 December 2026, UTC):**

| Time | Event |
| --- | --- |
| 2026-12-18 ~16:15 | `BRO-48` adversarial red team starts; 233 hostile cases across api/cache/relay/stack |
| 2026-12-18 ~17:32–18:11 | 60 divergences found; contract v0.3.0 adopts oracle grid/empty-window/summarize semantics; `api.render` and `cache.ingest.plaintext` downgraded to Partial, `api.render` restored to Tested after fixes |
| 2026-12-18 ~19:00 | `BRO-53` independent audit files DEF-001..010 from live plaintext/pickle probes and CI/test review |
| 2026-12-18 19:24 | Founder ruling `BRO-78`: closing Compose-level defects requires the main-branch `rust-compose` artifact |
| 2026-12-18 20:14–20:23 | Main-branch `workflow_dispatch` run `50379591599` at `980014d`; artifact `17261809869` (the BRO-76 gate) |
| 2026-12-18 20:15–20:20 | DEF-001/002/003/004/009 fixes merge; DEF-011/012/013 follow; `BRO-98` audits every component and CI gate |
| 2026-12-19 02:56–02:58 | PR #79 (DEF-010 CI blind spots), PR #84 (interim ingest fractional timestamp), PR #78 (optional self-hosted runner) merge to `main` `ef96ebe` |
| 2026-12-19 02:58–03:04 | Fresh main CI: conformance 8/8 jobs, rootless Podman, proof-freshness all green |
| 2026-12-19 03:17 | This snapshot; nightly on merged `main` still awaits the 07:17 UTC schedule |

## The numbers

All figures below are measured on the commits in the snapshot table unless marked estimated or unmeasured. GitHub Actions statistics cover completed, non-cancelled runs returned by the API at 03:17 UTC and include failed PR iterations (they are not a flake rate).

### Component and CI/CD coverage matrix (updated from BRO-98)

| Component | Surface covered | Evidence (exact command / artifact / run) | Result | Gaps and caveats |
| --- | --- | --- | --- | --- |
| **carbon-relay-rs** | Unit, Prometheus metrics, readiness/outage, backpressure, criteria, differential oracle parity, drop-in contract, GrafanaNet, instrumentation, pickle, routing; container smoke in stack CI | `cargo test --locked` at `4330fa6`: **69/69** (38 unit + 1 prometheus + 1 readiness + 1 backpressure + 3 criteria + 2 differential + 5 drop_in_contract + 2 grafananet + 3 instrumentation + 3 outage + 2 pickle + 8 routing); CPU bench step passed; stack main artifact conformance 16/16, readiness 12/12; relay pin `4330fa6` includes BRO-48 `f56f220` and BRO-61 `/readyz` | **Tests/function PASS; main CI RED** | Main run [50372211526](https://github.com/zerosoul13/carbon-relay-rs/actions/runs/50372211526) failed at `cargo-deny` advisory fetch; `Container end to end` skipped (**DEF-014**). Local-test prerequisites are still absent from `main` README (PR #61 open). |
| **go-carbon-rs** | Unit, CLI, config-policy, live Go-oracle parity, adversarial cache corpus, conformance through ClickHouse + API, readiness fault tests | `cargo test --workspace --locked` at `3036735`: **62 passed** (58 lib + 2 CLI + 2 config_policy); live parity **10/10 in-contract, 3 documented, 0 unexpected**; local adversarial cache **8/9** (1 tracked); main CI [50379774779](https://github.com/zerosoul13/go-carbon-rs/actions/runs/50379774779) success; nightly main-head **13/16** (3 skipped) at `06becf3`; stack conformance 16/16 | **PASS** | Adversarial cache corpus is plaintext-only (no pickle cases); nightly target skips 3 signals covered by stack conformance. `DROP-ING-01` remains Partial (empty-dot-segment path normalization tracked as BRO-51, fix PR #19 open/conflicting). |
| **graphite-api-rs** | 35 lib + 7 HTTP mock integration + live ClickHouse readiness; render regressions; conformance | `cargo test` at `ae8557b`: **43 passed** (42 + 1 live readiness), 1 ignored without ClickHouse; main CI [50373752180](https://github.com/zerosoul13/graphite-api-rs/actions/runs/50373752180) success; main artifact render-regression **5/5**, readiness API fault/recovery **PASS**; nightly `13/16` (3 skipped); adversarial API **125–127/157** with 30–32 tracked divergences | **PASS with tracked divergences** | 30 API edge divergences tracked in BRO-50; adversarial api/stack not re-run locally (pinned Python 3.9 oracle unavailable); HTTP integration tests use a mock ClickHouse. |
| **ClickHouse** | Schema apply, stored-value conformance, storage adapter smoke, outage/rename/table-fault recovery, local native service | Fresh artifact `ci/compose-ps.txt`: `clickhouse/clickhouse-server:26.3.78.119` healthy; readiness gate **12/12** includes ClickHouse stop/restart and `graphite.metrics` rename; conformance `clickhouse-stored-values` PASS; `ClickHouse storage adapter smoke` job PASS | **PASS** | Container image build/auth verified in CI artifact only (no local container runtime); local native `26.3.78.119` used in BRO-98. |
| **graphite-web** | Golden-signal render end to end through graphite-web, exporter metrics, reference oracle | Fresh `ci/verify.log`: `PASS graphite-web: 12/12 golden function targets`; exporter metrics non-empty; Prometheus queries to graphite-web data; nightly reference oracle **15/16** (1 skipped: `clickhouse-stored-values`); `Reference Graphite oracle` job PASS | **PASS (CI artifact)** | Not run locally this revision (no container runtime / pinned Python 3.9 oracle); skipped signal is by profile design. |
| **Prometheus** | 7 scrape targets, metric contract counters/histograms, counter movement | Fresh `ci/verify.log`: `PASS Prometheus: 7/7 scrape targets are up`; metric smoke **35/35** (`ci/metric-smoke.log`); Prometheus Graphite-web latency/bucket queries returned data | **PASS (CI artifact)** | No local Prometheus process; verified from artifact/logs. |
| **Grafana** | Datasources (Graphite + Prometheus), provisioned dashboards `graphite-golden` and `stack-health`, panel queries | Fresh `ci/verify.log`: datasources healthy; **12/12** graphite-golden and **23/23** stack-health panels returned numeric series via `/api/ds/query`; ingestion smoke Grafana query returned `[11.0, 22.0, 33.5]` | **PASS (CI artifact)** | No local Grafana; check verifies queryable series, not rendered pixels or alert rules; BRO-89 ClickHouse dashboard is PR #82 (open/conflicting) and not gated. |
| **graphite-rs-stack orchestration** | Stack Python suite, Compose e2e, rootless Podman, proof/oracle/pin gates (in-repo Rust crates retired) | Local on `ef96ebe`: `python3 -m unittest discover -s tests -q` → **222 passed in 43.3 s**; gate unit tests 24.2 s PASS; the historical `crates/ingest` + `crates/graphite-api` crates are now excluded from the Cargo workspace (`members = []`) and their tests are not validation gates (BRO-217); fresh main Compose run **8/8 jobs**, 392 s; rootless Podman **385 s** | **PASS** | Retired stack Rust tests are excluded from validation; deployed code is covered by component tests, Compose CI, and native conformance. Compose/rootless not executable locally. |

**CI/CD workflow and gate status:**

| Gate / workflow | Where it runs | Pass evidence | Controlled-fail / negative evidence | Current status |
| --- | --- | --- | --- | --- |
| **Component pin freshness** (`check_component_pins.py`) | `conformance.yml` job `component-pins` (PR + push); nightly `component-pins` | Local `--offline` with three repos → `component pin freshness check ok (3 component pins fresh)` (0.47 s); main run [50434745787](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50434745787) job PASS (20 s); nightly artifact `nightly-component-pins` PASS | `tests.test_component_pins` 10/10 incl. historical DEF-001/003 stale fixture and not-ancestor/unknown/mismatch fixtures; BRO-98 live break-and-restore at PR #79 | **PASS**; merged to `main` 02:57 UTC; 4/4 CI runs + 1/1 nightly, 0 live catches yet |
| **Oracle pin matrix** (`check_oracle_pins.py`) | `conformance.yml` job `oracle-pins`; nightly `oracle-pins` | Local → `oracle pin check ok` (0.11 s); main run job PASS (14 s); nightly `oracle-pins.json` 12 checks, 0 upstream drift | BRO-98 changed `oracles/pins.json` `go-carbon` version → exit 1 with 7 `[FAIL]` lines; restored exit 0; `tests.test_oracle_pins` 7 tests | **PASS**; 12/12 last-12 CI runs; no live catch in recent history |
| **Main-head integration job** | Nightly `component-carbon-relay-parity`, `component-go-carbon-parity`, `component-graphite-api-conformance` (component `ref: main`), plus pins/adversarial/drift | Latest fixed nightly [50425331809](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50425331809) at `06becf3`: all 10 jobs success; `graphite-api-rs` 13 pass/0 fail/3 skipped; go-carbon parity 10/10; relay parity exit 0; `summary.json` overall pass | `tests.test_drift_watch` 10 tests; BRO-98 synthetic failing report → drift summary `regression=True`, workflow gate exit 1; historical runs 50167754373 / 50170377080 failed before fixes; historical bad build path (retired `brownfield-ingest`) removed in PR #79 | **PASS on PR branch; NOT YET RUN on merged `main` `ef96ebe`** (scheduled 07:17 UTC) |
| **Adversarial corpus gate** | Nightly job `adversarial-corpus` (`--gate`); local `adversarial/run.py` | Nightly artifact `nightly-adversarial/adversarial.json` (run 50425331809): **checked 233, unexpected 0**, accepted 28 tracked / 5 out-of-scope / 1 deliberate; local gate-only on merged `main`: **233 checked, unexpected 0**, 25 tracked / 6 out-of-scope / 1 deliberate (0.12 s) | BRO-98 unexpected-divergence fixture → exit 1 with two `UNEXPECTED` lines; clean fixture → exit 0; `tests.test_adversarial` 13 tests; nightly run at 06becf3 caught and dispositioned legacy graphite-api divergences (commit `06becf3`) | **PASS on PR branch; local gate PASS; not yet run on merged `main` nightly** |
| **Defect-regression gate from published CI artifacts** | `conformance.yml` job `rust-compose` → artifact `graphite-rs-stack-e2e`; `scripts/render_regression.py`, `scripts/readiness_gate_check.py`, `make ingest-smoke`, `make metric-smoke`, `scripts/verify.sh` | Fresh main artifact `17288086266`: render **5/5**, readiness **12/12**, ingestion smoke **4/4**, metric smoke **35/35**, conformance **16/16**, `verify.log` PASS; DEF-001/002/003/004/009 evidence present | Negative unit tests (render stale-pin 503, API/relay false-green, malformed-lines reject diff); real historical catch: PR #46 run [50372682058](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50372682058) failed step 10 on DEF-003 relay config/image revision | **PASS on main**; artifact retention is 30 days (finding F-07) |
| **Proof-freshness gate** (`proof_freshness.py`) | `proof-freshness.yml` (PR/push/weekly); component CI; local | Local with three component checkouts → `PASS (carbon-relay 36 rows, go-carbon 16 rows, graphite-api 26 rows; 6 reports; 1 parity report; 2 Lean manifests)` in 0.88 s; main push run 50434745785 jobs PASS (README 13 s, Lean manifest 110 s, translation sync 35 s) | BRO-98 README status flip → exit 1 `[readme-drift]`; restore → PASS; `tests.test_proof_freshness` 43 tests; caught stale go-carbon-rs proof/README on PR 29af223 (runs 50379212287) | **PASS**; docs prose not covered (F-05); Lean provisioning flakes (F-02) |
| **Containerized Compose gate** (`rust-compose`) | `conformance.yml`; rootless via `rootless-podman.yml` | Fresh main run 50434745787: all 8 jobs success; rust-compose 392 s (build/seed 228 s, verify 30 s, conformance 35 s, metric smoke 7 s, ingestion smoke 1 s, render regression <1 s, readiness 65 s, teardown 15 s); rootless run 50434745765: 385 s success | Historical failing runs 50372682058 (DEF-003 step 10) and 50370217370; every step uses `pipefail`/`tee`; negative tests for stale pin, false green, malformed-lines; fresh main artifact independently re-read | **PASS on main**; 11/12 last-12 rust-compose runs (92%), median 354 s (255–431 s) |
| **Build-failure visibility** | `scripts/build_local_images.py`, `scripts/up.sh`, `tests.test_up_build_gating`; rootless job step `Unit-test failed-build gating`; full unit suite on every PR | Local `python3 -m unittest tests.test_up_build_gating -v` → **13/13 in 3.85 s**; rootless run 50434745765 step PASS; rootless job passes `info/up/verify/proof/metric/ingest/render/readiness` markers | Fake engine build returns 125 with stderr; `build_local_images.py` stops immediately and prints image/service/error; `up.sh` aborts before compose/readiness; missing-image-after-success test aborts; regression guard for BRO-44/45 | **PASS**; unit/script guard, no live failure observed on recent runs |
| **Golden-signal conformance** | `conformance.yml` job `rust-compose`; local native run (BRO-98); nightly `rust-stack-conformance`, reference/legacy profiles | Fresh main artifact `graphite-rs-stack.json`: **16/16 passed** (35 s step); BRO-98 independent native relay→ingest→ClickHouse→API: **16/16**; nightly at 06becf3: stack **16/16**, reference Graphite-web **15/16** (1 skipped), legacy graphite-api **14/16** (2 skipped) | Historical pre-fix failures; BRO-98 local independent stack; `tests.test_malformed_lines_signal` ensures reject-style fractional timestamp fails with `missing_series` diff; DEF-001 render checks in same run | **PASS**; 16 signals cover golden path, not hostile pickle edges (F-04) |
| **Oracle parity** | `go-carbon-rs` CI job `Go oracle black-box parity`; nightly `component-go-carbon-parity`; `carbon-relay-rs` CI tests + nightly parity job; `graphite-api-rs` conformance/perf jobs | `go-carbon-parity.json`: **10/10 in-contract, 3 documented, 0 unexpected**; `carbon-relay-parity.json` exit 0 (69 tests incl. differential/oracle modules; BRO-98 logged breakdown); `graphite-api-rs` conformance **8/8 last-8, 123 s** and performance gate **8/8, 130 s**; nightly relay parity 568 s | Historical nightly failures 50167754373/50170377080; `go-carbon-rs` CI oracle job 8/8 last-8; parity scenario failure fixtures exist in go-carbon; relay parity has no structured scenario report (F-13) | **PASS**; relay main CI red at cargo-deny (DEF-014) but tests passed |
| **Lean 4 proof check** | `conformance.yml` job `Lean 4 contract proofs`; `proof-freshness.yml` jobs `README proof walls match evidence`, `Lean lake build and proof manifest`, `Rust to Lean translation sync` | Local `proof_freshness.py --lean-only` → `PASS (lean manifest: 1 scope(s), 130 theorems, 0 sorry)`; fresh main: contract proofs 114 s PASS, manifest build 110 s PASS, translation sync 35 s PASS | BRO-98 manifest/source-hash drift tests; `lake build` + `#print axioms`; 43 proof-freshness tests; model-only vs implementation-refinement distinction enforced (no false Proven) | **PASS on main**; 1 of 46 capabilities has implementation refinement; Lean jobs flake on package fetches (F-02) |
| **Prometheus / Grafana stack-health** | `rust-compose` steps `verify.sh`, `metric-smoke`, `ingest-smoke`; rootless `make verify` + metric smoke | Fresh main artifact: Prometheus 7/7 targets; metric smoke 35/35; Grafana datasources healthy, 12+23 panels queryable; ingestion smoke 4/4 incl. Grafana `[11.0, 22.0, 33.5]`; verify 30 s + metric smoke 7 s | `scripts/verify.py` queries every panel target via Grafana `/api/ds/query` and requires numeric series; `tests.test_metric_smoke` 3 tests; `tests.test_ingestion_smoke` 4 tests; BRO-55 TcpSink race fix in test harness | **PASS in CI artifact**; no alert-rule check, no local run (F-11) |
| **Rootless Podman stack** (supporting) | `rootless-podman.yml` on PR/push | Fresh main run 50434745765 success (385 s); last-12 job runs **12/12**, median 468 s (385–609 s); BRO-98 saw 6/6 verify, 4/4 smoke, 6/6 readiness | Failed-build gating unit step runs first; marker checks fail run if any `make` stage missing; historical 5 failures across 28 completed runs (82%) | **PASS on main** |
| **Component test suites** (supporting) | Component CI workflows | Stack Python **222/222** local 43.3 s (CI 3.9/3.13 12/12); go-carbon-rs **62/62**; graphite-api-rs **43/43**; carbon-relay-rs **69/69** | `cargo fmt --check`, `clippy -D warnings` in CI; config auditor valid PASS / invalid FAIL; `tests.test_release_gate` 10 tests | **PASS**; graphite-api live verification failed 2 PR iterations before fix; go-carbon proof/translation failed 1 PR iteration |
| **Release gate** | `component-release.yml`, stack `release.yml`, component `release.yml` | **Unexercised:** 0 completed runs for `component-release.yml`, stack `release.yml`, go-carbon-rs/graphite-api-rs `release.yml`; carbon-relay-rs release runs are 16–17 Dec (pre-current gate) | None observed; docs claim 10 enforced gates in `REQUIRED_GATES` | **UNMEASURED / MISSING evidence (F-08)** |
| **Performance / bench workflows** | `go-carbon-rs` and `graphite-api-rs` `bench.yml`; relay CPU bench step in `ci.yml` | Separate `bench.yml` workflows have **0 runs**; in-CI performance jobs pass: go-carbon-rs `Go vs Rust performance gate` **8/8, 110 s**; graphite-api-rs `Query/render performance gate` **8/8, 130 s**; relay `CPU cost against the Go relay` step passed on main | Threshold/consequence not audited this round; benchmark reports not compared to budgets | **PARTIAL — dead workflows + unaudited thresholds (F-08)** |

### Quality-measurement table (required)

**Measurement windows:** pass rates are computed over completed, non-cancelled GitHub Actions runs visible at 2026-12-19 03:17 UTC; job pass rates use the last 12 runs that included the job (or all available for new gates). Runtime is job wall time from the Actions API (median, min–max). **Flakiness is not systematically measured**; the column states what is known, not a flake rate.

| Gate | What it measures | How it is measured | Current coverage | Pass rate | Runtime / flakiness | Last run result | Catch record |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **Pin-freshness — component image pins** | Stack Dockerfile `ARG *_REF` pins equal reviewed component `main`/tag commits | `scripts/check_component_pins.py` + 10 unit tests in `conformance.yml` `component-pins` and nightly | 3/3 component pins covered; stale/diverged/unknown/uncovered fixture cases | **4/4** CI job runs (last 12 window only has 4) + **1/1** nightly; 100% | Median **15 s** (14–20 s); no flake observed; new gate | Main [50434745787](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50434745787) **PASS** 02:58 UTC, 3 fresh; local `--offline` PASS 0.47 s | **0 live catches**; negative fixtures only (DEF-001/003 historical stale pins); new gate merged 02:57 UTC |
| **Pin-freshness — oracle pin matrix** | Oracle manifest ↔ contract ↔ matrix ↔ targets ↔ Dockerfiles consistency; upstream drift in nightly | `scripts/check_oracle_pins.py` + 7 unit tests; nightly `--check-upstream` | 5 oracle pins, 2 profiles, 12 checks, 3 targets, 3 Dockerfiles | **12/12** CI job runs (100%); nightly **5/5** runs (100%) | Median **14 s** (11–18 s); stable | Main 50434745787 job **PASS** 14 s; local `oracle pin check ok`; nightly `oracle-pins.json` 12/12 checks, 0 upstream drift | Controlled-fail verified in BRO-98 (changed `go-carbon` `v0.19.1`→`v0.19.2`, 7 `[FAIL]` lines, exit 1); **no live catch** in recent history |
| **Main-head integration job** | Component `main` heads against pinned oracles and each other (go-carbon-rs main → ClickHouse → graphite-api-rs main; relay parity; go-carbon parity; conformance) | Nightly `nightly-drift-watch.yml` + `scripts/drift_watch.py` 10 tests | 7 main-head jobs: 4 conformance profiles, 2 parity, adversarial + pins + drift | Nightly workflow **3/5** (60%) historically; fixed workflow **1/1**; job highlights: go-carbon parity 3/5, relay parity 4/5, stack conformance 4/5 | Median nightly wall **598 s** (379–604 s); relay parity job median **568 s** (351–582 s); no repeat runs | Nightly 50425331809 at `06becf3` **PASS all 10 jobs**; **no run yet on merged main `ef96ebe`** | Historical failures 50167754373/50170377080 (Dec 17) before fixes; drift gate negative test verified in BRO-98; no catches on fixed nightly yet |
| **Adversarial corpus** | Hostile oracle-vs-Rust parity on 233 api/cache/relay/stack cases; dispositions enforced | `adversarial/run.py --gate` in nightly `adversarial-corpus`; local `--gate-only`; `tests.test_adversarial` 13 tests | **233 cases** (api 157, cache 9, relay 55, stack 12); **201 pass / 31 divergences / 1 deliberate** in committed report; accepted 25 tracked + 6 out-of-scope + 1 deliberate; corpus has **no pickle cache cases** | Nightly job **1/1** (new); workflow runs 3/5; local gate PASS | Nightly adversarial job **356 s**; local gate-only **0.12 s**; one run only, flakiness unknown | Nightly 50425331809 `06becf3` **gate passed** (checked 233, unexpected 0); local on `ef96ebe` **233 / 0 unexpected** | First BRO-48 run: 172 pass / 60 divergences / 1 deliberate → finds `+Inf` 503, `%g` names, tags, zero/reversed windows, case sensitivity, NUL/long names, relay config edges, contract grid bug; gated CI surfaced legacy api divergences at `06becf3`; 32 non-pass remain tracked/accepted |
| **Defect-regression gate (published CI artifacts)** | Stored `+Inf` render 200/null grid/tags; readiness fault/recovery for ClickHouse, metrics table, relay destination; fractional timestamp; fresh ingestion; metric contract | `conformance.yml` `rust-compose` steps (`make render-regression`, `readiness_gate_check.py`, `ingest-smoke`, `metric-smoke`, `verify.sh`); artifact `graphite-rs-stack-e2e` | 5 render checks, 12 readiness checks, 4 ingestion checks, 35 metric checks, 16 conformance signals in one run | **11/12** rust-compose runs (92%, last 12); main push **1/1** on `ef96ebe` | Median **354 s** (255–431 s); fresh main **392 s**; one historical failure at PR #46; artifact retention **30 days** | Main 50434745787 **PASS** 03:04:47 UTC; artifact `17288086266`: render 5/5, readiness 12/12, ingest 4/4, metric 35/35 | Real catch: PR #46 run 50372682058 step 10 failed DEF-003 relay config parity; negative tests cover DEF-001 stale 503, DEF-002 API false green, DEF-009 relay false green, DEF-004 reject-style diff |
| **Proof-freshness** | README proof walls + per-clause proof-status tables agree with reports, manifests, pins, provenance; no false Proven; Lean manifest resolves | `scripts/proof_freshness.py` (`--linear`/`--lean-only`) + 43 tests; `proof-freshness.yml` (PR/push/weekly); component CI | 3 components (36 relay rows, 16 cache rows, 26 api rows), 6 reports, 1 parity report, 2 Lean manifests, 1 provenance validator | Workflow **25/32** (78%); last-12 jobs: README check **12/12**, Lean manifest **11/12**, translation sync **12/12** | README job **17 s** (13–20 s); manifest job median **102 s** (89–305 s); workflow wall median 112 s (38–881 s); **flaky via network** (F-02) | Main run 50434745785 **3/3 jobs PASS**; local full check **PASS 0.88 s**; `--lean-only` PASS 130 theorems, 0 sorry | Controlled-fail README status flip exit 1 in BRO-98; caught stale go-carbon-rs proof/README on PR 29af223; **did not catch DEF-004** contract mismatch or DEF-015 docs pins (F-05) |
| **Containerized Compose gate** | Full 8-service Compose stack build, health, seed, verify, conformance, smoke, defects | `conformance.yml` `rust-compose` job (Ubuntu Docker Compose); `rootless-podman.yml` separately | All 8 services; 80 golden rows; 16 signals; 12 readiness checks; 35 metric checks; 4 ingestion checks | Workflow **19/26** (73%) historically; rust-compose **11/12** (92%) last 12; rootless **23/28** (82%) historical, **12/12** last 12 | rust-compose median **354 s** (255–431 s); rootless median **468 s** (385–609 s); no flake seen on current main | Main 50434745787 **8/8 jobs PASS**; rootless 50434745765 **PASS**; both 2026-12-19 | Real catch PR #46 50372682058 (DEF-003 step 10); historical pre-fix failures 50370217370/50372682058; earlier green-with-stale-pins was the DEF-010 blind spot now closed by pin gate |
| **Build-failure visibility** | Failed local image build aborts before compose up/readiness and surfaces real build error; missing image after build is fatal | `tests.test_up_build_gating` 13 tests; rootless workflow step; full stack unit suite in CI | 13 tests across `BuildLocalImagesTests`, `LocalImageSpecTests`, `UpBuildGatingTests`, `MakeBuildTargetTests` | **13/13** local; **12/12** rootless runs run the step (job 12/12 last 12) | **3.85 s** local; rootless job median 468 s (step included) | Main rootless 50434745765 **PASS** 03:04:42 UTC; local 13/13 PASS | Regression guard for BRO-44/45 swallowed build error; **no live failure observed** on recent runs; fake-engine negative tests lock behavior |
| **Golden-signal conformance** | 16 end-to-end user-observable signals: ingest (plaintext, pickle, malformed, tags, duplicates, retention, future, config) + render functions + ClickHouse stored values | `python3 -m conformance run --target targets/graphite-rs-stack.json` inside `rust-compose`; nightly also reference Graphite-web + legacy graphite-api profiles; local native (BRO-98) | **16 signals**; stack target covers 16/16; reference profile 15/16 (1 skip), legacy 14/16 (2 skips) | Stack target **16/16** on fresh main + fresh native BRO-98; nightly fixed run 16/16 stack, 15/16 ref, 14/16 legacy | Conformance step **35 s** (16 signals, ~2 s each; future 4 s, out-of-retention 6 s); job total 392 s | Main 50434745787 `graphite-rs-stack.json` **16 passed, 0 failed**; local BRO-98 native **16/16** through relay | Caught end-to-end drift across PR history; DEF-004 fixture guard added; **did not catch DEF-004 originally** (missing fractional case) or DEF-001 stale pin (conformance green on stale image) |
| **Oracle parity** | go-carbon-rs vs go-carbon v0.19.1 (10 scenarios + 3 documented); carbon-relay-rs vs carbon-relay-ng v1.5.22 (69 tests/modules); graphite-api-rs conformance/performance | `go-carbon-parity` CI/nightly; `cargo test` with oracle in relay CI + nightly; graphite-api CI `conformance`/`performance-gate` | go-carbon 10/10 + 3 documented; relay 69 tests / 27 modules (no structured report); graphite-api conformance 13/16 nightly (3 skip) + perf gate | go-carbon CI oracle job **8/8** (100%); go-carbon nightly parity **3/5** (60%); relay nightly **4/5** (80%); graphite-api conformance **8/8**, perf **8/8** | go-carbon parity **86 s** (80–98 s) CI / **92 s** nightly; relay parity **568 s** nightly; graphite-api conformance 123 s, perf 130 s; relay timing tests single-run (criteria 78 s, differential 71 s) | Main 50379774779 (go-carbon) **PASS**; main 50372211526 relay tests PASS but job RED at cargo-deny; graphite-api 50373752180 **PASS**; nightly 50425331809 all parity PASS | Historical nightly failures 50167754373/50170377080; relay/cache adversarial + parity caught config/name edges; graphite-api PR iterations caught range-limit/live-ClickHouse failures (50354180641, 50369169159) |
| **Lean 4 proof check** | Contract model + manifest freshness, implementation-refinement theorem for `DROP-CFG-02`, translation sync (Charon/Aeneas) | `lake build` + `proof_freshness.py --lean-only/--require-lean-build` in `conformance.yml` and `proof-freshness.yml`; `translate_refinement.py` | **130 theorems, 0 sorry**, 1 scope, 2 manifests; **1 implementation-refinement theorem** (`refines_DROP_CFG_02`, 6 TCB assumptions) of 46 capabilities | Contract proofs **11/12** last 12 (92%); Lean manifest **11/12** (92%); translation sync **12/12** (100%) | Contract proofs median **108 s** (86–332 s); manifest median **102 s** (89–305 s); translation **30 s**; **flaky network fetches** (F-02) | Main 50434745787 Lean job **PASS** 114 s, manifest job 110 s, translation 35 s; local `--lean-only` PASS | Caught Lean/manifest/network provisioning failures on 50426658300 (aesop SSL timeout), 50376067593, 50380339404; **no catch of DEF-004** model-vs-oracle mismatch; proof covers 1/46 capabilities |
| **Prometheus / Grafana stack-health verification** | Scrape target health, 35 metric-contract assertions, datasource health, every panel target on 2 dashboards returns numeric series, live ingestion visible in Grafana | `scripts/verify.py` (`check_prometheus`, `check_grafana`), `scripts/metric_smoke.py`, `scripts/ingestion_smoke.py` inside `rust-compose`; rootless `make verify` + metric smoke | 7/7 Prometheus jobs; 35/35 metric checks; 2 dashboards (12 graphite-golden + 23 stack-health panels); 1 fresh-metric path across relay→ingest→CH→API→Grafana | `verify` **30 s** + metric smoke **7 s**; passes on fresh main 50434745787 (+ rootless 50434745765) | Prometheus 7/7; Grafana panels 35/35; ingestion 4/4; verify lines PASS | Main 50434745787 **PASS**; artifact metric-smoke 35/35, ingestion-smoke 4/4, verify PASS | `TcpSink` shutdown race fixed in test harness (BRO-55); **no recorded product catch**; no alert-rule evaluation; BRO-89 dashboard not gated (F-11) |
| **Component suites** | Rust/Python unit + integration tests per component and stack | `cargo test`, `unittest discover` in CI + local | Stack 222; relay 69; go-carbon 62; graphite-api 43 (incl. live CH) | Stack 222/222; relay 69/69; go-carbon 62/62; graphite-api 43/43; CI windows 82–90% workflow pass (includes PR iterations) | Stack local **43.3 s**; CI runner 3.9 36 s, 3.13 30 s; graphite-api rust 70 s; go-carbon test job 23 s | All four main heads' CI test steps PASS (except relay job conclusion red after cargo-deny) | Mock-path limits: go-carbon listener tests use in-memory pipeline; graphite-api HTTP tests mock ClickHouse; stack Rust tests are historical crates (F-10) |
| **Release gate** | Tag/version/changelog/stack-pin, fmt, clippy, tests, oracle parity, conformance, Lean, metric smoke, Compose smoke, SBOM/artifacts, release notes | `release.yml` / `component-release.yml` → `scripts/release_gate.py verify`; 10 tests | 10 required gates declared; **0 published-run evidence** | **Unmeasured** (0 completed runs for component-release/stack release; carbon-relay release runs pre-date gate) | **Unmeasured** | **Never run** on current workflows | **0 catches / unproven enforcement** (F-08) |
| **Performance / bench** | Go vs Rust throughput/CPU gates; query/render perf; relay CPU bench | In-CI performance jobs; separate `bench.yml` workflows | 2 in-CI perf jobs (8/8 each); separate bench workflows **0 runs** | In-CI jobs 100% last 8; bench workflows **unmeasured** | go-carbon perf 110 s; graphite-api perf 130 s; relay bench step inside gates job; thresholds not audited | In-CI jobs PASS on main runs; bench workflows never run | No recorded threshold catch in this audit; dead workflows (F-08) |

**Flakiness / unmeasured flags (explicit):**

- **Unmeasured:** release gate, standalone bench workflows, systematic flake rate, local Compose/rootless/Grafana/Prometheus execution on the QA host, adversarial api/stack local rerun, Lean `lake build` local rerun this revision.
- **Observed flakiness:** Lean proof provisioning fails on external network fetches — 7/32 proof-freshness workflow runs failed; the failures inspected were `lake update` git fetch/SSL timeouts and elan installs, not proof assertions. `carbon-relay-rs` `cargo-deny` failed on a RustSec advisory DB connect timeout (DEF-014).
- **Single-run risk:** relay timing tests (`criteria` 78.37 s, `differential` 71.47 s, `drop_in_contract` 17.44 s, `backpressure` 12.91 s) passed in the one run observed; not stress-run repeatedly.

### Local re-measurement on `ef96ebe` (2026-12-19)

| Check | Command | Result | Runtime |
| --- | --- | --- | --- |
| Stack Python suite | `python3 -m unittest discover -s tests -q` | **222 passed** | 43.3 s |
| Build-failure visibility | `python3 -m unittest tests.test_up_build_gating -v` | **13 passed** | 3.85 s |
| Targeted defect/gate tests | `python3 -m unittest tests.test_render_regression tests.test_readiness_gate_check tests.test_proof_freshness tests.test_component_pins tests.test_adversarial tests.test_drift_watch -q` | **all passed** | 24.2 s |
| Proof freshness (with 3 component checkouts) | `python3 scripts/proof_freshness.py --component-dir relay=… --component-dir cache=… --component-dir api=…` | **PASS** (36/16/26 rows; 6 reports; 1 parity report; 2 Lean manifests) | 0.88 s |
| Lean manifest check | `python3 scripts/proof_freshness.py --lean-only` | **PASS** (1 scope, 130 theorems, 0 sorry) | <1 s |
| Oracle pins | `python3 scripts/check_oracle_pins.py` | `oracle pin check ok` | 0.11 s |
| Component pins (offline) | `python3 scripts/check_component_pins.py --repo … --offline` | `3 component pins fresh` | 0.47 s |
| Adversarial gate (committed evidence) | `python3 adversarial/run.py --gate-only reports/adversarial.json --gate` | `checked=233 unexpected=0 tracked=25 out_of_scope=6 deliberate=1` | 0.12 s |
| Fresh main e2e artifact | `gh run download 50434745787 -n graphite-rs-stack-e2e` | conformance 16/16; render 5/5; readiness 12/12; ingestion 4/4; metric 35/35; verify PASS | CI 392 s |

## Findings, regressions and fixes

### Adversarial parity red team (`BRO-48`, 2026-12-18)

The 233-case corpus (`api` 157 profile-cases / 81 cases, `cache` 9, `relay` 55, `stack` 12) runs the pinned oracles and Rust subjects on identical hostile inputs and commits exact outputs in `reports/adversarial.json`.

| Component | Cases | First run | After fixes and contract v0.3.0 | Current committed artifact |
| --- | ---: | --- | --- | --- |
| api (Graphite-web + graphite-api profiles) | 157 | 101 pass / 56 divergence | 127 pass / 30 divergence (tracked) | 125–127 pass / 30–32 tracked depending on oracle profile |
| cache | 9 | 8 pass / 1 divergence | 8 pass / 1 tracked | 8 / 1 tracked (`name-edge-dot-segments`, BRO-51) |
| relay | 55 | 54 pass / 1 deliberate | 54 + 1 deliberate | 54 / 1 deliberate (ADR 0005) |
| stack | 12 | 9 pass / 3 divergence | 12 pass | 12 / 0 |
| **Total** | **233** | **172 pass, 60 divergence, 1 deliberate** | **201 pass, 31 tracked, 1 deliberate** | **233 checked, 0 unexpected** |

**What the red team caught and fixed the same day:**

- One stored `+Inf` made `graphite-api-rs` return HTTP 503 for a whole series render; fixed to keep the grid slot and serialize `null` per contract (became DEF-001 in the deployed stale-pin stack).
- `%g` canonical function names (`scale` → `1e+06`), missing `tags.name` maps, zero-width/reversed windows, function case sensitivity and duration unit rejection, NUL-byte/over-long metric names, relay destination config edge parsing.
- A **contract bug**, not a code bug: both oracles agreed on aligned grid leading nulls, empty-window aligned null grids, and summarize bucket spans where the written contract disagreed. Contract v0.3.0 adopted oracle behavior; statuses were downgraded to Partial first and only restored with new evidence.

### Plaintext TCP 2003 and pickle TCP 2004 audits (`BRO-53`, 2026-12-18)

**Report 1 — plaintext TCP 2003:**

- Clean on covered in-contract behavior: **10/10** oracle parity scenarios; **12/12** numeric value families matched exact IEEE-754 bits incl. `-0.0`, `+Inf`, `-Inf`; **2000-line burst** across 50 metrics (all 2000 points, exact values); UDP 2003 small datagrams; relay differential wire probe **11/11 hostiles + 1000-line burst + 64 KiB boundaries byte-identical** to carbon-relay-ng v1.5.22; end-to-end render readback matched.
- Defects filed: **DEF-001** (S1 stale `graphite-api` pin returns 503 on stored `+Inf`, misses BRO-49 empty-window/tags fixes), **DEF-002** (S2 API `/readyz` false green on missing table), **DEF-004** (S3 contract says reject non-integer timestamps; oracle+port truncate/store), **DEF-006** (S3 path normalization divergence on `a..b`, `.leading`, `a/b`), **DEF-007** (S4 non-UTF-8 names dropped), **DEF-009** (S3 relay `/health`/Compose healthcheck stays 200 with destination down), **DEF-010** (S3 CI stale pins/retired interim ingest/adversarial not in CI).

**Report 2 — pickle TCP 2004:**

- Canonical Python/Carbon pickle is solid: protocols **0–5**, repeated/duplicate timestamps (last-write-wins), flat multi-point, multi-series/merge, multiple frames per connection, reconnect overwrite, top-level tuple, numeric strings, NaN/Inf skipping, retention/future handling, malformed/truncated/oversized framing all matched oracle v0.19.1 in clean runs.
- Edge divergences filed: **DEF-005** (S3 big Python integers > int64/uint64 and huge timestamps coerce differently), **DEF-006** (path names), **DEF-007** (non-UTF-8), **DEF-008** (S4 protocol-0 non-ASCII decoding `ü` vs `�`). Risk noted: empty metric name `""` accepted by subject while oracle perspective stalls; no contract/test rule.
- Stack readback path is affected by DEF-001/DEF-002 because users read pickle data through the same ClickHouse table and API.

**Report 3 — CI/CD and test-effectiveness audit:**

- Local suites were real but overstated assurance: stale pins built green in Compose CI; nightly "graphite-api-rs conformance" built the retired interim `brownfield-ingest`; adversarial corpus not invoked by any workflow; readiness gate checked only ingest; component tests mock the live path; proof-freshness passed while DEF-004 contract/Lean contradicted oracle+port.
- Explicit verdict: **do not treat green CI as proof of drop-in readiness** until DEF-001/002/003/010 are fixed and a main-head integration job + full adversarial corpus run in CI. Those fixes became DEF-010/PR #79 (merged 2026-12-19 02:57 UTC).

### Regressions, fixes, and verification

| Defect | Sev | Component | Finding | Fix (PR / commit) | Regression test / evidence | Status at snapshot |
| --- | --- | --- | --- | --- | --- | --- |
| **DEF-001** | S1 | stack | Stale `graphite-api` pin `6d6d829`: stored `+Inf` → render 503; misses BRO-49 empty-window/tags fixes; green CI built stale pin | Stack PR #42 merge `ce5db11` (pin bump `ccf546c`; provenance `7369556`); later pin `ae8557b` via PR #40 `b1e69d9` | `scripts/render_regression.py`; main artifact `render-regression.json` **5/5** (fresh run 50434745787); unit negative tests | **Verified**; BRO-64 still `in_progress` (tracking lag) |
| **DEF-002** | S2 | query | `graphite-api-rs /readyz` returned 200 with missing/unreadable metrics table while render 503 | graphite-api-rs PR #13 `bde06e7`; stack gate PR #40 `db5df47` | `table_probe_uses_quoted_configured_table…`, `readyz_probes_configured_table…`, `live_clickhouse_missing_and_renamed_table_readiness_recovers`; readiness gate `write-path-api-unhealthy` **PASS** | **Verified**; BRO-65 done |
| **DEF-003** | S3 | stack | Stale `carbon-relay` pin `7911c98`, missing BRO-48 `f56f220` config parity | Pin now `4330fa6` (includes `f56f220` + BRO-61 `/readyz`) in main Dockerfile | Stack artifact conformance 16/16 + readiness 12/12; relay tests 69/69; negative pin fixture | Fix in main; **vault note still Triaged**, BRO-66 `in_review` |
| **DEF-004** | S3 | ingest/docs | Contract/Lean said reject non-integer timestamps; oracle+port truncate numeric fractional timestamps; fixture missed it | Contract v0.4.0; stack PR #43 `980014d`; PR #84 `909abb1`; go-carbon-rs PR #18 `3036735` | `malformed-lines` `fractional-timestamp-series` diffs `[]` in fresh artifact; `tests.test_malformed_lines_signal`; Lean model renamed `fractional_timestamp_truncated` | Fix in main; **vault note still Triaged**, BRO-67 `blocked` |
| **DEF-005** | S3 | ingest | Pickle big-int values/timestamps coercion diverges from oracle | PR #15 `22655c8` (documented deliberate deviations + tests) | `pins_big_integer_value_deviations`, `rejects_big_integer_timestamps_outside_retention_domain`, parity big-int cases | **Verified** (BRO-58); PR #15 open/conflicting |
| **DEF-006** | S3 | ingest | Empty/leading dot segments and slash store raw vs oracle-normalized names | go-carbon-rs PR #19 head `74967df` (fix `4402413`); stack PR #45 head `53c384f` | `normalizes_untagged_metric_names…`, `add_batch_normalizes_oracle_visible_names…`; adversarial `name-edge-dot-segments` | **Verified** (BRO-69); PRs #19/#45 open/conflicting |
| **DEF-007** | S4 | ingest | Non-UTF-8 metric names dropped; oracle stores raw-byte series | go-carbon-rs PR #17 `e2d86c4`; stack PR #41 `ad98530` | `plaintext/pickle_invalid_utf8_metric_name_is_dropped_and_counted`; `invalid_name` metric reason | **Verified** (BRO-70); merged |
| **DEF-008** | S4 | ingest | Protocol-0 non-ASCII pickle metric decodes `ü` vs oracle `�` | PR #16 `48fbdbc` (deliberate deviation ruling) | `decodes_protocol_zero_latin1_unicode_name_as_utf8`, parity `pickle_protocol0_unicode_metric_name` | **Verified** (BRO-71); PR #16 open/conflicting |
| **DEF-009** | S3 | stack/relay | Relay `/health` + Compose healthcheck stayed 200 with destination unreachable | carbon-relay-rs PR #60 `4330fa6`; stack PR #44 `438d6d0` | `readyz_fails_while_destination_is_down_and_recovers_on_reconnect`; readiness gate `relay-destination-outage-unhealthy/recovery` **PASS** | **Verified** (BRO-72) |
| **DEF-010** | S3 | ci | CI tested stale pins + retired interim ingest; adversarial not in CI; relay test prereqs undocumented | Stack PR #79 `e0bc420` / head `8917f93`; relay PR #61 `342a675` (open) | `test_component_pins`, `test_adversarial`, `test_drift_watch`; nightly 50425331809 all 10 jobs; fresh main pin job PASS | **Verified on PR branch**; merged to main 02:57 UTC; nightly main evidence pending; PR #61 open |
| **DEF-011** | S3 | ingest | `points_accepted_total` counted points dropped before queue | go-carbon-rs PR #20 `ef52b30`; stack PR #47 `064ae95` | Counter regression tests; metric smoke 35/35 | **Verified** (BRO-82); merged |
| **DEF-012** | S3 | stack | Docs/evidence reattributed old-pin runs to new pin; README overclaimed unverified results | Stack PR #42 `7369556` | `proof_freshness.py::validate_report_provenance` + 6 provenance tests | **Verified** (BRO-84) |
| **DEF-013** | S3 | ci | Adversarial evidence/README claimed legacy graphite-api oracle `0886b7a` vs pinned `00a0e5b` | Stack PR #79 `8917f93` | `AdversarialOraclePinMetadataTests`; local gate 233/0 unexpected | **Verified** (BRO-104); merged |
| **DEF-014** | S3 | ci | `carbon-relay-rs` main red: cargo-deny advisory DB fetch failed; container smoke step skipped | **No fix yet** | Run 50372211526 steps 14 fail / 15 skipped; main remains `4330fa6` | **New — pending Product Owner triage** (finding F-01) |
| **DEF-015** | S4 | docs | Stack docs still claim go-carbon-rs pinned `4c77347` vs Dockerfile `3036735` | **No fix yet** | `docs/cutover/README.md:12`, `docs/cutover/config-auditor.md:92`, `docs/coverage.md:32,51,55`; proof-freshness PASS despite drift | **New — pending triage** (finding F-06) |

**Prior fix cycle confirmed in current main artifact (`17288086266`, run `50434745787`):** render regression **5/5** (`carbon-send`, `clickhouse-nonfinite-row`, `render-inf-normalized`, `render-empty-window-grid`, `render-tags-name`), readiness **12/12** (ClickHouse stop/restart, metrics table rename → ingest+API 503/unhealthy → recovery, relay destination outage → `/readyz` 503 + `/health` 200/unhealthy → recovery, fresh-metric recovery), conformance **16/16** incl. `malformed-lines` `fractional-timestamp-series`, relay pin `4330fa6` in `ci/carbon-relay.Dockerfile`, API pin `ae8557b`, Compose healthchecks on `/readyz`.

### Proof status per BRO-14 / BRO-78 vocabulary

**Verified Drop-in Coverage: 2.2% — 1 Proven of 46 in-scope capabilities** (published scorecard baseline 2026-12-18; 13 out-of-scope excluded). Parity diagnostic: **65.2%** Proven or parity-tested.

| Label | Count | Meaning |
| --- | ---: | --- |
| Proven drop-in | 1 | implemented + parity-tested + Lean implementation-refinement proved + README-visible |
| Tested (proof pending) | 29 | parity evidence exists; implementation refinement absent/partial |
| Partial | 4 | partial behavior/evidence; tracked divergence or subset |
| Gap | 12 | in-scope, not implemented or mismatched |
| Out of scope | 13 | deliberately excluded; not in denominator |

| Component | In scope | Proven | Tested | Partial | Gap | Out of scope | Proof wall banner (2026-12-19) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Relay (`carbon-relay-rs`) | 24 | 0 | 19 | 3 | 2 | 10 | Partial slice — no Lean model |
| Ingest (`go-carbon-rs`) | 16 | 1 | 8 | 1 | 6 | 2 | Partial slice — 1 refinement proved; other clauses model-only |
| Query API (`graphite-api-rs`) | 6 | 0 | 2 | 0 | 4 | 1 | Partial slice — model only, implementation refinement not proved |

**The one Proven capability:** `go-carbon-rs` `cache.config.write-strategy-rejection` / contract `DROP-CFG-02` (reject unsupported `[cache] write-strategy` with required diagnostic). `proofs/lean/refinement-manifest.json` records theorem `refines_DROP_CFG_02` with source SHA-256 hashes and **6 trusted assumptions**:

1. Lean toolchain and standard axioms (`propext`, `Quot.sound`, `Classical.choice`).
2. Charon/Aeneas translation is faithful.
3. Rust nightly and standard-library semantics.
4. `str` equality modeled as structural byte-slice equality.
5. TOML parsing, validation ordering, and diagnostic formatting are outside the pure core.
6. The pinned oracle defines required behavior.

No `sorry`, `admit`, or `native_decide`; CI runs `lake build`, manifest verification, and translation sync. It does **not** prove `DROP-ING-01/02/03`, `DROP-TIME-*`, `DROP-TAG-*`, `DROP-STO-*`, or render functions; 45 of 46 in-scope capabilities lack implementation-refinement proofs.

**BRO-78 proof standard for closing Compose-level defects:** DEF-001/002/003/004/009 close only with the containerized `rust-compose` result from a main-branch `Conformance` run and the uploaded `graphite-rs-stack-e2e` artifact: `reports/render-regression.json` + log (DEF-001/003), `reports/ci/readiness-gate.json` + log (DEF-002/009), `reports/graphite-rs-stack.json` `malformed-lines` + `ci/conformance.log` (DEF-004). Component-only tests are insufficient; QA verifies from artifacts/logs because the QA host has no Docker/Podman/make. Both the superseding run [50379591599](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50379591599) at `980014d` (artifact `17261809869`) and today's fresh main run [50434745787](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50434745787) at `ef96ebe` (artifact `17288086266`) pass all five evidence maps.

## Product-owner triage package

Every finding below is tagged with **gate/area**, **what is weak or missing**, **severity**, **evidence**, **concrete improvement/fix**, **component**, and **repository** so the product owner can triage into GitHub issues without redoing the investigation.

| ID | Gate / area | Severity | Component / repository | One-line finding |
| --- | --- | --- | --- | --- |
| F-01 | CI: `cargo-deny` + container smoke | S3 | CI / `carbon-relay-rs` | Main red; advisory fetch failure skips container e2e; monolithic `gates` job hides sub-gate status (DEF-014) |
| F-02 | Lean proof CI jobs | S3 | CI/proofs / `graphite-rs-stack` | Lean jobs flake on external network fetches: 7/32 proof-freshness runs failed, infra not assertions |
| F-03 | Nightly main-head integration | S3 | CI/stack / `graphite-rs-stack` | Fixed nightly passed only on PR head; merged main `ef96ebe` not yet exercised; alerting is GitHub-issue only |
| F-04 | Adversarial corpus + conformance | S3 | tests/ingest / `graphite-rs-stack` (+ `go-carbon-rs`) | Hostile pickle TCP 2004 edges absent from automated oracle gate; cache corpus is plaintext-only |
| F-05 | Proof-freshness gate scope | S3 | CI/docs / `graphite-rs-stack` | Gate cannot catch docs prose pin drift (DEF-015) or contract-vs-implementation mismatch (DEF-004) |
| F-06 | Stack docs pins | S4 | docs / `graphite-rs-stack` | Present-tense docs still claim go-carbon-rs `4c77347` vs actual pin `3036735` (DEF-015) |
| F-07 | Defect-regression artifact durability | S3 | CI/stack / `graphite-rs-stack` | Cited proof artifact expires in 30 days; no durable archive or scheduled re-verification |
| F-08 | Release gate + bench workflows | S3 | CI/release / all four repos (workflow in `graphite-rs-stack`) | Release gate and standalone bench workflows have 0 runs; enforcement is unexercised |
| F-09 | QA measurement | S3 | CI/QA / `graphite-rs-stack` (+ components) | No systematic flake/runtime measurement; single-run pass rates mask timing-test and infra flake risk |
| F-10 | Component test suites | S4 | tests / `go-carbon-rs`, `graphite-api-rs`, `graphite-rs-stack` | Live ClickHouse path mocked or only exercised in CI; stack Rust crates test historical code |
| F-11 | Prometheus/Grafana verification | S4 | stack observability / `graphite-rs-stack` | Two dashboards only; no alert-rule check; BRO-89 dashboard unverified; CI-artifact-only |
| F-12 | Defect/task lifecycle | S4 | process / Paperclip + repos | Verified main evidence exists while DEF-003/004 remain Triaged and verify tasks/PRs are stale |
| F-13 | Relay parity evidence | S4 | proof wall / `carbon-relay-rs` (+ stack) | Relay parity has no structured stored report; proof wall accepts "no stored report"; nightly JSON is only `{exit_code: 0}` |

### F-01 — DEF-014: `carbon-relay-rs` main is red and its container smoke is skipped

- **Gate / area:** `carbon-relay-rs` `.github/workflows/ci.yml` single `gates` job — steps `Dependency advisories, licences and sources` (`cargo-deny`) and `Container end to end`.
- **What is weak or missing:** Latest `main` (`4330fa6`, 2026-12-18 19:31 UTC) run [50372211526](https://github.com/zerosoul13/carbon-relay-rs/actions/runs/50372211526) failed at step 14 because `cargo-deny` could not clone `RustSec/advisory-db` (`Failed to connect to github.com port 443 after 75 ms`); step 15 `Container end to end` was **skipped**, and steps 5–13 (proof-freshness, fmt, clippy, oracle build, release build, 69 tests, CPU bench) passed. There is no retry/cache for the advisory DB. Because all checks live in one `gates` job, the API reports one red job with no per-gate status and a transient dependency failure removes container coverage. This matches vault **DEF-014** (S3, New, awaiting triage).
- **Severity:** S3 — main CI red and relay container smoke unverified; product path itself passed tests/bench.
- **Evidence:** Run 50372211526; job step list (`14. Dependency advisories, licences and sources | failure`, `15. Container end to end | skipped`); log lines `failed to fetch advisory database https://github.com/RustSec/advisory-db ... Failed to connect to github.com port 443 after 75 ms`; `.github/workflows/ci.yml:47-50`; `main` still `4330fa6` at 03:17 UTC.
- **Concrete improvement / fix:** Cache or retry the RustSec advisory DB (bounded retries/fallback mirror, or run `cargo deny` with a pre-fetched DB cache; pin the cargo-deny action toolchain so the `1.95.0-x86_64-unknown-linux-musl` override warning stops appearing). Split the onerous `gates` job into separate jobs (or at least make `Container end to end` its own job / `needs` independent of advisories) so a dependency-network failure cannot skip container coverage. Re-run main CI after fix and record the green run against DEF-014.
- **Component / repository:** CI (relay) / `zerosoul13/carbon-relay-rs`. Linked defect: **DEF-014**.

### F-02 — Lean proof CI jobs flake on external network fetches

- **Gate / area:** `proof-freshness.yml` jobs `Lean lake build and proof manifest`, `Rust to Lean translation sync (Charon/Aeneas)`; `conformance.yml` job `Lean 4 contract proofs`.
- **What is weak or missing:** Proof-freshness workflow completed **25/32** runs (78%); 7 failures in the 18–19 Dec window. Inspected failures are toolchain provisioning/network, not proof assertions: run [50426658300](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50426658300) failed in `Prepare pinned Lean refinement backend` after `lake update` hit `SSL connection timeout` fetching `leanprover-community/aesop` (5 min); run [50376067593](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50376067593) failed with `plausible: failed to fetch the package revision`; run 50380339404 failed at `Install elan`; run 50377661005 failed at `Check out go-carbon-rs source` / `Install elan`. The actual assertion job `README proof walls match evidence` is 12/12 (17 s) in the last 12 runs; Lean manifest job is 11/12 (median 102 s, max 305 s) and translation sync 12/12 (30 s). No retry, offline mirror, or infrastructure-vs-assertion classification.
- **Severity:** S3 — required proof gates fail randomly on external network, blocking PRs and obscuring real proof regressions.
- **Evidence:** `gh run list --workflow proof-freshness.yml` (32 completed, 25 success, 7 failure); failed run ids and log excerpts above; workflow `proof-freshness.yml` and `conformance.yml` cache keys; local `proof_freshness.py --lean-only` PASS in <1 s.
- **Concrete improvement / fix:** Make Lean provisioning network-resilient: populate/cache all Lake packages (including `aesop`, `batteries`, `Qq`, `lean4-cli`) and elan toolchain in the Actions cache keyed on `lake-manifest.json`/`lean-toolchain`; add bounded retry with backoff around `lake update`/git fetch; prefer a pinned tarball/mirror; classify provisioning failures separately from proof failures in the job summary so flake is visible without weakening the proof gate. Audit cache warm/cold timings after fix.
- **Component / repository:** CI/proofs / `zerosoul13/graphite-rs-stack`.

### F-03 — Nightly main-head integration has not run on merged `main`; alerting is weak

- **Gate / area:** `nightly-drift-watch.yml` — `component-carbon-relay-parity`, `component-go-carbon-parity`, `component-graphite-api-conformance`, `adversarial-corpus`, `component-pins`, `drift-report`.
- **What is weak or missing:** PR #79 merged at 2026-12-19 02:57:48 UTC; the only run of the fixed nightly workflow that passed ([50425331809](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50425331809), 10/10 jobs) ran on PR head `06becf3`, not on merged `main` `ef96ebe`. The last `main` scheduled nightly [50310390960](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50310390960) ran at `8776fb6` on the old workflow (retired interim ingest path). Next schedule is 07:17 UTC. Nightly history is **3/5** completed runs success (2 failures on Dec 17), and the alert path is GitHub Issues plus repository-watcher notifications only — no external pager/webhook (documented in `docs/nightly-drift-watch.md`). Therefore "main-head integration verified" is currently a PR-branch claim on merged code.
- **Severity:** S3 — proof gap on the merged main branch, time-sensitive (self-resolves only if the scheduled run goes green).
- **Evidence:** Merge timestamp / main `ef96ebe`; run list for `nightly-drift-watch.yml`; `docs/nightly-drift-watch.md` "Alert path"; nightly artifact `summary.json` at `06becf3`; DEF-010 verification text citing nightly `50425331809` at `06becf3`.
- **Concrete improvement / fix:** Trigger `workflow_dispatch` nightly on current `main` (`ef96ebe`) and attach that run/artifact to DEF-010 verification; add a post-merge check or require the first scheduled nightly after workflow changes to be green before verifying; configure a label-triggered notification (Slack/webhook/email) for `drift-watch` if on-call response matters, or explicitly accept GitHub-only alerting in the doc.
- **Component / repository:** CI/stack / `zerosoul13/graphite-rs-stack`.

### F-04 — Hostile pickle TCP 2004 edges are not in the automated oracle gate

- **Gate / area:** `adversarial/corpus/cache.json`, `adversarial/corpus/stack.json`, `signals/pickle-ingest/fixture.json`, nightly `adversarial-corpus`.
- **What is weak or missing:** The cache adversarial corpus has **9 cases, all plaintext**; the stack corpus has 19 plaintext lines; `pickle-ingest` conformance covers only protocol 2, one metric, three points with duplicate last-write-wins. Only 4 relay wire cases (`pickle-zero-length`, `pickle-truncated-frame`, `pickle-huge-length`, `pickle-two-frames-with-bad-middle`) touch pickle, and those go through the relay path, not ingest → ClickHouse. DEF-005..008 edge behaviors (big Python ints / huge timestamps, path-normalized names, non-UTF-8 names, protocol-0 non-ASCII decoding) are covered by unit fixtures/parity scenarios only; there is no live oracle-vs-Rust ClickHouse comparison for hostile pickle payloads, and the empty-name acceptance risk has no contract/test rule.
- **Severity:** S3 — the second-most-common Graphite ingestion path has narrower hostile coverage than plaintext; regressions outside golden/normal fixtures would escape to production.
- **Evidence:** `adversarial/corpus/cache.json` case list (9 plaintext ids); `adversarial/corpus/relay.json` wire ids; `signals/pickle-ingest/fixture.json`; go-carbon-rs parity scenarios list (10 in-contract + 3 documented: negative int, negative timestamp, retention boundary; no big-int/path/unicode scenarios); `BRO-53` QA Report 2 (§ pass/fail table and residual risk).
- **Concrete improvement / fix:** Add cache adversarial cases for: pickle protocols 0–5, multi-point/multi-series/merge, duplicate last-write-wins, big-int values/timestamps (asserting documented DELIBERATE deviations), malformed/truncated/oversized/zero-length frames, empty-dot/leading-dot/slash names, UTF-8 unicode, non-UTF-8 names, protocol-0 non-ASCII, and empty metric name; add expected dispositions where deliberate. Extend `pickle-ingest` or add a `pickle-malformed` conformance signal. Wire the cases into nightly `--gate` and document pickle coverage in `adversarial/README.md`.
- **Component / repository:** tests/ingest / `zerosoul13/graphite-rs-stack` with fixtures or expectations in `zerosoul13/go-carbon-rs`.

### F-05 — Proof-freshness cannot catch docs pin drift or contract-vs-implementation mismatch

- **Gate / area:** `scripts/proof_freshness.py`, `tests/test_proof_freshness.py`, README/proof-status tables.
- **What is weak or missing:** The gate validates README proof walls, per-clause proof-status tables, manifests, report provenance, and oracle pins, but it does not scan prose under `docs/` for stale component pins and does not relate normative contract wording to executable cases. Concrete failures: **DEF-015** present-tense claims (`docs/cutover/README.md:12`, `docs/cutover/config-auditor.md:92`, `docs/coverage.md:32,51,55`: go-carbon-rs pinned `4c77347`) pass `proof_freshness.py` on `ef96ebe`; **DEF-004** contract/Lean said non-integer timestamps are rejected while oracle+port truncate and store them — proof-freshness passed until QA probes found it.
- **Severity:** S3 — a green proof gate can coexist with false documentation and an overstated clause.
- **Evidence:** Local `proof_freshness.py` PASS 0.88 s on `ef96ebe`; grep output for `4c77347`; `docs/go-carbon-rs.Dockerfile` pin `3036735`; `BRO-53` QA Report 3 § proof-freshness; `BRO-98` matrix §3 proof-freshness note ("gate checks README proof walls/manifest, not arbitrary docs/ prose — see DEF-015").
- **Concrete improvement / fix:** Add a docs consistency check that derives component pins from `docker/*.Dockerfile`/`component-pins.json` and fails on present-tense stale pin claims in `docs/` (allowlist dated historical-evidence sections); add a contract-clause ↔ fixture check that requires each normative clause to name an executable signal/parity case, and fails when a model clause predicts rejection/acceptance with no fixture covering the edge; keep the existing provenance validator.
- **Component / repository:** CI/docs / `zerosoul13/graphite-rs-stack`.

### F-06 — DEF-015: stack docs cite stale go-carbon-rs pin `4c77347`

- **Gate / area:** Stack docs (`docs/cutover/README.md`, `docs/cutover/config-auditor.md`, `docs/coverage.md`).
- **What is weak or missing:** Present-tense claims say go-carbon-rs is pinned to `4c77347`; actual `docker/go-carbon-rs.Dockerfile` pin on `main` is `3036735` (and was `ef52b30` before). Matches vault **DEF-015** (S4, New, awaiting triage).
- **Severity:** S4 — docs accuracy; operators reading cutover docs see an obsolete component commit.
- **Evidence:** `grep -n "4c77347"` output at lines above; `docker/go-carbon-rs.Dockerfile:5` shows `303673557a08b7782ab73dc27244b82dd513994e`.
- **Concrete improvement / fix:** Replace hardcoded pin citations with a reference to `docker/go-carbon-rs.Dockerfile` (or the current SHA), mark historical sections explicitly dated; add the F-05 docs pin test so prose drift fails CI.
- **Component / repository:** docs / `zerosoul13/graphite-rs-stack`. Linked defect: **DEF-015**.

### F-07 — Defect-regression proof artifacts expire in 30 days and are not re-verified

- **Gate / area:** `conformance.yml` `rust-compose` upload `graphite-rs-stack-e2e`; `docs/qa-regression-gate.md`; BRO-78 proof standard citation.
- **What is weak or missing:** The `graphite-rs-stack-e2e` artifact is uploaded with `retention-days: 30`; nightly artifacts have 90-day retention and `nightly-reports` stores nightly reports, but not the e2e `reports/ci/render-regression.*` / `readiness-gate.*` / `verify.log` bundle. The proof standard cites a specific artifact (`17261809869`; fresh `17288086266`); after 30 days it cannot be downloaded. There is no scheduled job that downloads the latest main artifact and re-asserts the artifact map or checks integrity/hash.
- **Severity:** S3 — auditability/proof durability; historical closure evidence disappears while defects remain cited as Verified.
- **Evidence:** `conformance.yml` step `Upload stack reports and failure diagnostics` (`retention-days: 30`); `docs/qa-regression-gate.md` artifact path; `gh api .../artifacts` showing current artifact; nightly `summary` layout lacks `ci/` files.
- **Concrete improvement / fix:** Increase retention for `graphite-rs-stack-e2e` (e.g., 90 days or more) and/or publish a dated immutable proof bundle (GitHub Release asset or commit `reports/ci` snapshot to `nightly-reports`); record SHA-256 of reports in the artifact index; add a scheduled verifier that downloads the latest main artifact and checks the five defect assertions and pins.
- **Component / repository:** CI/stack / `zerosoul13/graphite-rs-stack`.

### F-08 — Release gate and standalone bench workflows have never run

- **Gate / area:** `.github/workflows/component-release.yml`, stack `release.yml`, component `release.yml`; `go-carbon-rs` / `graphite-api-rs` `bench.yml`.
- **What is weak or missing:** `component-release.yml` and stack `release.yml` have **0 completed runs**; go-carbon-rs and graphite-api-rs `release.yml` also 0; only carbon-relay-rs has release runs (Dec 16–17, pre-current gate). `docs/release-gate.md` claims 10 enforced gates in `REQUIRED_GATES` and that publish cannot start unless `gate` passes, but there is no observed run failing or passing it, no SBOM/notes artifact evidence, and no catch record. Separate `bench.yml` workflows have **0 runs** (performance is only covered by in-CI jobs: go-carbon 8/8, graphite-api 8/8; relay bench step passed).
- **Severity:** S3 — a release gate that has never executed is an untested guarantee; dead workflows mislead the gate inventory.
- **Evidence:** `gh run list` for each workflow returns zero completed runs; `scripts/release_gate.py` `REQUIRED_GATES` tuple (10 gates); `tests.test_release_gate` 10 tests; `docs/release-gate.md`.
- **Concrete improvement / fix:** Exercise the release gate without publishing: add a `workflow_dispatch`/dry-run input (or use a throwaway prerelease tag on a branch) to run `component-release.yml` gate and SBOM/notes generation, confirming publish is blocked on failure; run `scripts/release_gate.py verify` in CI periodically. Either schedule the `bench.yml` workflows and record thresholds or remove them as dead; add pass/fail/runtime/catch rows to this table.
- **Component / repository:** CI/release / workflow in `zerosoul13/graphite-rs-stack`; components `carbon-relay-rs`, `go-carbon-rs`, `graphite-api-rs`.

### F-09 — Flakiness and runtime are not systematically measured

- **Gate / area:** QA measurement across all CI gates.
- **What is weak or missing:** Pass rates in this document are retrospective counts from GitHub runs that mix PR iterations, fix commits, and infrastructure failures. No gate records repeated-run flake rate, retries, p50/p95 runtime, or a flake budget; timing-sensitive relay tests (criteria 78.37 s, differential 71.47 s, drop_in_contract 17.44 s, backpressure 12.91 s) ran once; network flakes in Lean/cargo-deny are observed manually. The nightly history is only 5 runs.
- **Severity:** S3 — reliability of the quality signal is itself unmeasured; reviewers cannot tell a true regression from infrastructure noise.
- **Evidence:** `ci_stats2/3` windows; relay job log test durations; proof-freshness and relay failure logs; no rerun/flake job in any workflow.
- **Concrete improvement / fix:** Persist per-job duration and rerun history (append to `nightly-reports`), compute pass rate and flake rate over a fixed window, add optional automatic rerun of failed jobs with flaky marking (distinct from pass), and stress-run relay timing tests N≥10 in nightly recording variance; define thresholds for declaring a gate flaky.
- **Component / repository:** CI/QA / `zerosoul13/graphite-rs-stack` with component repo telemetry.

### F-10 — Component tests mock the live ClickHouse path

- **Gate / area:** `go-carbon-rs` unit/listener tests, `graphite-api-rs` HTTP integration tests, stack Rust tests.
- **What is weak or missing:** `BRO-53` Report 3 documented that `go-carbon-rs` TCP/UDP/pickle listener tests use an in-memory pipeline and assert counters/cache, not ClickHouse rows/render; `graphite-api-rs` `http_integration` uses a mock ClickHouse HTTP endpoint; stack `cargo test` exercises historical `crates/ingest`/`crates/graphite-api` which Compose no longer runs. Live ClickHouse coverage exists in CI (`live_readiness`, `Live ClickHouse verification`) and stack conformance, and it did catch issues: graphite-api PR runs 50354180641 (`range limit`) and 50369169159 (`Live ClickHouse verification`) failed before fix; go-carbon-rs still has no live ClickHouse integration test.
- **Severity:** S4 — coverage gap mitigated by CI conformance/nightly; rises if conformance narrows.
- **Evidence:** `BRO-53` QA Report 3 "What the suites actually assert"; fresh stack README "stack Rust crates historical"; graphite-api CI failure logs; component test counts (relay 69, go-carbon 62, graphite-api 43).
- **Concrete improvement / fix:** Add a live-ClickHouse integration test for go-carbon-rs plaintext + pickle write/readback in component CI (service container or existing clickhouse-smoke pattern), and add a small ClickHouse service to graphite-api-rs PR CI if not already required; mark/exclude historical stack crates from the "deployed coverage" narrative or remove them.
- **Component / repository:** tests / `zerosoul13/go-carbon-rs`, `zerosoul13/graphite-api-rs`, `zerosoul13/graphite-rs-stack`.

### F-11 — Prometheus/Grafana verification covers two dashboards and no alerting

- **Gate / area:** `scripts/verify.py` (`check_prometheus`, `check_grafana`) and `scripts/metric_smoke.py` inside `rust-compose`/rootless.
- **What is weak or missing:** Verification is strong at query level — 7/7 scrape jobs, 35 metric checks, every panel target on `graphite-golden` (12) and `stack-health` (23) queried via Grafana `/api/ds/query` for numeric series — but there are no alert rules/alert-rule evaluation checks, no rendered-panel check, and the in-flight BRO-89 ClickHouse dashboard (PR #82, conflicting) is not in `dashboard_specs`. It runs only in Compose CI/rootless; QA cannot execute Grafana/Prometheus locally.
- **Severity:** S4 — observability gate is real but narrow; new dashboards can merge unverified if not added to specs.
- **Evidence:** `scripts/verify.py` `check_grafana` dashboard_specs; fresh main `ci/verify.log` PASS line; PR #82 status; no alert rule files found in repo.
- **Concrete improvement / fix:** Add BRO-89 dashboard to `dashboard_specs` and verify it once merged; add at least one alert-rule evaluation check (or explicitly document alerting out of scope); add a gate test that fails if a provisioned dashboard is missing from `dashboard_specs`.
- **Component / repository:** stack observability/tests / `zerosoul13/graphite-rs-stack`.

### F-12 — Defect and task lifecycle lags behind verified main evidence

- **Gate / area:** QA/PO defect lifecycle (Paperclip + vault + PR state).
- **What is weak or missing:** Fresh main artifact `17288086266` at `ef96ebe` passes DEF-001/002/003/004/009 evidence (render 5/5, readiness 12/12, malformed-lines `diffs: []`, relay pin `4330fa6` includes `f56f220`), yet vault DEF-003 and DEF-004 still show status `Triaged`; BRO-64 is `in_progress`, BRO-66 `in_review`, BRO-67 `blocked` (BRO-57 `in_review`). Stale/open PRs remain: #46 (old relay pin bump, mergeable), #45/#31/#26/#82 conflicting, #61 (relay local test docs) open. This makes it hard for a reader to trust the defect log's Verified/Open split.
- **Severity:** S4 — process/traceability.
- **Evidence:** `Defects/Defect log.md` open/closed tables and counts; vault DEF-003/DEF-004 frontmatter; task statuses; `gh pr list`; fresh artifact run 50434745787.
- **Concrete improvement / fix:** Product owner (BRO-102) reconcile: close/verify BRO-64/66/67 with the fresh main artifact run 50434745787; move DEF-003/DEF-004 to Verified/Closed; close superseded PR #46; land or close PR #61; triage conflicting PRs.
- **Component / repository:** process / Paperclip tasks and `graphite-rs-stack` PRs.

### F-13 — Relay parity has no structured stored report

- **Gate / area:** README proof wall / proof-freshness parity evidence for `carbon-relay-rs`.
- **What is weak or missing:** Stack README Proof Wall lists carbon-relay-rs as `parity tests: 27 modules (no stored report)` while go-carbon-rs reports `10/10 in-contract` from `reports/parity-report.json`. Nightly `carbon-relay-parity.json` only contains `{"exit_code": 0}`; relay parity evidence is a 69-test log/exit code, not scenario counts and oracle metadata. `proof_freshness` accepts "no stored report", so relay parity claims cannot be audited from structured evidence and cannot show a catch/diff record like cache/API.
- **Severity:** S4 — evidence quality/traceability.
- **Evidence:** Stack README proof wall lines (2026-12-19); nightly artifact `nightly-carbon-relay-parity/carbon-relay-parity.json` `{exit_code: 0}`; relay CI test log breakdown (69 tests); `proofs` gate output listing `1 parity report(s)` (go-carbon-rs only).
- **Concrete improvement / fix:** Emit a JSON parity report from relay tests (modules, test counts, oracle version/revision, durations, pass/fail, deliberate list), upload in CI/nightly, check in or reference it from the proof wall, and require a non-empty structured report in `proof_freshness.py`.
- **Component / repository:** proof/parity / `zerosoul13/carbon-relay-rs` + `zerosoul13/graphite-rs-stack`.

## What we learned

- **Containerized artifacts make QA possible without a container host; expiry and pin drift make them fragile.** The BRO-78 main-branch artifact path let QA verify five Compose-level defects without local Docker, and the fresh main run re-verified them in 392 s. The same path relies on a 30-day artifact and prose that can drift; durably archiving proof bundles is part of the gate, not paperwork.
- **The gate is only as honest as its blind spots.** The Compose gate was green while building stale pins (DEF-001/003/010); the proof gate was green while the contract contradicted the oracle (DEF-004); the readiness gate tested only ingest while the API and relay returned false green (DEF-002/009). Every new gate should ship with a negative fixture that proves it fails when the condition it guards occurs.
- **Adversarial parity pays for itself immediately.** One stored `+Inf`, `%g` formatting, tag maps, zero-width windows, NUL/long names, and relay config edges were found by hostile cases, and one of the biggest finds was a contract bug where both oracles disagreed with our prose. Sampling still leaves holes — pickle hostile edges are the clearest current one.
- **Status labels move down as well as up.** `api.render` and `cache.ingest.plaintext` were downgraded to Partial the day divergences appeared, and only restored with new evidence; VDC stays 2.2% because implementation-refinement proofs, not green tests, move it. That discipline is working and must survive pressure to call the stack "drop-in".
- **Flakiness is a product defect in the quality system.** A cargo-deny advisory fetch or a Lean package SSL timeout turns a required gate red and hides whether the code is wrong; splitting gates, caching artifacts, and classifying infrastructure failures is necessary before pass rates mean much.

## What is still open

> [!warning]
> - **Independent critique (`BRO-101`) has not happened yet.** This revision is QA-authored; a separate reviewer must attack the table, gates, missing measurements, and triage findings. Their findings feed the next revision and the product-owner triage (`BRO-102`).
> - **Nightly main-head integration on merged `main` `ef96ebe` is pending** (next scheduled 07:17 UTC; dispatch or wait, then attach the run to DEF-010).
> - **`carbon-relay-rs` main is red (DEF-014)** and its container smoke is unverified on `4330fa6` until cargo-deny is fixed and CI re-runs.
> - **Unmeasured gates:** release gate (0 runs), standalone bench workflows (0 runs), systematic flake rate, local Compose/rootless/Grafana/Prometheus execution, adversarial api/stack local rerun, Lean `lake build` local rerun this pass.
> - **Proof gaps:** 45 of 46 in-scope capabilities lack Lean implementation-refinement proofs; relay has no Lean model; `cache.ingest.plaintext` remains Partial (PR #19 conflicting); 30 API edge divergences tracked in BRO-50; 32 adversarial non-pass rows accepted as tracked/out-of-scope/deliberate.
> - **Open PRs affecting claims:** #45 (BRO-51 metric-name adversarial + go-carbon normalization; conflicting), #46 (old relay pin PR; superseded), #61 (relay local test prerequisites; open), #82 (BRO-89 ClickHouse dashboard; conflicting), #28 (make demo gate; mergeable), #31/#26 (conflicting).
> - **Residual risk from the QA host:** no Docker/Podman/make/Go; local native probes from BRO-98 are point-in-time and were not rebuilt this revision.

## Links and evidence index

- **Tasks:** BRO-100 — QA engineering document; prior audit BRO-98; adversarial red team BRO-48; ingestion/CI audit BRO-53; proof standard BRO-78; proof vocabulary BRO-14. Downstream: critique BRO-101, triage BRO-102.
- **Runs:** main conformance [50434745787](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50434745787); rootless [50434745765](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50434745765); proof-freshness [50434745785](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50434745785); nightly fixed-workflow [50425331809](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50425331809); DEF-010 proof-standard main run [50379591599](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50379591599); relay red main [50372211526](https://github.com/zerosoul13/carbon-relay-rs/actions/runs/50372211526); go-carbon main [50379774779](https://github.com/zerosoul13/go-carbon-rs/actions/runs/50379774779); graphite-api main [50373752180](https://github.com/zerosoul13/graphite-api-rs/actions/runs/50373752180).
- **Artifacts:** fresh main `graphite-rs-stack-e2e` `17288086266`; BRO-78 run artifact `17261809869`; nightly artifacts from run `50425331809` (`nightly-adversarial`, `nightly-go-carbon-parity`, `nightly-component-pins`, `nightly-drift-summary`, etc.).
- **Repo evidence:** `docs/contract/drop-in.md` (v0.4.0), `docs/coverage.md`, `docs/qa-regression-gate.md`, `docs/release-gate.md`, `docs/nightly-drift-watch.md`, `docs/component-pin-freshness.md`, `docs/proof-wall.json`, `reports/adversarial.json`, `adversarial/corpus/*.json`, `adversarial/dispositions.json`, `signals/*/fixture.json`, `proofs/lean/refinement-manifest.json`.
- **Vault:** `Defects/README.md`, `Defects/Defect log.md`, `Defects/DEF-001..015`, `Product/Proof and status vocabulary.md`, `Engineering Docs/README.md` (post shape).
- **Local evidence this revision:** `/tmp/qa100/logs/stack-tests.log` (222 passed, 43.3 s), fresh artifact `/tmp/qa100/main-e2e/`, nightly artifacts `/tmp/qa100/nightly79/`; commands and timings in "Local re-measurement".
