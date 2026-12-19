# DEF-003 negative fixture: stale carbon-relay-rs pin (7911c98, 15 commits behind
# main at the time QA filed DEF-010). The freshness gate must reject this state.
FROM docker.io/library/rust:1.100.1-bookworm AS builder
ARG CARBON_RELAY_REF=7911c981661b61afc435d70534a07199432699c9
RUN git clone https://github.com/zerosoul13/carbon-relay-rs.git /src \
 && git checkout --detach "${CARBON_RELAY_REF}"
