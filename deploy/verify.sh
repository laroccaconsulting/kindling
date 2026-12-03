#!/usr/bin/env bash
# Go-live verification for the hosted demo (deploy/RUNBOOK.md, item 7). Read-only: every request is
# a GET, or a write that must be refused.
#
#   deploy/verify.sh suture.<domain>     the hosted demo (origin.* and superset.* are derived)
#   deploy/verify.sh local               the local stack (SUTURE_PORTAL_PORT, default 8000)
#
# Needs curl, jq and `uv sync --group portal` (Playwright, for the portal smoke test). Exits
# non-zero if any check fails. Budget alerts can't be checked from here: confirm the test
# notification arrived by email.

set -uo pipefail

target=${1:?usage: deploy/verify.sh suture.<domain> | local}
cd "$(dirname "$0")/.." || exit 1

if [ "$target" = local ]; then
  portal="http://localhost:${SUTURE_PORTAL_PORT:-8000}"
  superset="http://localhost:${SUTURE_SUPERSET_PORT:-8088}"
  origin=""
  expect=${PORTAL_EXPECT:-data}
else
  portal="https://$target"
  superset="https://superset.$target"
  origin="origin.$target"
  expect=${PORTAL_EXPECT:-ecqm}
fi

failed=0
pass() { printf '  \033[32mok\033[0m    %s\n' "$1"; }
fail() { printf '  \033[31mFAIL\033[0m  %s\n' "$1"; failed=$((failed + 1)); }
skip() { printf '  skip  %s\n' "$1"; }
status() { curl -s -o /dev/null -w '%{http_code}' --max-time 30 "$@"; }
check() {  # check "description" "expected status[ or another]" curl-args...
  local what=$1 want=$2 got
  shift 2
  got=$(status "$@")
  if [[ " $want " == *" $got "* ]]; then pass "$what ($got)"; else fail "$what: expected $want, got $got"; fi
}

echo "FHIR through the portal ($portal/fhir)"
check "metadata" 200 "$portal/fhir/metadata"
# CloudFront refuses other methods at the edge (403); Caddy answers 405 behind it and locally.
check "POST Patient is refused" "403 405" -X POST -H 'Content-Type: application/fhir+json' \
  -d '{"resourceType":"Patient"}' "$portal/fhir/Patient"
check "DELETE is refused" "403 405" -X DELETE "$portal/fhir/Patient/does-not-exist"
if [ -n "$origin" ]; then
  check "\$everything is refused" 403 "$portal/fhir/Patient/x/\$everything"
  check "\$export is refused" 403 "$portal/fhir/\$export"
  valuesets=$(curl -sf --max-time 30 "$portal/fhir/ValueSet?_summary=count" | jq -r .total)
  if [ "$valuesets" = 0 ]; then pass "no ValueSets (no VSAC content)"; else fail "ValueSet total is '$valuesets', expected 0"; fi
  links=$(curl -sf --max-time 30 "$portal/fhir/Patient?_count=1" | jq -r '.link[]?.url' | head -1)
  case "$links" in
    "$portal/fhir"*) pass "Bundle links name the public site" ;;
    *) fail "Bundle link '$links' doesn't start with $portal/fhir" ;;
  esac
else
  skip "operations, ValueSets and links (the local HAPI holds eCQM content and isn't public)"
fi

echo "Edge"
if [ -n "$origin" ]; then
  check "http redirects to https" 301 "http://$target/"
  superset_url=$(curl -sf --max-time 30 "$portal/data/config.json" | jq -r '.superset_url // empty')
  if [ "$superset_url" = "$superset" ]; then pass "config.json names $superset"; else fail "config.json superset_url is '$superset_url', expected $superset"; fi
  check "origin refuses requests that skip CloudFront" 403 "https://$origin/fhir/metadata"
  for port in 8080 8088 5432 2019; do
    if curl -s -o /dev/null --connect-timeout 5 --max-time 8 "http://$origin:$port/"; then
      fail "port $port answers on the instance"
    else
      pass "port $port is closed on the instance"
    fi
  done
  check "Superset /health" 200 "$superset/health"
else
  skip "TLS, CloudFront origin secret and open ports (hosted demo only)"
fi

echo "Portal smoke test ($portal, PORTAL_EXPECT=$expect)"
if PORTAL_URL=$portal PORTAL_EXPECT=$expect uv run -q pytest portal/tests -p no:cacheprovider; then
  pass "portal pages"
else
  fail "portal smoke test"
fi

echo "Superset, as an anonymous visitor ($superset)"
if SUPERSET_URL=$superset uv run -q pytest superset/tests -p no:cacheprovider; then
  pass "view-only: dashboards load, writes, SQL Lab, Explore, CSV and file access refused"
else
  fail "anonymous Superset probes"
fi

echo
if [ "$failed" = 0 ]; then
  echo "All checks passed."
  if [ -n "$origin" ]; then
    echo "Still by hand: the AWS Budgets test notification arrived by email."
  fi
else
  echo "$failed check(s) failed."
  exit 1
fi
