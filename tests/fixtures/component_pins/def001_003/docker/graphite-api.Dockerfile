# DEF-001 negative fixture: stale graphite-api-rs pin (6d6d829, 15 commits behind
# main at the time QA filed DEF-010). The freshness gate must reject this state.
FROM docker.io/library/rust:1.100.1-bookworm AS builder
ARG GRAPHITE_API_REF=6d6d829b330051f73b4758966e71ad6b199f9474
RUN git clone https://github.com/zerosoul13/graphite-api-rs.git /src \
 && git checkout --detach "${GRAPHITE_API_REF}"
