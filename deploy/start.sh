#!/bin/sh
# Container entry point: the server on loopback, then the Cloudflare tunnel that is its only way in.
# Either one exiting ends the container, and the host starts a fresh one.
#   TUNNEL_TOKEN   token of the Cloudflare named tunnel (secret). RH_NO_TUNNEL=1 runs without one (local tests).
#   RH_DATA_DIR    the persistent disk: platform.db, library/, secrets.json
set -eu
PORT="${RH_PORT:-8787}"
mkdir -p "$RH_DATA_DIR"
if [ "${RH_NO_TUNNEL:-0}" != "1" ] && [ -z "${TUNNEL_TOKEN:-}" ]; then
  echo "TUNNEL_TOKEN is not set: the site would be unreachable. Set it, or RH_NO_TUNNEL=1 for a local test."; exit 1
fi
# Data from the old host: fetch an encrypted archive and put it on the disk, once per archive. The checksum of the
# last archive taken is kept in .seeded, so a restart does not take it again; a new archive (new checksum) REPLACES
# what it contains. Remove the three settings when the move is over.
#   RH_SEED_URL      where the archive is (tar.gz, encrypted with `openssl enc -aes-256-cbc -pbkdf2`)
#   RH_SEED_KEY      its passphrase (secret)      RH_SEED_SHA256   checksum of the encrypted file
if [ -n "${RH_SEED_URL:-}" ] && [ "$(cat "$RH_DATA_DIR/.seeded" 2>/dev/null || true)" != "$RH_SEED_SHA256" ]; then
  seed="$RH_DATA_DIR/.seed"; rm -rf "$seed"; mkdir -p "$seed/x"
  curl -fsSL -m 1800 -o "$seed/seed.enc" "$RH_SEED_URL"
  echo "$RH_SEED_SHA256  $seed/seed.enc" | sha256sum -c - >/dev/null
  openssl enc -d -aes-256-cbc -pbkdf2 -pass env:RH_SEED_KEY -in "$seed/seed.enc" | tar -xzf - -C "$seed/x"
  [ -f "$seed/x/platform.db" ] || { echo "the data archive has no platform.db"; exit 1; }
  rm -f "$RH_DATA_DIR/platform.db-wal" "$RH_DATA_DIR/platform.db-shm"
  for f in "$seed"/x/* "$seed"/x/.[!.]*; do
    [ -e "$f" ] || continue
    rm -rf "$RH_DATA_DIR/$(basename "$f")"; mv "$f" "$RH_DATA_DIR/"
  done
  echo "$RH_SEED_SHA256" > "$RH_DATA_DIR/.seeded"
  rm -rf "$seed"
  echo "data copied from the archive: $(du -sh "$RH_DATA_DIR" | cut -f1)"
fi
unset RH_SEED_KEY
python -m rhweb.cli serve --host 127.0.0.1 --port "$PORT" &
server=$!
tunnel=
trap 'kill $server $tunnel 2>/dev/null; exit 143' TERM INT
for _ in $(seq 1 60); do curl -fsS -m 3 "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1 && break; sleep 1; done
curl -fsS -m 3 "http://127.0.0.1:$PORT/healthz" >/dev/null || { echo "the server did not start"; kill "$server" 2>/dev/null; exit 1; }
if [ "${RH_NO_TUNNEL:-0}" = "1" ]; then wait "$server"; exit $?; fi
# every hostname routed to this tunnel goes to the server; the token carries the tunnel's identity
# cloudflared reads TUNNEL_TOKEN from the environment; as an argument it would be visible to every process here
cloudflared tunnel --no-autoupdate --url "http://127.0.0.1:$PORT" run &
tunnel=$!
# leave as soon as either is gone; every 30 s also ask the server itself
while kill -0 "$server" 2>/dev/null && kill -0 "$tunnel" 2>/dev/null; do
  sleep 30 & wait $! || true
  curl -fsS -m 10 "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1 || { sleep 10; curl -fsS -m 10 "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1 || { echo "the server stopped answering"; break; }; }
done
kill $server $tunnel 2>/dev/null || true
exit 1
