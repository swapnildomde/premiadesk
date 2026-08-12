#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LOG="$ROOT/.deploy-logs"
mkdir -p "$LOG"
PORT=8765
export PATH="/opt/homebrew/bin:$PATH"

ensure_app() {
  if ! curl -sf "http://127.0.0.1:${PORT}/api/health" >/dev/null; then
    cd "$ROOT"
    nohup .venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port "$PORT" --timeout-keep-alive 120 >"$LOG/app.log" 2>&1 &
    echo $! >"$LOG/app.pid"
    sleep 2
  fi
}

while true; do
  ensure_app
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] starting tunnel" | tee -a "$LOG/watchdog.log"
  # Run tunnel; extract URL continuously
  cloudflared tunnel --url "http://127.0.0.1:${PORT}" --no-autoupdate 2>&1 | tee "$LOG/tunnel.log" | while IFS= read -r line; do
    if [[ "$line" =~ (https://[a-zA-Z0-9.-]+\.trycloudflare\.com) ]]; then
      echo "${BASH_REMATCH[1]}" | tee "$LOG/public-url.txt"
    fi
  done || true
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] tunnel exited; restarting in 3s" | tee -a "$LOG/watchdog.log"
  sleep 3
done
