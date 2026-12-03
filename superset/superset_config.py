"""Superset settings for the Kindling reference stack (single container, read-only DuckDB)."""

import os
from pathlib import Path

# The key that signs sessions. The value Kindling used to default to is public (it's in the
# repository), so it would let anyone forge an admin session: refuse it. Without a key in the
# environment, entrypoint.sh generates one on first boot and keeps it in the superset_home volume.
_PUBLISHED_DEFAULT = "kindling-local-dev-only-change-me"
SECRET_KEY = (
    os.environ.get("SUPERSET_SECRET_KEY") or Path("/app/superset_home/secret_key").read_text().strip()
)
if SECRET_KEY == _PUBLISHED_DEFAULT:
    raise RuntimeError(
        "SUPERSET_SECRET_KEY is Kindling's old published default; unset it or set a random value"
    )
# Only set while entrypoint.sh re-encrypts an install made with the old default key.
if os.environ.get("KINDLING_PREVIOUS_SECRET_KEY"):
    PREVIOUS_SECRET_KEY = os.environ["KINDLING_PREVIOUS_SECRET_KEY"]
SQLALCHEMY_DATABASE_URI = "sqlite:////app/superset_home/superset.db?check_same_thread=false"

# No Celery or Redis: simple in-process caching is plenty for a demo-sized warehouse.
CACHE_CONFIG = {"CACHE_TYPE": "SimpleCache", "CACHE_DEFAULT_TIMEOUT": 3600}
DATA_CACHE_CONFIG = CACHE_CONFIG
FILTER_STATE_CACHE_CONFIG = CACHE_CONFIG
EXPLORE_FORM_DATA_CACHE_CONFIG = CACHE_CONFIG

FEATURE_FLAGS = {
    "DASHBOARD_RBAC": False,
    "ENABLE_TEMPLATE_PROCESSING": False,
}

# The warehouse is synthetic and mounted read-only; allow file-based DuckDB URIs.
PREVENT_UNSAFE_DB_CONNECTIONS = False
ROW_LIMIT = 50000
SQLLAB_TIMEOUT = 120
SUPERSET_WEBSERVER_TIMEOUT = 120

# Anonymous, view-only dashboards (KINDLING_SUPERSET_PUBLIC=1, the default in stack/compose.yaml).
# Visitors get the "Public" role, which public_role.py limits to viewing Kindling's dashboards;
# signing in (admin) is only needed to edit.
if os.environ.get("KINDLING_SUPERSET_PUBLIC") == "1":
    AUTH_ROLE_PUBLIC = "Public"

TALISMAN_ENABLED = False
WTF_CSRF_ENABLED = True
