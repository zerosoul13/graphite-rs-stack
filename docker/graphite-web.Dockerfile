FROM docker.io/library/python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    GRAPHITE_ROOT=/opt/graphite \
    GRAPHITE_STORAGE_DIR=/var/lib/graphite \
    GRAPHITE_CONF_DIR=/opt/graphite/conf \
    GRAPHITE_SETTINGS_MODULE=graphite.local_settings \
    PYTHONPATH=/opt/graphite/webapp

RUN apt-get -o APT::Sandbox::User=root update \
 && apt-get -o APT::Sandbox::User=root install -y --no-install-recommends ca-certificates curl libcairo2 \
 && rm -rf /var/lib/apt/lists/*

RUN mkdir -p /opt/graphite \
 && curl -fsSL https://github.com/graphite-project/graphite-web/archive/refs/tags/1.2.1-pre2.tar.gz \
      | tar -xz --strip-components=1 -C /opt/graphite

RUN pip install --no-cache-dir \
      "Django>=4.2,<5" \
      django-tagging \
      pytz \
      "pyparsing>=2.3.0" \
      cairocffi \
      "urllib3<3" \
      six \
      "gunicorn==23.0.0"

RUN mkdir -p /opt/graphite/static /var/lib/graphite/log/webapp \
 && cp /opt/graphite/conf/graphTemplates.conf.example /opt/graphite/conf/graphTemplates.conf \
 && cp /opt/graphite/conf/dashboard.conf.example /opt/graphite/conf/dashboard.conf \
 && useradd --system --uid 10001 --no-create-home graphite \
 && chown -R graphite:graphite /opt/graphite /var/lib/graphite

COPY --chown=graphite:graphite deploy/graphite/local_settings.py /opt/graphite/webapp/graphite/local_settings.py

USER graphite
WORKDIR /opt/graphite/webapp
EXPOSE 8000/tcp

CMD ["sh", "-c", "python manage.py migrate --noinput && python manage.py collectstatic --noinput && exec gunicorn --bind 0.0.0.0:8000 --workers 2 --threads 4 --timeout 30 graphite.wsgi:application"]

