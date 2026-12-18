"""Graphite-web settings for the pinned oracle adapter (values come from env)."""

import os

STORAGE_DIR = os.environ["GW_STORAGE_DIR"]
WHISPER_DIR = os.environ["GW_WHISPER_DIR"]
CONF_DIR = os.environ["GW_CONF_DIR"]
TAGDB = "graphite.tags.localdatabase.LocalDatabaseTagDB"
TIME_ZONE = "UTC"
SECRET_KEY = "adversarial-corpus-only"
ALLOWED_HOSTS = ["*"]
DEFAULT_CACHE_DURATION = 0
FIND_CACHE_DURATION = 0
USE_WORKER_POOL = False
DEFAULT_XFILES_FACTOR = 0
