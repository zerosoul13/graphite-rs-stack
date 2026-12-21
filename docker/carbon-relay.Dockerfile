# Builds the native carbon-relay-rs image from a pinned public commit so the
# stack repository stays self-contained. Update CARBON_RELAY_REF when the
# relay repository publishes a newer reviewed revision.
FROM docker.io/library/rust:1.100.1-bookworm AS builder
ARG CARBON_RELAY_REF=a0e32ae9ee1e7a986c17dd061ce4f83c92eeaecd
RUN apt-get -o APT::Sandbox::User=root update \
 && apt-get -o APT::Sandbox::User=root install -y --no-install-recommends ca-certificates git \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN git clone https://github.com/zerosoul13/carbon-relay-rs.git /src \
 && git checkout --detach "${CARBON_RELAY_REF}"
RUN cargo build --locked --release --bin carbon-relay

FROM docker.io/library/debian:bookworm-slim
# Repeated default: keep in sync with the builder ARG above so the image
# label always reports the exact cloned commit.
ARG CARBON_RELAY_REF=a0e32ae9ee1e7a986c17dd061ce4f83c92eeaecd
LABEL org.opencontainers.image.source="https://github.com/zerosoul13/carbon-relay-rs" org.opencontainers.image.revision="${CARBON_RELAY_REF}"
RUN apt-get -o APT::Sandbox::User=root update \
 && apt-get -o APT::Sandbox::User=root install -y --no-install-recommends ca-certificates curl \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --system --uid 10001 --no-create-home relay \
 && mkdir -p /var/spool/carbon-relay-ng \
 && chown relay:relay /var/spool/carbon-relay-ng
COPY --from=builder /src/target/release/carbon-relay /usr/local/bin/carbon-relay
USER relay
EXPOSE 2003/tcp 9110/tcp
ENTRYPOINT ["/usr/local/bin/carbon-relay", "/etc/carbon-relay-ng.ini"]
