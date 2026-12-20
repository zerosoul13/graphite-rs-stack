# Historical stack Rust crates (retired, not validation gates)

`crates/ingest` (`brownfield-ingest`) and `crates/graphite-api`
(`brownfield-graphite-api`) are retired historical reference implementations.
They are excluded from the root Cargo workspace (`members = []`) and are not
built, deployed, formatted, linted, or tested by CI. Their tests are not
validation gates and must not be counted as stack validation.

The deployed pipeline builds ingestion from the pinned `go-carbon-rs` component
repository and query/render from the pinned `graphite-api-rs` component
repository (see `docker/*.Dockerfile`, `compose.yaml`, and `README.md`). Active
Rust units are gated in the component repositories; stack PR CI gates the Python
conformance/proof/pin workflows and the containerized Compose checks.
