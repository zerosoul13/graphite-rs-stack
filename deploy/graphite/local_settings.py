import os

GRAPHITE_ROOT = os.environ.get("GRAPHITE_ROOT", "/opt/graphite")
STORAGE_DIR = os.environ.get("GRAPHITE_STORAGE_DIR", "/var/lib/graphite")
STATIC_ROOT = os.path.join(GRAPHITE_ROOT, "static")
CONF_DIR = os.environ.get("GRAPHITE_CONF_DIR", os.path.join(GRAPHITE_ROOT, "conf"))

SECRET_KEY = os.environ.get("GRAPHITE_SECRET_KEY", "brownfield-demo-only-not-a-secret")
DEBUG = False
ALLOWED_HOSTS = ["*"]
TIME_ZONE = "UTC"

GRAPHITE_API_URL = os.environ.get("GRAPHITE_API_URL", "http://graphite-api:8080").rstrip("/")

# graphite-web's RemoteFinder asks the Rust Graphite API for msgpack responses.
CLUSTER_SERVERS = [GRAPHITE_API_URL + "?format=msgpack"]
STORAGE_FINDERS = ("graphite.finders.remote.RemoteFinder",)

USE_WORKER_POOL = True
POOL_MAX_WORKERS = 4
FIND_TIMEOUT = 10.0
FETCH_TIMEOUT = 10.0
FIND_CACHE_DURATION = 2
DEFAULT_CACHE_DURATION = 0
REMOTE_RETRY_DELAY = 2.0
REMOTE_STORE_FORWARD_HEADERS = ["X-Grafana-Org-Id", "X-Dashboard-Id", "X-Panel-Id"]
CARBONLINK_HOSTS = []

