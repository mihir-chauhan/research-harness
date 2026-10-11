#!/bin/sh
# Container entry point: the server on loopback, then the Cloudflare tunnel that is its only way in.
# Either one exiting ends the container, and the host starts a fresh one.
#   TUNNEL_TOKEN   token of the Cloudflare named tunnel (secret). RH_NO_TUNNEL=1 runs without one (local tests).
#   RH_DATA_DIR    the persistent disk: platform.db, library/, secrets.json
set -eu
PORT="${RH_PORT:-8787}"
mkdir -p "$RH_DATA_DIR"
# Codex's login, once: CODEX_AUTH_JSON (the content of an auth.json made by `codex login` elsewhere) is written to the
# platform's own folder when there is none yet. After the first start the variable can be deleted on the host.
if [ -n "${CODEX_AUTH_JSON:-}" ] && [ ! -s "$RH_DATA_DIR/agent-auth/codex/auth.json" ]; then
  mkdir -p "$RH_DATA_DIR/agent-auth/codex" && chmod 700 "$RH_DATA_DIR/agent-auth" "$RH_DATA_DIR/agent-auth/codex"
  ( umask 077; printf '%s' "$CODEX_AUTH_JSON" > "$RH_DATA_DIR/agent-auth/codex/auth.json" )
fi
unset CODEX_AUTH_JSON
if [ "${RH_NO_TUNNEL:-0}" != "1" ] && [ -z "${TUNNEL_TOKEN:-}" ]; then
  echo "TUNNEL_TOKEN is not set: the site would be unreachable. Set it, or RH_NO_TUNNEL=1 for a local test."; exit 1
fi
python -m rhweb.cli serve --host 127.0.0.1 --port "$PORT" &
server=$!
tunnel=
trap 'kill $server $tunnel 2>/dev/null; exit 143' TERM INT
for _ in $(seq 1 60); do curl -fsS -m 3 "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1 && break; sleep 1; done
curl -fsS -m 3 "http://127.0.0.1:$PORT/healthz" >/dev/null || { echo "the server did not start"; kill "$server" 2>/dev/null; exit 1; }
if [ "${RH_NO_TUNNEL:-0}" = "1" ]; then wait "$server"; exit $?; fi
# every hostname routed to this tunnel goes to the server; the token carries the tunnel's identity
# the token stays in the environment (cloudflared reads TUNNEL_TOKEN itself): an argument can be listed by every
# user in the container, and with Dockerfile.agents each study is one
cloudflared tunnel --no-autoupdate --url "http://127.0.0.1:$PORT" run &
tunnel=$!
# leave as soon as either is gone; every 30 s also ask the server itself
while kill -0 "$server" 2>/dev/null && kill -0 "$tunnel" 2>/dev/null; do
  sleep 30 & wait $! || true
  curl -fsS -m 10 "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1 || { sleep 10; curl -fsS -m 10 "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1 || { echo "the server stopped answering"; break; }; }
done
kill $server $tunnel 2>/dev/null || true
exit 1
