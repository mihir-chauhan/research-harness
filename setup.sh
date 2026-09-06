#!/usr/bin/env bash
# One-time setup for the research harness on any machine. Idempotent.
#   ./setup.sh            project-level install: /research works when Claude is started in this directory
#   ./setup.sh --global   also link the skills/agents into ~/.claude so /research works from any directory
set -euo pipefail
cd "$(dirname "$0")"
ROOT=$(pwd)

echo "== prerequisites"
command -v git >/dev/null || { echo "install git first"; exit 1; }
if ! command -v uv >/dev/null; then
  echo "installing uv"; curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi
command -v claude >/dev/null || echo "!! claude CLI not found on PATH; install Claude Code before using the harness"

echo "== rh CLI (global, editable -> edits to rh/ take effect immediately)"
uv tool install --editable "$ROOT" --force -q
export PATH="$HOME/.local/bin:$PATH"
command -v rh >/dev/null || { echo "!! ~/.local/bin is not on PATH; add: export PATH=\$HOME/.local/bin:\$PATH"; exit 1; }
echo "rh: $(command -v rh)"

echo "== LaTeX engine"
if ! command -v tectonic >/dev/null && ! command -v latexmk >/dev/null; then
  mkdir -p "$HOME/.local/bin"
  tmp=$(mktemp -d)
  if ( cd "$tmp" && curl --proto '=https' --tlsv1.2 -fsSL https://drop-sh.fullyjustified.net | sh ) 2>/dev/null; then
    mv "$tmp/tectonic" "$HOME/.local/bin/tectonic" && chmod +x "$HOME/.local/bin/tectonic"
  else
    echo "!! tectonic download failed; install with: sudo apt install texlive-full latexmk  (or cargo install tectonic)"
  fi
fi
command -v tectonic >/dev/null && echo "tectonic: $(tectonic --version)" || true
command -v latexmk  >/dev/null && echo "latexmk: available" || true

echo "== git identity + remote"
if [ -z "$(git config user.name)" ] || [ -z "$(git config user.email)" ]; then
  echo "!! git identity not set on this machine. The harness commits as the logged-in user, so run:"
  echo "   git config --global user.name  '<Your Name>'"
  echo "   git config --global user.email '<you@example.com>'"
fi
git remote get-url origin >/dev/null 2>&1 && echo "remote: $(git remote get-url origin)" || echo "no remote yet: rh git init --create <name>  (or --remote <url>)"
if ! git ls-remote --exit-code origin >/dev/null 2>&1; then
  echo "!! cannot reach the remote with this machine's credentials; log in (git credential helper, or GITHUB_TOKEN) before the harness tries to push"
fi

echo "== beads"
if command -v bd >/dev/null; then
  [ -d .beads ] || bd init --quiet 2>/dev/null || bd init 2>/dev/null || echo "(bd init skipped)"
else
  echo "(bd not installed; task tracking degrades to plain notes. Install: https://github.com/gastownhall/beads)"
fi

if [ "${1:-}" = "--global" ]; then
  echo "== user-level skills/agents (symlinks into ~/.claude)"
  mkdir -p "$HOME/.claude/skills" "$HOME/.claude/agents"
  for s in "$ROOT"/.claude/skills/*/; do ln -sfn "$s" "$HOME/.claude/skills/$(basename "$s")"; done
  for a in "$ROOT"/.claude/agents/*.md; do ln -sfn "$a" "$HOME/.claude/agents/$(basename "$a")"; done
  echo "linked $(ls "$ROOT"/.claude/skills | wc -l) skills, $(ls "$ROOT"/.claude/agents | wc -l) agents"
fi

echo
echo "Done. Start a NEW Claude Code session:  cd $ROOT && claude"
echo "Then:  /research <your research direction>     (or /research --project <slug> to resume)"
