FROM docker.io/library/python:3.11-slim-bookworm@sha256:ef56ae98435cc40d8a27020b0b32a9941515acd5840f0fba34858bb34dd362d1

ARG GRAPHITE_API_REF=00a0e5bae2c03b9b824b6e22341525ef7ee0a91c

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    GRAPHITE_API_CONFIG=/etc/graphite-api.yaml

RUN apt-get -o APT::Sandbox::User=root update \
    && apt-get -o APT::Sandbox::User=root install -y --no-install-recommends ca-certificates git libcairo2 \
    && rm -rf /var/lib/apt/lists/*

# Dependencies are pinned to the versions verified with the pinned graphite-api
# 1.1.3 source. Flask 2.0.x is required because graphite-api 1.1.3 reads
# request.json on GET requests, which Flask >= 2.1 rejects with HTTP 415.
# tzlocal 2.1 is required because graphite-api 1.1.3 reads
# get_localzone().zone, which tzlocal >= 4 no longer exposes.
RUN python -m pip install --no-cache-dir \
        "Flask==2.0.3" \
        "Werkzeug==2.0.3" \
        "Jinja2==3.0.3" \
        "MarkupSafe==2.1.5" \
        "itsdangerous==2.0.1" \
        "click==8.0.4" \
        "blinker==1.9.0" \
        "PyYAML==6.0.5" \
        "cairocffi==1.7.1" \
        "pyparsing==3.3.4" \
        "pytz==2026.6" \
        "six==1.17.0" \
        "structlog==26.1.0" \
        "tzlocal==2.1" \
        "gunicorn==23.0.0"

RUN git clone https://github.com/brutasse/graphite-api.git /src/graphite-api \
    && git -C /src/graphite-api checkout --detach "${GRAPHITE_API_REF}" \
    && python -m pip install --no-cache-dir --no-deps /src/graphite-api \
    && rm -rf /src/graphite-api

COPY graphite-api.yaml /etc/graphite-api.yaml
COPY entrypoint.sh /usr/local/bin/graphite-api-entrypoint
RUN chmod +x /usr/local/bin/graphite-api-entrypoint \
    && useradd --system --uid 10001 --no-create-home graphite-api \
    && mkdir -p /var/lib/graphite/whisper \
    && chown -R graphite-api:graphite-api /var/lib/graphite

USER graphite-api
EXPOSE 8000/tcp
ENTRYPOINT ["/usr/local/bin/graphite-api-entrypoint"]
