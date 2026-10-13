#!/bin/sh
# Build the agents image from a checkout of the repository and (re)start the executor. Run as root on the box:
#   sh /root/box/up.sh [git ref]        (default: main)
set -eu
REF="${1:-main}"
REPO="${STEMMA_REPO:-https://github.com/mihir-chauhan/research-harness.git}"
SRC=/opt/stemma/src
if [ -d "$SRC/.git" ]; then git -C "$SRC" fetch -q origin && git -C "$SRC" checkout -q "$REF" && git -C "$SRC" pull -q --ff-only origin "$REF" 2>/dev/null || true
else git clone -q "$REPO" "$SRC" && git -C "$SRC" checkout -q "$REF"; fi
docker build -q -f "$SRC/Dockerfile.agents" -t stemma-agents:latest "$SRC"
docker rm -f stemma-executor >/dev/null 2>&1 || true
# The runs' control group is the host's /sys/fs/cgroup/stemma-runs (deploy/box/setup.sh), mounted in: the executor gives
#   every run a child group with cpu.max, memory.max and pids.max. --cgroupns=host is what lets it move a run there.
#   No extra capability and no --privileged. No port is published: nothing here listens.
# --memory: the whole container may not take the machine either.
MEM_KB=$(awk '/MemTotal/ {print $2}' /proc/meminfo)
docker run -d --name stemma-executor --restart unless-stopped \
  --env-file /opt/stemma/executor.env -e RH_CGROUP_ROOT=/cgroup-runs \
  --cgroupns=host -v /sys/fs/cgroup/stemma-runs:/cgroup-runs:rw \
  -v stemma-exec-data:/data \
  --memory "$((MEM_KB * 85 / 100))k" --pids-limit 20000 \
  stemma-agents:latest /app/deploy/executor.sh
sleep 5
docker logs --tail 20 stemma-executor
