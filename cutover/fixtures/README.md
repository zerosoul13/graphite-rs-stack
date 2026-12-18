# Cutover fixtures

Fixtures used by `tests/test_cutover_audit.py` and available for manual checks:

| File | Component | Purpose |
| --- | --- | --- |
| `relay-mixed.conf` | `carbon-relay-rs` / `carbon-relay-ng` TOML | Accepted destination options, inert upstream/system settings, rejected `blocklist`, `kafkaMdm` route and AMQP. |
| `go-carbon-mixed.toml` | `go-carbon-rs` TOML | Mapped `[carbonserver]`/metric-endpoint, inert Whisper settings, rejected compression/strategy/bloom size/unknown section. |
| `graphite-api.yaml` | legacy `graphite-api` YAML | Mapped environment-variable equivalents and rejected unsupported legacy options. |

The starter configs under `deploy/` and `signals/` are also audited directly by
the tests and CI. Header comments in each fixture note what it exercises.
