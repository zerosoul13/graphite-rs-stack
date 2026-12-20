COMPOSE ?=
COMPOSE_FILES ?= -f compose.yaml
K8S_ARGS ?=

.PHONY: up verify demo down persist-up persist-down down-volumes build test fmt suite-test conformance stack-conformance clickhouse-smoke clickhouse-dashboard-smoke ingest-smoke render-regression relay-config-regression readiness-check metric-smoke proofs audit-config cutover-test showcase showcase-down showcase-test legacy-conformance oracle-pins component-pins drift-report proof-check proof-refresh proof-test proof-lean regression-write-path regression-broad-query regression-report alerts-up alerts-down alert-tests k8s-render k8s-up k8s-down k8s-secrets k8s-observability-secret k8s-status k8s-port-forward

up:
	COMPOSE_CMD="$(COMPOSE)" COMPOSE_FILES="$(COMPOSE_FILES)" ./scripts/up.sh

verify:
	./scripts/verify.sh

demo: up verify

down:
	COMPOSE_CMD="$(COMPOSE)" COMPOSE_FILES="$(COMPOSE_FILES)" ./scripts/down.sh

persist-up:
	COMPOSE_CMD="$(COMPOSE)" COMPOSE_FILES="-f compose.yaml -f compose.persist.yaml" ./scripts/up.sh

persist-down:
	COMPOSE_CMD="$(COMPOSE)" COMPOSE_FILES="-f compose.yaml -f compose.persist.yaml" ./scripts/down.sh

down-volumes:
	COMPOSE_CMD="$(COMPOSE)" COMPOSE_FILES="-f compose.yaml -f compose.persist.yaml" ./scripts/down.sh --volumes

build:
	COMPOSE_CMD="$(COMPOSE)" ./scripts/build.sh

test:
	@echo "No active stack Rust workspace crates. Deployed Rust is tested in its component repo; crates/* are historical (crates/README.md)." >&2
	@exit 1

fmt:
	@echo "No active stack Rust workspace crates to format. Deployed Rust is formatted in its component repo; crates/* are historical (crates/README.md)." >&2
	@exit 1

suite-test:
	python3 -m unittest discover -s tests -v

audit-config:
	python3 scripts/audit_config.py deploy/carbon-relay/relay.ini deploy/go-carbon/go-carbon.conf signals/config-valid/go-carbon.conf

cutover-test:
	python3 -m unittest tests.test_cutover_audit tests.test_cutover_spool -v

adversarial:
	python3 adversarial/run.py $(ADVERSARIAL_ARGS)

conformance:
	python3 -m conformance run --target targets/reference-graphite.json --report reports/reference-graphite.json

legacy-conformance:
	python3 -m conformance run --target targets/legacy-graphite-api.json --report reports/legacy-graphite-api.json

stack-conformance:
	python3 -m conformance run --target targets/graphite-rs-stack.json --report reports/graphite-rs-stack.json

oracle-pins:
	python3 scripts/check_oracle_pins.py

component-pins:
	python3 scripts/check_component_pins.py

drift-report:
	python3 scripts/drift_watch.py --reports-dir reports/nightly --out-dir reports/nightly

clickhouse-smoke:
	python3 scripts/clickhouse_smoke.py --wait-seconds 60

clickhouse-dashboard-smoke:
	python3 scripts/clickhouse_dashboard_smoke.py --wait-seconds 60

ingest-smoke:
	python3 scripts/ingestion_smoke.py --wait-seconds 30 --report reports/ingestion-smoke.json

render-regression:
	python3 scripts/render_regression.py --wait-seconds 30 --report reports/render-regression.json

relay-config-regression:
	python3 scripts/relay_config_regression.py --report reports/relay-config-regression.json

readiness-check:
	COMPOSE_CMD="$(COMPOSE)" python3 scripts/readiness_gate_check.py --report reports/readiness-gate.json

metric-smoke:
	python3 scripts/metric_smoke.py --target targets/graphite-rs-stack.json --wait-seconds 120 --report reports/metric-smoke.json

proofs:
	cd proofs/lean && lake build

# BRO-26 Loadtest Showcase: starts the side-by-side stack (base + Whisper
# baseline + Alloy + Loki), runs both seeded workloads, saves raw results, and
# publishes docs/showcase/latest-results.md. The stack stays up for Grafana.
SHOWCASE_ARGS ?=
showcase:
	COMPOSE_CMD="$(COMPOSE)" COMPOSE_FILES="-f compose.yaml -f compose.showcase.yaml" \
		python3 scripts/showcase/run_showcase.py $(SHOWCASE_ARGS)

showcase-down:
	COMPOSE_CMD="$(COMPOSE)" COMPOSE_FILES="-f compose.yaml -f compose.showcase.yaml" ./scripts/down.sh

showcase-test:
	python3 -m unittest tests.test_showcase -v

proof-check:
	python3 scripts/proof_freshness.py

proof-refresh:
	python3 scripts/proof_freshness.py --refresh

proof-test:
	python3 -m unittest tests.test_proof_freshness -v

proof-lean:
	python3 scripts/proof_freshness.py --lean-only --require-lean-build

# BRO-235 always-on regression and alert-driven defect triage.
regression-write-path:
	python3 scripts/regression_write_path.py --wait-seconds 30 --report reports/regression/write-path.json

regression-broad-query:
	python3 scripts/regression_broad_query.py --report reports/regression/broad-query.json

regression-report:
	python3 scripts/always_on_regression.py collect --reports-dir reports/regression --out-dir reports/regression

alerts-up:
	COMPOSE_CMD="$(COMPOSE)" COMPOSE_FILES="-f compose.yaml -f compose.alerts.yaml" ./scripts/up.sh

alerts-down:
	COMPOSE_CMD="$(COMPOSE)" COMPOSE_FILES="-f compose.yaml -f compose.alerts.yaml" ./scripts/down.sh

alert-tests:
	python3 -m unittest tests.test_alert_triage tests.test_always_on_regression tests.test_regression_probes -v

k8s-render:
	./scripts/k8s.sh render $(K8S_ARGS)

k8s-up:
	./scripts/k8s.sh up $(K8S_ARGS)

k8s-down:
	./scripts/k8s.sh down $(K8S_ARGS)

k8s-secrets:
	./scripts/k8s.sh secrets

k8s-observability-secret:
	./scripts/k8s.sh observability-secret

k8s-status:
	./scripts/k8s.sh status

k8s-port-forward:
	./scripts/k8s.sh port-forward

