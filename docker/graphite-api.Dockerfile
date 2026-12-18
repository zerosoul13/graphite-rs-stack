# Builds the native graphite-api-rs image from a pinned public commit so the
# stack repository stays self-contained. Update GRAPHITE_API_REF when the
# graphite-api-rs repository publishes a newer reviewed revision.
FROM docker.io/library/rust:1.100.1-bookworm AS builder
ARG GRAPHITE_API_REF=79353668d0b1381453808d8d9e6bbcac7062846e
RUN apt-get -o APT::Sandbox::User=root update \
 && apt-get -o APT::Sandbox::User=root install -y --no-install-recommends ca-certificates git \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN git clone https://github.com/zerosoul13/graphite-api-rs.git /src \
 && git checkout --detach "${GRAPHITE_API_REF}"
RUN cargo build --locked --release --bin graphite-api

FROM docker.io/library/debian:bookworm-slim
RUN apt-get -o APT::Sandbox::User=root update \
 && apt-get -o APT::Sandbox::User=root install -y --no-install-recommends ca-certificates curl \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --system --uid 10001 --no-create-home graphite-api
COPY --from=builder /src/target/release/graphite-api /usr/local/bin/graphite-api
USER graphite-api
EXPOSE 8080/tcp 9112/tcp
ENTRYPOINT ["/usr/local/bin/graphite-api"]
