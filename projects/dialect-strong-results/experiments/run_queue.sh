#!/bin/bash
# usage: run_queue.sh <jobs file> <parallel>
# jobs file lines: <kind> <name> <group> <task> <seed> <config>
cd "$(dirname "$0")/.."
run_one() { kind=$1; name=$2; group=$3; task=$4; seed=$5; cfg=$6
  m=results/metrics/${group}_${name}_${task}_s${seed}.json; mkdir -p results/metrics
  rh run --kind $kind --name "$name" --group $group --task $task --seed $seed --config $cfg --metrics-file $m -- /home/mihir/Data/DIALECT/.venv/bin/python method/train.py --task $task --seed $seed --config $cfg --out $m > /dev/null 2>&1
  echo "$(date +%H:%M) $name $task s$seed $(cat $m 2>/dev/null | head -c 120)"; }
export -f run_one
cat "$1" | xargs -P "$2" -L 1 bash -c 'run_one "$@"' _
