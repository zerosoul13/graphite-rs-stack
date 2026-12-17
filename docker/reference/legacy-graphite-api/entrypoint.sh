#!/bin/sh
set -eu

mkdir -p /var/lib/graphite/whisper

exec gunicorn \
    --bind 0.0.0.0:8000 \
    --workers 1 \
    --threads 4 \
    --timeout 30 \
    graphite_api.app:app
