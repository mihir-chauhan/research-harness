#!/usr/bin/env bash
# usage: run.sh <task> <seed> <metrics_json_out>
set -euo pipefail
TASK=$1; SEED=$2; OUT=$3
cd "$(dirname "$0")/repo"
# TODO: activate env and launch the baseline with $TASK and $SEED
# then write metrics with: python ../adapter.py <raw_output> "$OUT"
