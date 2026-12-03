#!/usr/bin/env bash
# Initialize Superset on first boot, import Kindling's dashboards, then serve.
set -euo pipefail

# A random session-signing key, made once per install (superset_config.py reads it), unless
# SUPERSET_SECRET_KEY is set. Installs made with Kindling's old published default key are
# re-encrypted with the new one.
key_file=/app/superset_home/secret_key
if [ -z "${SUPERSET_SECRET_KEY:-}" ] && [ ! -s "$key_file" ]; then
  (umask 077; python -c 'import secrets; print(secrets.token_urlsafe(48))' > "$key_file")
  if [ -f /app/superset_home/superset.db ]; then
    echo "Re-encrypting Superset's metadata with a new random key (was Kindling's old default)."
    KINDLING_PREVIOUS_SECRET_KEY=kindling-local-dev-only-change-me superset re-encrypt-secrets
  fi
fi

superset db upgrade
superset fab create-admin \
  --username admin --firstname Kindling --lastname Admin \
  --email admin@example.com --password "${SUPERSET_ADMIN_PASSWORD:-admin}" || true
superset init

if [ -f "${KINDLING_DUCKDB_PATH:-/data/kindling.duckdb}" ]; then
  python /app/kindling/import_assets.py /app/kindling/assets/kindling
  if [ "${KINDLING_SUPERSET_PUBLIC:-}" = 1 ]; then
    python /app/kindling/public_role.py
  fi
else
  echo "No warehouse at ${KINDLING_DUCKDB_PATH:-/data/kindling.duckdb}; run \`kindling run\` first. Skipping dashboard import."
fi

exec /app/docker/entrypoints/run-server.sh
