#!/usr/bin/env bash
# init.sh - get the Kraken workbench to a known-good state before any new work.
set -euo pipefail
cd "$(dirname "$0")"

mkdir -p .harness

if ! python3 -c "import ensurepip" >/dev/null 2>&1; then
  echo "INIT FAILED: python3 venv support is missing (install python3.12-venv)."
  exit 1
fi

if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
fi

.venv/bin/python -m pip install --upgrade pip --quiet
.venv/bin/python -m pip install "maturin>=1.7,<2.0" --quiet
.venv/bin/python -m pip install -e "./backend[dev]" --quiet
# Optimised build. Without --release the kernel is 4x to 11x slower.
.venv/bin/maturin develop --release --locked --manifest-path engine/Cargo.toml

(
  cd backend
  PYTHONPATH=. ../.venv/bin/alembic upgrade head
)

(
  cd frontend
  if [ -f package-lock.json ]; then
    npm ci --silent
  else
    npm install --silent
  fi
)

stop_pidfile() {
  local pidfile="$1"
  if [ -f "$pidfile" ]; then
    local pid
    pid="$(cat "$pidfile" || true)"
    if [ -n "${pid}" ] && kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null || true
      sleep 1
      kill -9 "$pid" 2>/dev/null || true
    fi
    rm -f "$pidfile"
  fi
}

stop_pidfile .harness/api.pid
stop_pidfile .harness/dev.pid

# Developer flag: the local API serves without login. Without it (or a real
# KRAKEN_AUTH_MODE) every route but health answers 503.
export KRAKEN_DEV_NO_AUTH=1

PYTHONPATH=backend .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 \
  > .harness/api.log 2>&1 &
echo $! > .harness/api.pid

(
  cd frontend
  npm run dev -- --host 127.0.0.1 --port 5173
) > .harness/dev.log 2>&1 &
echo $! > .harness/dev.pid

api_ok=0
for i in $(seq 1 60); do
  if curl -fsS http://127.0.0.1:8000/api/health > /dev/null 2>&1; then
    api_ok=1
    break
  fi
  sleep 1
done
if [ "$api_ok" -ne 1 ]; then
  echo "INIT FAILED: API did not start on :8000, see .harness/api.log"
  exit 1
fi

ui_ok=0
for i in $(seq 1 60); do
  if curl -fsS http://127.0.0.1:5173/ > /dev/null 2>&1; then
    ui_ok=1
    break
  fi
  sleep 1
done
if [ "$ui_ok" -ne 1 ]; then
  echo "INIT FAILED: workbench did not start on :5173, see .harness/dev.log"
  exit 1
fi

(
  cd backend
  PYTHONPATH=. ../.venv/bin/pytest -q tests/test_health_optimizer_compute.py
) || { echo "INIT FAILED: smoke test is red. Fix this before new work."; exit 1; }

echo "INIT OK: API on :8000, workbench on :5173, health smoke green"
