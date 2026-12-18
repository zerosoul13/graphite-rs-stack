# Local settings for the pinned graphite-web 1.1.10 Whisper baseline.
# Mirrors docs/contract oracle settings: UTC, no caches, no tag DB needed.
STORAGE_DIR = "/opt/graphite/storage"
WHISPER_DIR = "/var/lib/graphite/whisper"
CONF_DIR = "/opt/graphite/conf"
LOG_DIR = "/opt/graphite/storage/log/webapp"
TAGDB = "graphite.tags.localdatabase.LocalDatabaseTagDB"
TIME_ZONE = "UTC"
SECRET_KEY = "brownfield-showcase-baseline-only-not-a-secret"
ALLOWED_HOSTS = ["*"]
DEFAULT_XFILES_FACTOR = 0
AUTOCOMPRESS_GAPS_IN_DERIVATIVE_FUNCTIONS = False
DEFAULT_CACHE_DURATION = 0
FIND_CACHE_DURATION = 0
TAGDB_CACHE_DURATION = 0
CARBONLINK_HOSTS = []
USE_WORKER_POOL = True
POOL_MAX_WORKERS = 4
