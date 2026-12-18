FROM docker.io/library/python:3.9-slim-bookworm@sha256:a02e9c5406c416c504d6c9a1a306ff4080c3173f1008d192f953bd20382a2d5c

ARG WHISPER_VERSION=1.1.10
ARG WHISPER_SHA256=f6535b4e73766ea745606f8a9b16080efa69e5756cda5f7b9d1457dd9515d99a
ARG GRAPHITE_WEB_VERSION=1.1.10
ARG GRAPHITE_WEB_SHA256=1ac42a2871ea58b76b42aa3671affb87c7a92616e949bf1312fca831075a501b

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get -o APT::Sandbox::User=root update \
    && apt-get -o APT::Sandbox::User=root install -y --no-install-recommends ca-certificates curl libcairo2 \
    && rm -rf /var/lib/apt/lists/*

RUN python -m pip install --no-cache-dir \
        "pip==24.0" \
        "setuptools==69.5.1" \
        "wheel==0.43.0"

RUN python -m pip install --no-cache-dir \
        "Django==2.2.28" \
        "django-tagging==0.4.6" \
        "pytz==2024.2" \
        "pyparsing==2.4.7" \
        "six==1.16.0" \
        "sqlparse==0.5.5" \
        "urllib3==1.26.20" \
        "cairocffi==1.7.1" \
        "gunicorn==22.0.0" \
        "whitenoise==4.1.4"

RUN curl -fsSL \
        "https://github.com/graphite-project/whisper/archive/refs/tags/${WHISPER_VERSION}.tar.gz" \
        -o /tmp/whisper.tar.gz \
    && echo "${WHISPER_SHA256}  /tmp/whisper.tar.gz" | sha256sum -c - \
    && mkdir -p /tmp/whisper-src \
    && tar -xzf /tmp/whisper.tar.gz -C /tmp/whisper-src --strip-components=1 \
    && python -m pip install --no-cache-dir /tmp/whisper-src \
    && rm -rf /tmp/whisper.tar.gz /tmp/whisper-src

RUN curl -fsSL \
        "https://github.com/graphite-project/graphite-web/archive/refs/tags/${GRAPHITE_WEB_VERSION}.tar.gz" \
        -o /tmp/graphite-web.tar.gz \
    && echo "${GRAPHITE_WEB_SHA256}  /tmp/graphite-web.tar.gz" | sha256sum -c - \
    && mkdir -p /tmp/graphite-web-src /opt/graphite/webapp /opt/graphite/storage/log/webapp /var/lib/graphite/whisper \
    && tar -xzf /tmp/graphite-web.tar.gz -C /tmp/graphite-web-src --strip-components=1 \
    && cp -a /tmp/graphite-web-src/webapp/. /opt/graphite/webapp/ \
    && cp -a /tmp/graphite-web-src/conf /opt/graphite/conf \
    && rm -rf /tmp/graphite-web.tar.gz /tmp/graphite-web-src

COPY local_settings.py /opt/graphite/webapp/graphite/local_settings.py
COPY entrypoint.sh /usr/local/bin/graphite-web-entrypoint
RUN chmod +x /usr/local/bin/graphite-web-entrypoint

ENV GRAPHITE_ROOT=/opt/graphite \
    GRAPHITE_STORAGE_DIR=/opt/graphite/storage \
    GRAPHITE_CONF_DIR=/opt/graphite/conf \
    PYTHONPATH=/opt/graphite/webapp

EXPOSE 80

ENTRYPOINT ["/usr/local/bin/graphite-web-entrypoint"]
