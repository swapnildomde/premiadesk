#!/usr/bin/env bash
# Keep PremiaDesk reachable on the public web via Cloudflare Tunnel.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"
PORT="${PORT:-8765}"
LOG_DIR="$ROOT/.deploy-logs"
mkdir -p "$LOG_DIR"

start_app() {
  if curl -sf "http://127.0.0.1:${PORT}/api/health" >/dev/null; then
    echo "[app] already healthy on :${PORT}"
    return 0
  fi
  echo "[app] starting uvicorn on :${PORT}"
  nohup .venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port "$PORT" --timeout-keep-alive 120 \
    >"$LOG_DIR/app.log" 2>&1 &
  echo $! >"$LOG_DIR/app.pid"
  for _ in $(seq 1 30); do
    curl -sf "http://127.0.0.1:${PORT}/api/health" >/dev/null && break
    sleep 0.5
  done
}

start_tunnel() {
  echo "[tunnel] starting cloudflared"
  # Print URL to a dedicated file as soon as it appears
  cloudflared tunnel --url "http://127.0.0.1:${PORT}" --no-autoupdate 2>&1 | tee "$LOG_DIR/tunnel.log" | while IFS= read -r line; do
    if [[ "$line" =~ https://[a-zA-Z0-9.-]+\.trycloudflare\.com ]]; then
      echo "${BASH_REMATCH[0]}" | tee "$LOG_DIR/public-url.txt"
    fi
  done
}

start_app
start_tunnel
