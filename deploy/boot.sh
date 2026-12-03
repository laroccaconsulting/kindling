#!/usr/bin/env bash
# Bring the hosted demo's instance up from nothing, and keep it on the latest build.
#
#   deploy/boot.sh            first boot (user data runs this): install, restore, start
#   deploy/boot.sh refresh    every 10 minutes (systemd timer): restore if `latest` moved
#   deploy/boot.sh restore SHA   restore a given build now (rollbacks, debugging over SSM)
#
# The instance is stateless (ADR 0004). Everything comes from three places:
#   /etc/suture/config.env    non-secret settings, written by user data (deploy/terraform)
#   SSM Parameter Store       secrets, under $SUTURE_SSM_PREFIX
#   s3://$SUTURE_ARTIFACTS_BUCKET/latest           the build to serve (a commit sha)
#   s3://$SUTURE_ARTIFACTS_BUCKET/builds/<sha>/    hapi.pgdump, suture.duckdb.zst, SHA256SUMS
#
# Runs as root on Amazon Linux 2023 (arm64, or x86_64 for the t3a fallback).

set -euo pipefail

# shellcheck source=/dev/null
source /etc/suture/config.env
: "${SUTURE_ARTIFACTS_BUCKET:?}" "${SUTURE_PUBLIC_HOST:?}" "${SUTURE_ORIGIN_HOST:?}"
: "${SUTURE_SUPERSET_HOST:?}" "${SUTURE_ACME_EMAIL:?}" "${SUTURE_SSM_PREFIX:?}"
export AWS_DEFAULT_REGION="${SUTURE_REGION:?}"

HOME_DIR=/opt/suture
REPO="$HOME_DIR/repo"
ENV_FILE="$HOME_DIR/suture.env"
S3="s3://$SUTURE_ARTIFACTS_BUCKET"
COMPOSE_VERSION=v5.8.1
BUILDX_VERSION=v0.39.1

log() { echo "[suture $(date -u +%H:%M:%S)] $*"; }
die() { log "ERROR: $*"; exit 1; }
compose() { docker compose -f "$REPO/deploy/compose.prod.yaml" --env-file "$ENV_FILE" "$@"; }

# --- Instance setup (first boot only) -----------------------------------------------------------

imds() {
  local token
  token=$(curl -sf -X PUT http://169.254.169.254/latest/api/token -H "X-aws-ec2-metadata-token-ttl-seconds: 60")
  curl -sf -H "X-aws-ec2-metadata-token: $token" "http://169.254.169.254/latest/meta-data/$1"
}

# The Elastic IP that origin.suture.<domain> and superset.suture.<domain> point at. A replacement
# instance takes it over from the one that was interrupted.
attach_address() {
  [ -n "${SUTURE_EIP_ALLOCATION_ID:-}" ] || return 0
  log "Attaching Elastic IP $SUTURE_EIP_ALLOCATION_ID"
  aws ec2 associate-address --allocation-id "$SUTURE_EIP_ALLOCATION_ID" \
    --instance-id "$(imds instance-id)" --allow-reassociation >/dev/null
}

add_swap() {
  [ -f /swapfile ] && return 0
  log "Adding 2 GB of swap"
  dd if=/dev/zero of=/swapfile bs=1M count=2048 status=none
  chmod 600 /swapfile
  mkswap /swapfile >/dev/null
  swapon /swapfile
  echo "/swapfile none swap sw 0 0" >> /etc/fstab
}

# Fetch a pinned binary and check it against the hash recorded here.
fetch_pinned() {
  local url=$1 sha=$2 dest=$3
  curl -sfL "$url" -o "$dest.tmp"
  echo "$sha  $dest.tmp" | sha256sum -c --quiet - || die "checksum mismatch for $url"
  chmod 755 "$dest.tmp"
  mv "$dest.tmp" "$dest"
}

install_docker() {
  log "Installing Docker, Compose $COMPOSE_VERSION and buildx $BUILDX_VERSION"
  dnf install -y -q docker git zstd jq
  local plugins=/usr/libexec/docker/cli-plugins compose_sha buildx_sha arch
  case "$(uname -m)" in
    aarch64)
      arch=aarch64 barch=arm64
      compose_sha=e169103deb35aa6633a78eca0a2a0658275d573dd689a33c839c71badfa00cce
      buildx_sha=05c88e0f9152825e609a1cdb391faf14d5f94d23d071eaecb87bae69d98da8b8 ;;
    x86_64)
      arch=x86_64 barch=amd64
      compose_sha=cf2713394ca63900da5d00e0be12045634cea93a504e1ab2f2ae24eed7f2d359
      buildx_sha=903090816da68f8bc1a2ff5346dd163a5adacfce4548d003c75df42cd47a9bf4 ;;
    *) die "unsupported architecture $(uname -m)" ;;
  esac
  mkdir -p "$plugins"
  fetch_pinned "https://github.com/docker/compose/releases/download/$COMPOSE_VERSION/docker-compose-linux-$arch" \
    "$compose_sha" "$plugins/docker-compose"
  fetch_pinned "https://github.com/docker/buildx/releases/download/$BUILDX_VERSION/buildx-$BUILDX_VERSION.linux-$barch" \
    "$buildx_sha" "$plugins/docker-buildx"
  systemctl enable --now docker
}

