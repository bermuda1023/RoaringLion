#!/usr/bin/env bash
# Kraken Enterprise Customer Installer (On-Premise or Corporate Cloud VM)
# Runs inside the zero-source-code customer bundle distributed to licensed clients.
set -euo pipefail

MODE="${1:-onprem}"
if [[ "$MODE" != "onprem" && "$MODE" != "cloud" ]]; then
  echo "Usage: ./install.sh [onprem|cloud] [optional-offline-images.tar.gz]"
  exit 1
fi

ARCHIVE="${2:-}"
COMPOSE_FILE="docker-compose.${MODE}.yml"

if [[ ! -f ".env" ]]; then
  echo "ERROR: .env file not found. Copy .env.example to .env and set KRAKEN_LICENSE_KEY and database credentials first."
  exit 1
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "ERROR: Docker Engine is required (Docker 24+ with 'docker compose' plugin)."
  exit 1
fi

# 1. Air-gapped offline image import (when customer network has no external registry access)
if [[ -n "$ARCHIVE" ]]; then
  echo "[1/4] Loading offline container archive: $ARCHIVE ..."
  docker load -i "$ARCHIVE"
else
  echo "[1/4] Pulling pre-compiled Kraken appliance containers ..."
  docker compose -f "$COMPOSE_FILE" pull
fi

# 2. Ensure Postgres is healthy (on-prem mode) and apply idempotent Alembic database migrations
echo "[2/4] Applying PostgreSQL schema migrations (Alembic head) ..."
if [[ "$MODE" == "onprem" ]]; then
  docker compose -f "$COMPOSE_FILE" up -d --wait postgres
fi
docker compose -f "$COMPOSE_FILE" run --rm --no-deps api sh -c "cd /app/backend && alembic upgrade head"

# 3. Start API, Compute Worker(s), and Web Reverse Proxy
echo "[3/4] Starting Kraken ($MODE profile) ..."
docker compose -f "$COMPOSE_FILE" up -d

# 4. Verify health AND confirm offline license status is 'ok' (never claim LIVE on 'license_blocked')
PORT="$(grep -E '^KRAKEN_HTTP_PORT=' .env | cut -d= -f2 || true)"
PORT="${PORT:-8080}"
echo "[4/4] Verifying health and offline license status on http://127.0.0.1:${PORT} ..."
STATUS_JSON=""
for i in {1..25}; do
  if STATUS_JSON="$(curl -fsS "http://127.0.0.1:${PORT}/api/system/deployment-status" 2>/dev/null)"; then
    echo "${STATUS_JSON}"
    echo ""
    if echo "${STATUS_JSON}" | grep -Eq '"status"[[:space:]]*:[[:space:]]*"ok"'; then
      echo "Kraken Enterprise deployment is LIVE and LICENSED at http://127.0.0.1:${PORT}"
      exit 0
    fi
    echo "ERROR: Deployment started, but enterprise license check did NOT pass (see license.status above)."
    echo "Check KRAKEN_LICENSE_KEY in .env and re-run: docker compose -f ${COMPOSE_FILE} up -d api"
    exit 1
  fi
  sleep 2
done

echo "WARNING: Services started, but /api/system/deployment-status did not respond within 50s. Check 'docker compose -f $COMPOSE_FILE logs'."
exit 1
