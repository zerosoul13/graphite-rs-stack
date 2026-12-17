# Changelog

All notable changes to `graphite-rs-stack`, its approved drop-in compatibility
contract, conformance suite, and stack pins are recorded here. This project
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and uses
`vMAJOR.MINOR.PATCH` release tags that match the contract and suite versions.

## [Unreleased]

### Added

- Single enforced release gate for every component and stack-contract tag:
  `scripts/release_gate.py` validates tag/version/CHANGELOG/stack-pin
  consistency, renders release notes with proven surface and known gaps, and
  emits a CycloneDX 1.5 SBOM.
- Shared reusable release workflow `.github/workflows/component-release.yml`
  and stack tag workflow `.github/workflows/release.yml`; component tags call
  the same workflow and publish only after every proof-bar gate passes.
- Release-gate documentation (`docs/release-gate.md`) covering the checklist,
  version/pin procedure, local reproduction, artifacts/SBOM and rollback.
- Keep a Changelog for the stack repository.

### Changed

- Completed the monitoring coverage audit for the BRO-3/BRO-4 swap-in and
  recorded real-port verification in `docs/coverage.md`.

## [0.1.0] - 2026-12-17

### Added

- Approved drop-in compatibility contract v0.1.0 and golden-signal conformance
  suite (`conformance/`, `signals/`) with pinned reference Graphite oracle.
- ClickHouse-backed Compose stack with native `go-carbon-rs` ingest and
  `graphite-api-rs` query/render APIs, graphite-web exporter, Prometheus and
  Grafana dashboards; 16/16 starter golden signals pass locally.
- Lean 4 contract-model proofs (`proofs/lean`) and shared Prometheus metrics
  contract (`docs/metrics-contract.md`).
