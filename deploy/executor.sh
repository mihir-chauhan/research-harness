#!/bin/sh
# Container entry point on an executor box (docs/EXECUTOR.md): no server, no tunnel; one process that calls the site.
set -eu
mkdir -p "$RH_DATA_DIR"
exec python -m rhweb.cli executor
