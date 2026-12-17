# Oracle Pin Matrix

`oracles/pins.json` is the machine-readable source of truth for pinned oracle
versions in this repository. `scripts/check_oracle_pins.py` enforces that this
matrix, the drop-in contract, target files, reference Dockerfiles, and component
oracle build scripts all agree. Any pin change requires contract review, an ADR,
and updates to this matrix and the manifest — no silent upgrades.

See [ADR 0001](adr/0001-nightly-parity-drift-watch-and-oracle-pins.md) for the
decision record and [nightly-drift-watch.md](nightly-drift-watch.md) for the
scheduled drift watch.

| Oracle | Upstream | Pinned version | Pinned commit | Artifact digest | Profiles | Used by |
| --- | --- | --- | --- | --- | --- | --- |
| `carbon-relay-ng` | `grafana/carbon-relay-ng` | `v1.5.22` | `e1c18bebf9f7c59ee2d092e34e6d8d3252fc4478` | source commit | component parity | `carbon-relay-rs` oracle parity harness (`scripts/build-oracle.sh`) |
| `go-carbon` | `go-graphite/go-carbon` | `v0.19.1` | `9a857e8fb988b2ca75d15669d789f617ab014328` | `.deb` SHA-256 `330b934f960cab7e7a64534b9678f92dd49c96e4d8db58d9412e4e96676a65cd` | `graphite-web`, `graphite-api` | `docker/reference/go-carbon/Dockerfile`, `go-carbon-rs` oracle parity harness |
| `graphite-web` | `graphite-project/graphite-web` | `1.1.10` | `6d5d845303eba9d1a2feeec58176420543374991` | tarball SHA-256 `1ac42a2871ea58b76b42aa3671affb87c7a92616e949bf1312fca831075a501b` | `graphite-web` | `docker/reference/graphite-web/Dockerfile` |
| `graphite-api` | `brutasse/graphite-api` | `1.1.3` | `00a0e5bae2c03b9b824b6e22341525ef7ee0a91c` | source commit | `graphite-api` | `docker/reference/legacy-graphite-api/Dockerfile` |
| `whisper` | `graphite-project/whisper` | `1.1.10` | `51f798fa5645cfff1f11c47d7a8adcead9177009` | tarball SHA-256 `f6535b4e73766ea745606f8a9b16080efa69e5756cda5f7b9d1457dd9515d99a` | `graphite-web`, `graphite-api` | `docker/reference/graphite-web/Dockerfile` |

## Profiles

| Profile | Oracle composition | Target | Conformance expectation |
| --- | --- | --- | --- |
| `graphite-web` | go-carbon `v0.19.1` + Graphite-web `1.1.10` + Whisper `1.1.10` | `targets/reference-graphite.json` | 15 passed, 1 expected skip (`clickhouse-stored-values`) |
| `graphite-api` | go-carbon `v0.19.1` + graphite-api `1.1.3` + Whisper `1.1.10` | `targets/legacy-graphite-api.json` | 14 passed, 2 expected skips (`tags-normalization`, `clickhouse-stored-values`) |

## Pin change procedure

1. Record the proposed pin change and evidence in a new ADR under `docs/adr/`.
2. Review the change against the approved contract in `docs/contract/drop-in.md`
   and follow its Section 9 change-control rules.
3. Update `oracles/pins.json`, this matrix, the contract pin tables, target
   `oracles` metadata, and Dockerfile ARGs/digests together.
4. Update any component oracle build script (`carbon-relay-rs` and
   `go-carbon-rs` `scripts/build-oracle.sh`) that builds the same upstream.
5. Run `python3 scripts/check_oracle_pins.py --check-upstream` and the
   conformance/parity tests before merging. CI runs the pin check on every pull
   request and the nightly workflow records upstream drift separately from
   conformance regressions.

## Upstream drift checks

The nightly workflow runs `scripts/check_oracle_pins.py --check-upstream`, which
queries upstream tags and ignores pre-release tags such as `1.2.1-pre2`. A newer
stable upstream tag is recorded as `upstream_drift` and opens/updates a
`drift-watch` + `oracle-drift` issue for explicit review; it never upgrades a
pin automatically.
