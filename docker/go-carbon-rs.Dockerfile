# Builds the native go-carbon-rs ingestion port from a pinned public commit so
# the stack repository stays self-contained. Update GO_CARBON_RS_REF when the
# port repository publishes a newer reviewed revision.
FROM docker.io/library/rust:1.100.1-bookworm AS builder
ARG GO_CARBON_RS_REF=c386dabc85f9f20c68de5e27f99165b6cdd3bd41
RUN apt-get -o APT::Sandbox::User=root update \
 && apt-get -o APT::Sandbox::User=root install -y --no-install-recommends ca-certificates git \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN git clone https://github.com/zerosoul13/go-carbon-rs.git /src \
 && git checkout --detach "${GO_CARBON_RS_REF}"
RUN cargo build --locked --release --bin go-carbon-rs

FROM docker.io/library/debian:bookworm-slim
RUN apt-get -o APT::Sandbox::User=root update \
 && apt-get -o APT::Sandbox::User=root install -y --no-install-recommends ca-certificates curl \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --system --uid 10001 --no-create-home ingest
COPY --from=builder /src/target/release/go-carbon-rs /usr/local/bin/go-carbon-rs
USER ingest
EXPOSE 2003/tcp 2003/udp 2004/tcp 9100/tcp
ENTRYPOINT ["/usr/local/bin/go-carbon-rs"]
CMD ["-config", "/etc/go-carbon/go-carbon.conf"]
