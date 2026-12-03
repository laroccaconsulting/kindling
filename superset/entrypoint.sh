#!/usr/bin/env bash
# Initialize Superset on first boot, import Suture's dashboards, then serve.
set -euo pipefail

# A random session-signing key, made once per install (superset_config.py reads it), unless
# SUPERSET_SECRET_KEY is set. Installs made with Suture's old published default key are
# re-encrypted with the new one.
key_file=/app/superset_home/secret_key
if [ -z "${SUPERSET_SECRET_KEY:-}" ] && [ ! -s "$key_file" ]; then
  (umask 077; python -c 'import secrets; print(secrets.token_urlsafe(48))' > "$key_file")
  if [ -f /app/superset_home/superset.db ]; then
    echo "Re-encrypting Superset's metadata with a new random key (was Suture's old default)."
    SUTURE_PREVIOUS_SECRET_KEY=suture-local-dev-only-change-me superset re-encrypt-secrets
  fi
fi

superset db upgrade
superset fab create-admin \
  --username admin --firstname Suture --lastname Admin \
  --email admin@example.com --password "${SUPERSET_ADMIN_PASSWORD:-admin}" || true
superset init

if [ -f "${SUTURE_DUCKDB_PATH:-/data/suture.duckdb}" ]; then
  python /app/suture/import_assets.py /app/suture/assets/suture
  if [ "${SUTURE_SUPERSET_PUBLIC:-}" = 1 ]; then
    python /app/suture/public_role.py
  fi
else
  echo "No warehouse at ${SUTURE_DUCKDB_PATH:-/data/suture.duckdb}; run \`suture run\` first. Skipping dashboard import."
fi

exec /app/docker/entrypoints/run-server.sh
