#!/bin/bash
# usage: run.sh <task> <seed> <metrics_out>  — in-repo port, runs through the harness wrapper
set -e
cd "/bin/../.."
/home/mihir/Data/DIALECT/.venv/bin/python method/train.py --task "" --seed "" --config experiments/configs/base__eccles_vq_k4.yaml --out ""
