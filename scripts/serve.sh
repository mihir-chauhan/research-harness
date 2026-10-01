#!/usr/bin/env bash
# Run the platform on this machine and expose it through a free Cloudflare quick tunnel.
#   scripts/serve.sh start | stop | status | url | restart
# Settings come from $RH_DATA_DIR/platform.env (KEY=VALUE lines; see docs/DEPLOY.md).
# The quick-tunnel URL changes whenever the tunnel restarts; `url` prints the current one.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
export RH_DATA_DIR="${RH_DATA_DIR:-$ROOT/data}"
export RH_PORT="${RH_PORT:-8787}"
RUN="$RH_DATA_DIR/run"
mkdir -p "$RUN"
if [ -f "$RH_DATA_DIR/platform.env" ]; then set -a; . "$RH_DATA_DIR/platform.env"; set +a; fi
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"

alive() { [ -f "$1" ] && kill -0 "$(cat "$1")" 2>/dev/null; }

tunnel_url() { grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' "$RUN/tunnel.log" 2>/dev/null | tail -1; }

start() {
  if ! alive "$RUN/server.pid"; then
    nohup "$ROOT/.venv/bin/python" -m rhweb.cli serve --host 127.0.0.1 --port "$RH_PORT" >>"$RUN/server.log" 2>&1 &
    echo $! >"$RUN/server.pid"
  fi
  for _ in $(seq 1 60); do curl -fsS "http://127.0.0.1:$RH_PORT/healthz" >/dev/null 2>&1 && break; sleep 1; done
  curl -fsS "http://127.0.0.1:$RH_PORT/healthz" >/dev/null || { echo "server did not start; see $RUN/server.log"; exit 1; }
  if [ "${RH_TUNNEL:-1}" = "1" ] && ! alive "$RUN/tunnel.pid"; then
    command -v cloudflared >/dev/null || { echo "cloudflared not installed (brew install cloudflared)"; exit 1; }
    : >"$RUN/tunnel.log"
    nohup cloudflared tunnel --no-autoupdate --url "http://127.0.0.1:$RH_PORT" >>"$RUN/tunnel.log" 2>&1 &
    echo $! >"$RUN/tunnel.pid"
    for _ in $(seq 1 45); do [ -n "$(tunnel_url)" ] && break; sleep 1; done
  fi
  status
}

stop() {
  for n in tunnel server; do
    if alive "$RUN/$n.pid"; then kill "$(cat "$RUN/$n.pid")" 2>/dev/null || true; fi
    : >"${RUN:?}/${n:?}.pid"
  done
  echo stopped
}

status() {
  if alive "$RUN/server.pid"; then echo "server: up on http://127.0.0.1:$RH_PORT (pid $(cat "$RUN/server.pid"))"; else echo "server: down"; fi
  if alive "$RUN/tunnel.pid"; then echo "tunnel: $(tunnel_url)"; tunnel_url >"$RH_DATA_DIR/public_url.txt"; else echo "tunnel: down"; fi
}

case "${1:-status}" in
  start) start ;;
  stop) stop ;;
  restart) stop; start ;;
  status) status ;;
  url) tunnel_url ;;
  *) echo "usage: $0 start|stop|restart|status|url"; exit 2 ;;
esac