ssm() {
  aws ssm get-parameter --with-decryption --name "$SUTURE_SSM_PREFIX/$1" --query Parameter.Value --output text
}

# Settings for compose.prod.yaml. Secrets come from SSM; the database password is made per
# instance (Postgres is only reachable on the Docker network, and the database is rebuilt from the
# dump on every boot anyway).
write_env() {
  log "Writing $ENV_FILE"
  local db_password
  db_password=$(openssl rand -hex 24)
  (
    umask 077
    cat > "$ENV_FILE.tmp" <<EOF
SUTURE_HOME=$HOME_DIR
SUTURE_PUBLIC_HOST=$SUTURE_PUBLIC_HOST
SUTURE_ORIGIN_HOST=$SUTURE_ORIGIN_HOST
SUTURE_SUPERSET_HOST=$SUTURE_SUPERSET_HOST
SUTURE_ACME_EMAIL=$SUTURE_ACME_EMAIL
SUTURE_DB_PASSWORD=$db_password
SUTURE_ORIGIN_SECRET=$(ssm origin-secret)
SUTURE_SUPERSET_SECRET=$(ssm superset-secret)
SUTURE_SUPERSET_ADMIN_PASSWORD=$(ssm superset-admin-password)
EOF
    mv "$ENV_FILE.tmp" "$ENV_FILE"
  )
}

install_timer() {
  log "Installing the refresh timer"
  cat > /etc/systemd/system/suture-refresh.service <<EOF
[Unit]
Description=Restore the latest Suture build if it changed
After=docker.service

[Service]
Type=oneshot
ExecStart=/usr/bin/flock -n /run/suture.lock $REPO/deploy/boot.sh refresh
EOF
  cat > /etc/systemd/system/suture-refresh.timer <<'EOF'
[Unit]
Description=Check for a new Suture build every 10 minutes

[Timer]
OnBootSec=10min
OnUnitActiveSec=10min

[Install]
WantedBy=timers.target
EOF
  systemctl daemon-reload
  systemctl enable --now suture-refresh.timer
}

# --- Certificates -------------------------------------------------------------------------------
# Let's Encrypt issues at most 5 identical certificates a week, and every spot replacement would
# ask for new ones. Keep Caddy's data in the (private) artifacts bucket instead.

restore_certs() {
  mkdir -p "$HOME_DIR/caddy-data"
  if aws s3 cp --quiet "$S3/caddy/caddy-data.tar.gz" /tmp/caddy-data.tar.gz 2>/dev/null; then
    log "Restoring Caddy's certificates from S3"
    tar -xzf /tmp/caddy-data.tar.gz -C "$HOME_DIR/caddy-data"
    rm -f /tmp/caddy-data.tar.gz
  fi
}

save_certs() {
  local digest_file="$HOME_DIR/caddy-data.sha256" now
  [ -d "$HOME_DIR/caddy-data/caddy/certificates" ] || return 0
  now=$(tar -C "$HOME_DIR/caddy-data" -cf - caddy/certificates | sha256sum | cut -d' ' -f1)
  [ "$now" = "$(cat "$digest_file" 2>/dev/null)" ] && return 0
  log "Saving Caddy's certificates to S3"
  tar -C "$HOME_DIR/caddy-data" -czf /tmp/caddy-data.tar.gz .
  aws s3 cp --quiet --sse AES256 /tmp/caddy-data.tar.gz "$S3/caddy/caddy-data.tar.gz"
  rm -f /tmp/caddy-data.tar.gz
  echo "$now" > "$digest_file"
}

# --- Builds -------------------------------------------------------------------------------------

latest_sha() {
  aws s3 cp --quiet "$S3/latest" - 2>/dev/null | tr -d '[:space:]'
}

# The deploy files (this script, compose.prod.yaml, Caddyfile, superset/) at the build's commit.
checkout() {
  local sha=$1
  if [ ! -d "$REPO/.git" ]; then
    git clone --quiet --filter=blob:none "${SUTURE_REPO_URL:-https://github.com/laroccaconsulting/suture.git}" "$REPO"
  fi
  git -C "$REPO" fetch --quiet --depth 1 origin "$sha"
  git -C "$REPO" checkout --quiet --detach "$sha"
}

