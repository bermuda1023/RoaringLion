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
  echo "[1/4] Loading offline signed container archive: $ARCHIVE ..."
  docker load -i "$ARCHIVE"
else
  echo "[1/4] Pulling pre-compiled Kraken appliance containers ..."
  docker compose -f "$COMPOSE_FILE" pull
fi

# 2. Ensure Postgres is up (on-prem mode) and apply idempotent Alembic database migrations
echo "[2/4] Applying PostgreSQL schema migrations (Alembic head) ..."
if [[ "$MODE" == "onprem" ]]; then
  docker compose -f "$COMPOSE_FILE" up -d postgres
  sleep 4
fi
docker compose -f "$COMPOSE_FILE" run --rm api sh -c "cd /app/backend && alembic upgrade head"

# 3. Start API, Compute Worker(s), and Web Reverse Proxy
echo "[3/4] Starting Kraken ($MODE profile) ..."
docker compose -f "$COMPOSE_FILE" up -d

# 4. Verify health & enterprise license entitlement
PORT="$(grep -E '^KRAKEN_HTTP_PORT=' .env | cut -d= -f2 || true)"
PORT="${PORT:-8080}"
echo "[4/4] Verifying health and offline license status on http://127.0.0.1:${PORT} ..."
for i in {1..20}; do
  if curl -fsS "http://127.0.0.1:${PORT}/api/system/deployment-status" >/tmp/kraken_status.json 2>/dev/null; then
    cat /tmp/kraken_status.json
    echo ""
    rm -f /tmp/kraken_status.json
    echo "Kraken Enterprise deployment is LIVE at http://127.0.0.1:${PORT}"
    exit 0
  fi
  sleep 2
done

echo "WARNING: Services started, but /api/system/deployment-status did not respond within 40s. Check 'docker compose -f $COMPOSE_FILE logs'."
exit 1
