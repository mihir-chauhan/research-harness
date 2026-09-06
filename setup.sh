#!/usr/bin/env bash
# One-time setup for the research harness.
set -euo pipefail
cd "$(dirname "$0")"
echo "== python env"
command -v uv >/dev/null || { echo "install uv first: curl -LsSf https://astral.sh/uv/install.sh | sh"; exit 1; }
[ -d .venv ] || uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -e ".[dev]"
echo "== rh: $(.venv/bin/rh --help | head -1)"

echo "== LaTeX engine"
if ! command -v tectonic >/dev/null && ! command -v latexmk >/dev/null; then
  mkdir -p "$HOME/.local/bin"
  if command -v cargo >/dev/null; then
    cargo install tectonic --locked || true
  fi
  if ! command -v tectonic >/dev/null; then
    tmp=$(mktemp -d)
    ( cd "$tmp" && curl --proto '=https' --tlsv1.2 -fsSL https://drop-sh.fullyjustified.net | sh ) \
      && mv "$tmp/tectonic" "$HOME/.local/bin/tectonic" && chmod +x "$HOME/.local/bin/tectonic" \
      || echo "!! tectonic download failed; install with: sudo apt install texlive-full latexmk"
  fi
fi
command -v tectonic >/dev/null && echo "tectonic: $(tectonic --version)" || true
command -v latexmk  >/dev/null && echo "latexmk: available" || true

echo "== git + beads"
[ -d .git ] || git init -q
if command -v bd >/dev/null; then
  [ -d .beads ] || bd init --quiet 2>/dev/null || bd init 2>/dev/null || echo "(bd init skipped)"
fi

echo
echo "Done. Start a session with:  cd $(pwd) && claude"
echo "Then:  /research <your research direction>"
echo "Make sure the venv is on PATH in that shell:  export PATH=$(pwd)/.venv/bin:\$PATH  (settings.json also sets it)"
