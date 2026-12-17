COMPOSE ?= podman compose
COMPOSE_FILES ?= -f compose.yaml

.PHONY: up verify demo down persist-up persist-down down-volumes build test fmt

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

