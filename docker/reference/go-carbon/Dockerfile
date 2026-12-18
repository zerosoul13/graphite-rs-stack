FROM docker.io/library/debian:bookworm-slim@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e

ARG GO_CARBON_VERSION=0.19.1
ARG GO_CARBON_DEB_SHA256=330b934f960cab7e7a64534b9678f92dd49c96e4d8db58d9412e4e96676a65cd

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get -o APT::Sandbox::User=root update \
    && apt-get -o APT::Sandbox::User=root install -y --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*

RUN curl -fsSL \
        "https://github.com/go-graphite/go-carbon/releases/download/v${GO_CARBON_VERSION}/go-carbon_${GO_CARBON_VERSION}_amd64.deb" \
        -o /tmp/go-carbon.deb \
    && echo "${GO_CARBON_DEB_SHA256}  /tmp/go-carbon.deb" | sha256sum -c - \
    && dpkg -i /tmp/go-carbon.deb \
    && rm -f /tmp/go-carbon.deb

COPY go-carbon.conf /etc/go-carbon/go-carbon.conf
COPY storage-schemas.conf /etc/go-carbon/storage-schemas.conf
COPY storage-aggregation.conf /etc/go-carbon/storage-aggregation.conf

RUN mkdir -p /var/lib/graphite/whisper /var/lib/graphite/tagging

EXPOSE 2003 2004 48080

ENTRYPOINT ["/usr/bin/go-carbon"]
CMD ["-config", "/etc/go-carbon/go-carbon.conf"]
