#!/bin/sh
set -eu

mkdir -p /opt/graphite/storage/log/webapp /var/lib/graphite/whisper
cd /opt/graphite/webapp

python manage.py migrate --noinput

exec gunicorn \
    --bind 0.0.0.0:80 \
    --workers 1 \
    --threads 4 \
    --timeout 30 \
    graphite.wsgi:application
