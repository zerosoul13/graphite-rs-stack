FROM docker.io/library/rust:1.100.1-bookworm AS builder
WORKDIR /src
COPY Cargo.toml Cargo.lock ./
COPY crates crates
RUN cargo build --locked --release --bin brownfield-ingest

FROM docker.io/library/debian:bookworm-slim
RUN apt-get -o APT::Sandbox::User=root update \
 && apt-get -o APT::Sandbox::User=root install -y --no-install-recommends ca-certificates curl \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --system --uid 10001 --no-create-home ingest
COPY --from=builder /src/target/release/brownfield-ingest /usr/local/bin/brownfield-ingest
USER ingest
EXPOSE 2003/tcp 2003/udp 9100/tcp
ENTRYPOINT ["/usr/local/bin/brownfield-ingest"]

