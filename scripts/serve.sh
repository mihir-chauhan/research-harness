#!/usr/bin/env bash
# Run the platform on this machine and expose it through a free Cloudflare quick tunnel.
#   scripts/serve.sh start | stop | status | url | restart [all]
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

tunnel_url() { { grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' "$RUN/tunnel.log" 2>/dev/null || true; } | tail -1; }

start_tunnel() {
  if [ "${RH_TUNNEL:-1}" = "1" ] && ! alive "$RUN/tunnel.pid"; then
    command -v cloudflared >/dev/null || { echo "cloudflared not installed (brew install cloudflared)"; exit 1; }
    : >"$RUN/tunnel.log"
    nohup cloudflared tunnel --no-autoupdate --url "http://127.0.0.1:$RH_PORT" >>"$RUN/tunnel.log" 2>&1 &
    echo $! >"$RUN/tunnel.pid"
    echo "$RH_PORT" >"$RUN/tunnel.port"       # which port this tunnel exposes
    for _ in $(seq 1 45); do [ -n "$(tunnel_url)" ] && break; sleep 1; done
  fi
}

port_busy() { curl -s -o /dev/null -m 3 "http://127.0.0.1:$RH_PORT/" 2>/dev/null || nc -z 127.0.0.1 "$RH_PORT" 2>/dev/null; }

start() {
  # Before anything else, and above all before a public tunnel is pointed at the port: if our server is
  # not running, nobody else may be answering there.
  if ! alive "$RUN/server.pid" && port_busy; then
    # a tunnel of ours left over from an earlier run would now be serving that other process: take it down
    if alive "$RUN/tunnel.pid" && [ "$(cat "$RUN/tunnel.port" 2>/dev/null)" = "$RH_PORT" ]; then stop_one tunnel; fi
    echo "port $RH_PORT is already in use by another process; not starting (set RH_PORT to a free port)"; exit 1
  fi
  # a tunnel that points at another port than the one we are about to serve is of no use: replace it
  if alive "$RUN/tunnel.pid" && [ "$(cat "$RUN/tunnel.port" 2>/dev/null || echo "$RH_PORT")" != "$RH_PORT" ]; then stop_one tunnel; fi
  before_url="$(tunnel_url)"
  start_tunnel                    # before the server, so the server can be told its public address
  if [ "${RH_TUNNEL:-1}" = "1" ] && [ -n "$before_url" ] && [ "$before_url" != "$(tunnel_url)" ] && alive "$RUN/server.pid"; then
    stop_one server               # the tunnel came back with a new address: the server must learn it
  fi
  if ! alive "$RUN/server.pid"; then
    if [ "${RH_TUNNEL:-1}" = "1" ] && [ -n "$(tunnel_url)" ]; then
      # links, feeds and sign-in redirects use the tunnel address, never a client-sent Host header;
      # the session cookie is https-only because the site is reached through https
      export RH_PUBLIC_URL="${RH_PUBLIC_URL:-$(tunnel_url)}" RH_COOKIE_SECURE="${RH_COOKIE_SECURE:-1}"
    fi
    cd "$ROOT"                    # the server imports this checkout's code
    nohup "$ROOT/.venv/bin/python" -m rhweb.cli serve --host 127.0.0.1 --port "$RH_PORT" >>"$RUN/server.log" 2>&1 &
    echo $! >"$RUN/server.pid"
  fi
  for _ in $(seq 1 60); do curl -fsS "http://127.0.0.1:$RH_PORT/healthz" >/dev/null 2>&1 && break; sleep 1; done
  # the answer must come from the server we started: it has to be still running a few seconds later.
  # If it is not, the tunnel must not stay pointed at whatever else answers on the port.
  curl -fsS "http://127.0.0.1:$RH_PORT/healthz" >/dev/null || { stop_one tunnel; echo "server did not start; see $RUN/server.log"; exit 1; }
  sleep 3
  alive "$RUN/server.pid" || { stop_one tunnel; echo "port $RH_PORT is served by another process; ours exited (see $RUN/server.log)"; exit 1; }
  status
}

stop_one() {                      # stop one of ours by its recorded pid and wait until it is gone
  if alive "$RUN/$1.pid"; then
    pid="$(cat "$RUN/$1.pid")"
    # after a crash or reboot the recorded pid may belong to another program: only stop what is ours
    case "$(ps -o command= -p "$pid" 2>/dev/null)" in
      *rhweb.cli*|*cloudflared*) ;;
      *) echo "$1: pid $pid is not ours any more; clearing the stale record"; : >"${RUN:?}/${1:?}.pid"; return 0 ;;
    esac
    kill "$pid" 2>/dev/null || true
    # the server stops its study agents before it exits (their runs resume on the next start)
    for _ in $(seq 1 60); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
    kill -0 "$pid" 2>/dev/null && { echo "$1 (pid $pid) did not exit within 60 s"; exit 1; }
  fi
  : >"${RUN:?}/${1:?}.pid"
}

stop() {
  stop_one server
  stop_one tunnel
  echo stopped
}

status() {
  if alive "$RUN/server.pid"; then echo "server: up on http://127.0.0.1:$RH_PORT (pid $(cat "$RUN/server.pid"))"; else echo "server: down"; fi
  if alive "$RUN/tunnel.pid"; then echo "tunnel: $(tunnel_url)"; tunnel_url >"$RH_DATA_DIR/public_url.txt"; else echo "tunnel: down"; fi
}

case "${1:-status}" in
  start) start ;;
  stop) stop ;;
  restart) stop_one server; [ "${2:-}" = "all" ] && stop_one tunnel; start ;;   # keeps the tunnel (and its URL) unless "all"
  status) status ;;
  url) tunnel_url ;;
  *) echo "usage: $0 start|stop|restart [all]|status|url"; exit 2 ;;
esac
