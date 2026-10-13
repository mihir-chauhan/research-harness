#!/bin/sh
# The deployed shape on one machine with Docker: the site in its own container (Dockerfile), the executor in
# another (Dockerfile.agents, started the way deploy/box/up.sh starts it), a token between them, the demo
# backend. One study goes through the site's own addresses from idea to paper. Nothing is published to the host
# but the site's port on loopback.
#
#   sh loadtest/two_containers.sh            # builds both images first; SKIP_BUILD=1 to reuse stemma-site:test / stemma-agents:test
set -eu
cd "$(dirname "$0")/.."
SITE_IMG="${SITE_IMG:-stemma-site:test}"; BOX_IMG="${BOX_IMG:-stemma-agents:test}"; PORT="${PORT:-8791}"
if [ "${SKIP_BUILD:-0}" != 1 ]; then
  docker build -q -f Dockerfile -t "$SITE_IMG" . >/dev/null
  docker build -q -f Dockerfile.agents -t "$BOX_IMG" . >/dev/null
fi
TOKEN=$(python3 -c "import secrets; print(secrets.token_urlsafe(48))")
HASH=$(printf %s "$TOKEN" | shasum -a 256 | cut -d' ' -f1)
cleanup() { docker rm -f stemma-smoke-site stemma-smoke-box >/dev/null 2>&1 || true; docker network rm stemma-smoke >/dev/null 2>&1 || true; rm -f "$JAR"; }
JAR=$(mktemp); trap cleanup EXIT
cleanup; JAR=$(mktemp)
docker network create stemma-smoke >/dev/null
docker run -d --name stemma-smoke-site --network stemma-smoke -p "127.0.0.1:$PORT:8787" \
  -e RH_AGENT=mock -e RH_EXECUTOR=remote -e RH_EXECUTOR_TOKEN_SHA256="$HASH" -e RH_AUTO_START=1 -e RH_MAX_JOBS=2 \
  -e RH_DEV_LOGIN=0 -e RH_MIN_PAGES=1 -e RH_RATE_WRITE=0 -e RH_RATE_READ=0 \
  "$SITE_IMG" python -m rhweb.cli serve --host 0.0.0.0 --port 8787 >/dev/null
# the executor: a control group for its runs when this Docker host has one to hand over (deploy/box/setup.sh makes it on a real box)
CG=""; [ -d /sys/fs/cgroup/stemma-runs ] && CG="--cgroupns=host -v /sys/fs/cgroup/stemma-runs:/cgroup-runs:rw -e RH_CGROUP_ROOT=/cgroup-runs"
# shellcheck disable=SC2086
docker run -d --name stemma-smoke-box --network stemma-smoke $CG \
  -e RH_AGENT=mock -e RH_SITE_URL=http://stemma-smoke-site:8787 -e RH_EXECUTOR_INSECURE=1 -e RH_EXECUTOR_TOKEN="$TOKEN" \
  -e RH_EXECUTOR_NAME=smoke-box -e RH_MAX_JOBS=2 -e RH_MIN_PAGES=1 \
  "$BOX_IMG" /app/deploy/executor.sh >/dev/null
B="http://127.0.0.1:$PORT"
for _ in $(seq 1 60); do curl -fsS -m 2 "$B/healthz" >/dev/null 2>&1 && break; sleep 1; done
curl -fsS -m 5 "$B/healthz" >/dev/null || { echo "FAIL: the site did not start"; docker logs --tail 30 stemma-smoke-site; exit 1; }
j() { python3 -c "import json,sys; d=json.load(sys.stdin); print($1)"; }
[ "$(curl -s -o /dev/null -w '%{http_code}' -X POST "$B/internal/executor/claim" -H 'Content-Type: application/json' -d '{"executor":"x"}')" = 404 ] \
  || { echo "FAIL: the executor's address answered without the token"; exit 1; }
# an account and its signed-in browser, written into the site container's own database (the site has no sign-in bypass)
COOKIE=$(docker exec -i stemma-smoke-site python - <<'PY'
import base64, json
from itsdangerous import TimestampSigner
from rhweb import billing, security
from rhweb.config import load_settings
from rhweb.db import DB, now
s = load_settings(); db = DB(s.db_path)
uid = db.run("INSERT INTO users(login, name, auth, created) VALUES (?,?,?,?)", ("smoke", "Smoke Test", "github", now()))
billing.Ledger(db).grant_signup(uid, 5000)
sid = security.Sessions(db).open(uid, "github")
print(TimestampSigner(s.session_secret).sign(base64.b64encode(json.dumps({"sid": sid}).encode())).decode())
PY
)
printf '127.0.0.1\tFALSE\t/\tFALSE\t0\trh_session\t%s\n' "$COOKIE" > "$JAR"
PID=$(curl -s -b "$JAR" -X POST "$B/api/projects" -H 'Content-Type: application/json' \
  -d '{"seed":"Is momentum more robust than plain gradient descent to ill-conditioned least squares problems?"}' | j 'd["id"]')
echo "study $PID"
state() { curl -s -b "$JAR" "$B/api/projects/$PID"; }
for _ in $(seq 1 120); do [ "$(state | j 'd["status"]')" = awaiting_answers ] && break; sleep 1; done
ANS=$(state | j 'json.dumps({"answers": {q["id"]: q["options"][0] for q in d["questions"]["questions"]}})')
curl -s -b "$JAR" -X POST "$B/api/projects/$PID/answers" -H 'Content-Type: application/json' -d "$ANS" | j '"answers accepted, queued:", d.get("queued")'
echo "the page is closed now; nothing polls on the person's behalf"
END=$(( $(date +%s) + ${TIMEOUT:-1800} )); ST=queued
while [ "$(date +%s)" -lt "$END" ]; do
  ST=$(state | j 'd["status"]'); case "$ST" in done|failed|cancelled) break;; esac; sleep 5
done
echo "queue: $(curl -s "$B/api/queue")"
echo "executor: $(docker logs stemma-smoke-box 2>&1 | grep -E 'per-run limits|executor smoke-box' | tail -2 | tr '\n' ' ')"
if [ "$ST" != done ]; then echo "FAIL: the study ended $ST: $(state | j 'd.get("error")')"; docker logs --tail 40 stemma-smoke-box; exit 1; fi
BYTES=$(curl -s -b "$JAR" "$B/p/$PID/paper.pdf" | wc -c | tr -d ' ')
[ "$BYTES" -gt 10000 ] || { echo "FAIL: no paper came back ($BYTES bytes)"; exit 1; }
LEFT=$(docker exec stemma-smoke-box sh -c 'ls /data/workspaces/*/ 2>/dev/null | wc -l' | tr -d ' ')
echo "PASS: study $PID ran on the executor container and its paper ($BYTES bytes) is served by the site container; folders left on the executor: $LEFT"