download() {
  local sha=$1 dir="$HOME_DIR/build.new"
  log "Downloading build $sha"
  rm -rf "$dir"
  mkdir -p "$dir"
  for f in hapi.pgdump suture.duckdb.zst SHA256SUMS; do
    aws s3 cp --quiet "$S3/builds/$sha/$f" "$dir/$f"
  done
  (cd "$dir" && sha256sum -c --quiet SHA256SUMS) || die "build $sha doesn't match its SHA256SUMS"
  rm -rf "$HOME_DIR/build"
  mv "$dir" "$HOME_DIR/build"
}

psql_hapi() {
  compose exec -T hapi-db psql -U hapi -d "${2:-hapi}" -tAc "$1"
}

restore_database() {
  log "Restoring the FHIR database"
  compose stop hapi 2>/dev/null || true
  compose up -d --wait hapi-db
  psql_hapi "DROP DATABASE IF EXISTS hapi WITH (FORCE)" postgres
  psql_hapi "CREATE DATABASE hapi OWNER hapi" postgres
  compose exec -T hapi-db pg_restore -U hapi -d hapi --no-owner --jobs 2 /restore/hapi.pgdump
  # The pipeline dumps before any VSAC content is loaded and checks it, but expanded value sets
  # are licensed: check again before HAPI serves anything.
  local valuesets
  valuesets=$(psql_hapi "SELECT count(*) FROM hfj_resource WHERE res_type = 'ValueSet'")
  [ "$valuesets" = 0 ] || die "the dump holds $valuesets ValueSets (possibly licensed VSAC content); not serving it"
}

restore_warehouse() {
  log "Unpacking the warehouse"
  mkdir -p "$HOME_DIR/warehouse"
  zstd -q -d -f "$HOME_DIR/build/suture.duckdb.zst" -o "$HOME_DIR/warehouse/suture.duckdb.new"
  mv "$HOME_DIR/warehouse/suture.duckdb.new" "$HOME_DIR/warehouse/suture.duckdb"
}

# Ask a service on the Docker network, from the Caddy container (it has wget).
inside() {
  compose exec -T caddy wget -qO- "$1"
}

wait_healthy() {
  log "Waiting for HAPI and Superset"
  local i
  for i in $(seq 60); do
    if inside http://hapi:8080/fhir/metadata >/dev/null 2>&1 \
      && inside http://superset:8088/health >/dev/null 2>&1; then
      break
    fi
    [ "$i" = 60 ] && die "HAPI or Superset didn't become healthy in 10 minutes"
    sleep 10
  done
  local valuesets
  valuesets=$(inside 'http://hapi:8080/fhir/ValueSet?_summary=count' | jq .total)
  if [ "$valuesets" != 0 ]; then
    compose stop caddy
    die "HAPI serves $valuesets ValueSets; stopped Caddy so nothing is public"
  fi
  log "Healthy: FHIR metadata, Superset /health, 0 ValueSets"
}

restore() {
  local sha=$1
  checkout "$sha"
  download "$sha"
  compose build --quiet
  restore_database
  restore_warehouse
  compose up -d --remove-orphans
  # The warehouse file was replaced underneath Superset.
  compose restart superset
  wait_healthy
  echo "$sha" > "$HOME_DIR/current"
  save_certs
  log "Serving build $sha"
}

# --- Entry points -------------------------------------------------------------------------------

first_boot() {
  mkdir -p "$HOME_DIR"
  attach_address
  add_swap
  install_docker
  write_env
  restore_certs
  install_timer
  local sha
  sha=$(latest_sha)
  if [ -z "$sha" ]; then
    log "No build published yet ($S3/latest is missing); the refresh timer will pick one up."
    return 0
  fi
  restore "$sha"
}

refresh() {
  local sha
  sha=$(latest_sha)
  [ -n "$sha" ] || { log "No build published yet"; return 0; }
  if [ "$sha" = "$(cat "$HOME_DIR/current" 2>/dev/null)" ]; then
    save_certs  # Caddy renews certificates on its own; keep the S3 copy current.
    return 0
  fi
  log "New build: $sha"
  # Run the restore with the new build's own copy of this script.
  checkout "$sha"
  exec "$REPO/deploy/boot.sh" restore "$sha"
}

case "${1:-boot}" in
  boot) first_boot ;;
  refresh) refresh ;;
  restore) restore "${2:?usage: boot.sh restore SHA}" ;;
  *) die "usage: boot.sh [boot|refresh|restore SHA]" ;;
esac
