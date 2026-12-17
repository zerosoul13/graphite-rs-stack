FROM docker.io/library/python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    GRAPHITE_WEB_URL=http://graphite-web:8000 \
    LISTEN_ADDR=0.0.0.0:8000 \
    METRICS_LISTEN_ADDR=0.0.0.0:9113 \
    PROBE_PATH=/version

WORKDIR /app
COPY exporter.py /app/exporter.py

USER 65534:65534
EXPOSE 8000 9113

HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=5 \
    CMD ["python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9113/healthz', timeout=2)"]

CMD ["python3", "/app/exporter.py"]
