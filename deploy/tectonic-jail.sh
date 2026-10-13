#!/bin/sh
# `tectonic` for a study's user. The LaTeX files the image downloaded at build time are root's and read-only,
# so one study cannot change what another study's paper is built from. Each user works on a copy in its own
# home, made the first time it builds, and may add to that copy.
cache="${XDG_CACHE_HOME:-$HOME/.cache}/Tectonic"
if [ ! -d "$cache" ] && [ -d /opt/tectonic-cache ]; then
  mkdir -p "$(dirname "$cache")" && cp -a /opt/tectonic-cache "$cache" 2>/dev/null || true
fi
TECTONIC_CACHE_DIR="$cache" exec /opt/tectonic/tectonic "$@"
