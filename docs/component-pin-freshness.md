# Component pin freshness gate (BRO-62 / DEF-010)

The stack builds its three Rust component images from commit pins in
`docker/*.Dockerfile`. Green CI must mean those pins are the reviewed component
heads, not stale commits from an earlier review. `scripts/check_component_pins.py`
enforces that policy against [`component-pins.json`](../component-pins.json).

## Policy

| Component | Dockerfile | ARG | Reviewed ref |
| --- | --- | --- | --- |
| `carbon-relay-rs` | `docker/carbon-relay.Dockerfile` | `CARBON_RELAY_REF` | `main` |
| `go-carbon-rs` | `docker/go-carbon-rs.Dockerfile` | `GO_CARBON_RS_REF` | `main` |
| `graphite-api-rs` | `docker/graphite-api.Dockerfile` | `GRAPHITE_API_REF` | `main` |

- Every `ARG *_REF=<40-hex commit>` in a top-level `docker/*.Dockerfile` must be
  declared in `component-pins.json`; an undeclared pin fails the gate.
- The pinned commit must equal the resolved commit of the component's
  `reviewed_ref`. By default that ref is `main` (the current reviewed component
  head). A component entry may instead name a released tag (for example
  `v1.2.3`) as its reviewed ref; `main` or a release tag is the review boundary
  for that pin.
- The gate fails with a distinct message when a pin is:
  - **stale**: an ancestor of the reviewed ref but behind it, reporting the
    reviewed commit and exact commit count;
  - **not an ancestor**: diverged, ahead, or on another branch relative to the
    reviewed ref;
  - **unknown**: the pinned commit does not resolve in the component repository;
  - **uncovered / malformed / mismatched**: undeclared, non-40-hex, missing from
    its Dockerfile, or cloning a different repository than the policy declares.
- The pin must never be "fixed" by pointing `reviewed_ref` at an old commit.
  Changing `component-pins.json`, a reviewed ref, or a Dockerfile pin is a
  reviewed change and must refresh the proof wall (`docs/proof-wall.json`,
  `reports/evidence-summary.json`, README) in the same PR.
- This ties to the release policy in [`docs/release-gate.md`](release-gate.md):
  the component release procedure still requires the stack Dockerfile pin to
  equal the component tag commit at release time (`version-tag-changelog-stack-pin`),
  and this freshness gate keeps the stack pins on reviewed component heads
  between releases.

## CI wiring

- **PR and push (`conformance.yml`):** job `component-pins` runs
  `tests.test_component_pins` and `scripts/check_component_pins.py`, uploading
  `component-pins.json` and `logs` as the `component-pin-freshness` artifact.
- **Nightly (`nightly-drift-watch.yml`):** job `component-pins` runs the same
  check and uploads `reports/nightly/component-pins.json`. `scripts/drift_watch.py`
  classifies a failed report as `pin_mismatch`, opens/comments the `drift-watch`
  issue, and fails the run.
- Unit fixtures in `tests/fixtures/component_pins/def001_003/` hold the
  historical stale pins from QA Report 3 (DEF-001 `graphite-api-rs` `6d6d829`,
  DEF-003 `carbon-relay-rs` `7911c98`) as a negative fixture proving the gate
  rejects that state.

## Local commands

```bash
# Verify the repository pins against reviewed component mains (clones/fetches
# the component repositories into target/component-pin-cache/)
make component-pins
# or:
python3 scripts/check_component_pins.py --json-report reports/component-pins.json

# Use already-cloned component repositories (no network):
python3 scripts/check_component_pins.py \
  --repo carbon-relay-rs=../carbon-relay-rs \
  --repo go-carbon-rs=../go-carbon-rs \
  --repo graphite-api-rs=../graphite-api-rs \
  --offline --json-report reports/component-pins.json

# Gate unit and negative-fixture tests:
python3 -m unittest tests.test_component_pins -v
```

## Updating a component pin

1. Merge the reviewed component change to the component repository's `main`
   (or cut the reviewed release tag when `reviewed_ref` names a tag).
2. Update the matching `ARG *_REF` in `docker/<component>.Dockerfile` to that
   full 40-hex commit.
3. Update `docs/proof-wall.json` (`readme_ref`, `code_pin.value`, and
   `component_pin_timestamps` when needed), refresh the proof wall with
   `python3 scripts/proof_freshness.py --refresh`, and update README pin
   references in the same PR.
4. Run `make component-pins` and `make proof-check`; both must pass before the
   PR merges.
