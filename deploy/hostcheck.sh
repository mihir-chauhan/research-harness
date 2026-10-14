#!/bin/sh
# What does this host let the container do? Run as the start command of a throwaway service (a free one will do):
# it runs the jail's self-check and a few probes, then serves the report as plain text on $PORT.
# No data, no logins, no model: nothing here is worth keeping, delete the service afterwards.
mkdir -p /tmp/hostcheck
{
  date -u; echo "--- who"; id; uname -srm; nproc; grep -E 'MemTotal' /proc/meminfo
  echo "--- process"; grep -E 'CapEff|CapBnd|NoNewPrivs|Seccomp:' /proc/self/status
  echo "--- jail (rhweb/agent/jail.py)"; python -m rhweb.agent.jail --selfcheck
  echo "--- user namespaces (what Claude Code's and Codex's own sandboxes need)"
  unshare -U true 2>&1 && echo "unshare -U: yes" || echo "unshare -U: no"
  echo "--- tools"; claude --version; codex --version; tectonic --version
  echo "--- the model CLIs start for a study's user, who cannot read them"
  python -m rhweb.agent.jail -- claude --version 2>&1 | tail -1
  python -m rhweb.agent.jail -- codex --version 2>&1 | tail -1
  echo "--- limits of this host"; cat /proc/sys/fs/protected_hardlinks /proc/sys/fs/protected_symlinks 2>&1 | tr '\n' ' '; echo
  "$RH_PYTHON" -c "import numpy, scipy, pandas, matplotlib; print('experiment interpreter ok, numpy', numpy.__version__)"
  "$RH_PYTHON" -c "import torch; print('torch', torch.__version__)" 2>&1 | tail -1
  echo "--- a paper build as a study's user"
  d=$(mktemp -d); cp /app/deploy/texwarm.tex "$d/main.tex" 2>/dev/null
  ( cd "$d" && python -m rhweb.agent.jail --own "$d" -- tectonic main.tex >/dev/null 2>&1; ls -la "$d/main.pdf" 2>&1 )
  echo "--- done"
} > /tmp/hostcheck/index.txt 2>&1
cat /tmp/hostcheck/index.txt
exec python -m http.server "${PORT:-10000}" --bind 0.0.0.0 --directory /tmp/hostcheck
