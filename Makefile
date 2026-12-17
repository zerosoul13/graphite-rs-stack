COMPOSE ?= podman compose
COMPOSE_FILES ?= -f compose.yaml

.PHONY: up verify demo down persist-up persist-down down-volumes build test fmt suite-test conformance stack-conformance clickhouse-smoke metric-smoke proofs audit-config cutover-test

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
	$(COMPOSE) $(COMPOSE_FILES) build

test:
	cargo test --workspace

fmt:
	cargo fmt --all -- --check

suite-test:
	python3 -m unittest discover -s tests -v

audit-config:
	python3 scripts/audit_config.py deploy/carbon-relay/relay.ini deploy/go-carbon/go-carbon.conf signals/config-valid/go-carbon.conf

cutover-test:
	python3 -m unittest tests.test_cutover_audit tests.test_cutover_spool -v

conformance:
	python3 -m conformance run --target targets/reference-graphite.json --report reports/reference-graphite.json

stack-conformance:
	python3 -m conformance run --target targets/graphite-rs-stack.json --report reports/graphite-rs-stack.json

clickhouse-smoke:
	python3 scripts/clickhouse_smoke.py --wait-seconds 60

metric-smoke:
	python3 scripts/metric_smoke.py --target targets/graphite-rs-stack.json

proofs:
	cd proofs/lean && lake build

