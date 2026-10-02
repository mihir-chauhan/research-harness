#!/usr/bin/env bash
# End-to-end self-test of the rh plumbing with synthetic data. Creates projects/selftest and removes it.
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="$PWD/.venv/bin:$HOME/.local/bin:$PATH"
# this checkout's own code, whatever the environment's installed `rh` points at
rh() { python -m rh.cli "$@"; }
export RH_PROJECT=selftest
rm -rf projects/selftest
rh init selftest --direction "self-test of the harness plumbing" >/dev/null
P=projects/selftest

# manifest: method name, tasks, metrics, ablations
python - <<'PY'
import yaml; p="projects/selftest/research.yaml"; y=yaml.safe_load(open(p))
y["method"]["name"]="Ours"; y["tasks"]=["TaskA","TaskB"]
y["metrics"]={"accuracy":{"higher_is_better":True},"latency_ms":{"higher_is_better":False}}
y["ablations"]=[{"name":"Ours w/o gate","removes":"gate","group":"abl_components"},
                {"name":"Ours w/o memory","removes":"memory","group":"abl_components"}]
yaml.safe_dump(y,open(p,"w"),sort_keys=False)
PY

# a fake experiment program honouring the contract
cat > $P/method/train.py <<'PY'
import argparse, json, os, random, csv
ap=argparse.ArgumentParser(); ap.add_argument("--task"); ap.add_argument("--seed",type=int); ap.add_argument("--out"); ap.add_argument("--variant",default="full"); ap.add_argument("--lr",type=float,default=1e-3)
a=ap.parse_args(); random.seed(a.seed*7+hash(a.task)%100)
base={"TaskA":0.80,"TaskB":0.70}[a.task]
bonus={"full":0.08,"no_gate":0.03,"no_memory":0.05,"MAPPO":0.0,"QMIX":-0.02,"NewSOTA":0.05}[a.variant]
acc=base+bonus-abs(a.lr-1e-3)*20+random.gauss(0,0.01)
json.dump({"accuracy":round(acc,4),"latency_ms":round(random.uniform(5,9),2)},open(a.out,"w"))
d=os.path.dirname(a.out) or "."
with open(os.path.join(d,f"curve_{a.variant}_{a.task}_s{a.seed}.csv"),"w") as f:
    w=csv.writer(f); w.writerow(["step","value","seed","name"])
    for s in range(0,1001,100): w.writerow([s, acc*(1-2.718**(-s/300))+random.gauss(0,0.005), a.seed, a.variant])
PY
mkdir -p $P/results/raw
run(){ kind=$1; name=$2; group=$3; task=$4; seed=$5; variant=$6; shift 6
  rh run --kind $kind --name "$name" --group $group --task $task --seed $seed --metrics-file $P/results/raw/${group}_${variant}_${task}_s${seed}.json "$@" \
     -- python $P/method/train.py --task $task --seed $seed --variant $variant --out $P/results/raw/${group}_${variant}_${task}_s${seed}.json >/dev/null; }
for t in TaskA TaskB; do for s in 0 1 2; do
  run method "Ours" main $t $s full --config '{"lr":0.001}'
  run baseline "MAPPO" main $t $s MAPPO; run baseline "QMIX" main $t $s QMIX; run baseline "NewSOTA" main $t $s NewSOTA
done; done
for s in 0 1 2; do
  run method "Ours" abl_components TaskA $s full
  run ablation "Ours w/o gate" abl_components TaskA $s no_gate
  run ablation "Ours w/o memory" abl_components TaskA $s no_memory
  for lr in 0.0001 0.0005 0.001 0.003; do
    rh run --kind ablation --name "Ours" --group sweep_lr --task TaskA --seed $s --config "{\"lr\":$lr}" --metrics-file $P/results/raw/sw_${lr}_s$s.json \
      -- python $P/method/train.py --task TaskA --seed $s --lr $lr --out $P/results/raw/sw_${lr}_s$s.json >/dev/null
  done
done
# a deliberately failing run must be recorded as failed, not crash the harness
rh run --kind sanity --name "Broken" --group smoke --task TaskA --seed 0 --metrics-file /tmp/none.json -- python -c "import sys; sys.exit(3)" >/dev/null || true

for b in MAPPO QMIX NewSOTA; do rh baseline "$b" --repo https://github.com/example/$b --paper 2401.00000 --year $([ $b = NewSOTA ] && echo 2025 || echo 2021) >/dev/null; done
rh table --group main
rh table --group abl_components --metrics accuracy
rh compare --group main --metric accuracy | head -8
rh fig bars --group main --metric accuracy
rh fig ablation --group abl_components --metric accuracy --task TaskA
rh fig sweep --group sweep_lr --metric accuracy --param lr --logx
rh fig curves --glob "$P/results/raw/curve_*_TaskA_s*.csv" --name curves_taskA
rh paper init >/dev/null; rh thesis >/dev/null
printf 'Self-Test Paper' > $P/paper/sections/title.tex
printf 'We test the harness plumbing~\\cite{vaswani2017attention}.' > $P/paper/sections/introduction.tex
cat >> $P/paper/sections/results.tex <<'TEX'
\begin{table}[t]\centering\caption{Main results (self-test).}\label{tab:main}
\resizebox{\columnwidth}{!}{\input{generated/main.tex}}\end{table}
\begin{figure}[t]\centering\includegraphics[width=\columnwidth]{bars_main_accuracy.pdf}\caption{Accuracy.}\label{fig:main}\end{figure}
\begin{figure}[t]\centering\includegraphics[width=\columnwidth]{ablation_abl_components_accuracy.pdf}\caption{Ablation.}\label{fig:abl}\end{figure}
TEX
cat >> $P/paper/refs.bib <<'BIB'
@inproceedings{vaswani2017attention, title={Attention is all you need}, author={Vaswani, Ashish and others}, booktitle={NeurIPS}, year={2017}}
BIB
echo "=== verdict / budget / iter / supersede / jobs / tick"
rh verdict | head -3 || true                       # exit 2 expected while below target
rh budget || true
rh iter new "sharper gate improves TaskB" --prediction "accuracy TaskB 0.78 -> >=0.82" --move mechanism
for s in 0 1 2; do run method "Ours-v2" iter_001 TaskB $s NewSOTA --tag v2; done   # a variant run
rh compare --group iter_001 --metric accuracy --ref "Ours-v2" | head -3 || true
rh iter close 1 --outcome no_change --note "variant did not beat champion on validation"
rh iter list | tail -2
# supersede: retire QMIX rows, check the table no longer shows them, registry still has them
rh supersede --group main --name QMIX --note "selftest: retire"
rh table --group main --metrics accuracy | grep -c QMIX | xargs -I{} test {} -eq 0 && echo "supersede hides QMIX from tables: ok"
rh runs --all | grep -c superseded | xargs -I{} echo "superseded rows kept in registry: {}"
for t in TaskA TaskB; do for s in 0 1 2; do run baseline "QMIX" main $t $s QMIX --tag v2; done; done   # "re-run" the new version
rh agg --group main | grep -c "QMIX" | xargs -I{} echo "QMIX rows after re-run (expect 4 = 2 tasks x 2 metrics): {}"
# jobs: a running command shows up, then disappears once logged
( rh run --kind sanity --name Slow --group smoke --task TaskA --seed 0 --metrics-file /tmp/slow.json -- bash -c 'sleep 4; echo "{\"accuracy\":0.5}" > /tmp/slow.json' >/dev/null & ) ; sleep 1
rh jobs | head -2; sleep 5; rh jobs | head -1
rh tick | head -6
rh reopen experiments | grep -E "^\[" | head -8
for ph in experiments ablations results improve; do rh phase $ph done >/dev/null; done
echo "=== git guard"; rh git guard "results: tables" >/dev/null && echo "plain message: ok"; rh git guard "Co-Authored-By: X" >/dev/null 2>&1 && exit 1 || echo "co-author message: rejected"
rh paper build | tail -3
rh check --min-seeds 3 || true
# the self-test paper cites a reference that was never verified: the citation gate must say so
out=$(rh check --min-seeds 3 || true)
echo "$out" | grep -q "citations not verified" || { echo "citation gate missing: rh check did not flag the unverified reference"; exit 1; }
echo "citation gate blocks unverified references: ok"
# the number gate: recorded values reach the text through \rhval, a declared constant is accepted, a typed
# result and a hand-logged row are hard fails
echo "=== number integrity"
rh values --list --group main | grep -c "^main/" | xargs -I{} echo "\\rhval keys for group main: {}"
printf '\nOurs reaches \\rhval{main/ours/taska/accuracy/mean:3} on TaskA; curves are logged for 1000 steps.\n' >> $P/paper/sections/results.tex
rh const add curve_steps 1000 --why "length of the logged learning curves in steps" >/dev/null
rh paper build | tail -1
rh numbers --quiet | grep -E "^(NUMBERS|ALL NUMBERS TRACED)" || { echo "number gate: the self-test paper has untraced numbers"; exit 1; }
printf 'A typed result: 99.7\\%% accuracy.\n' >> $P/paper/sections/results.tex
if rh numbers --quiet >/dev/null; then echo "number gate missing: a typed result was traced"; exit 1; fi
out=$(rh check --min-seeds 3 || true)
echo "$out" | grep -q "untraced numbers in the paper (1" || { echo "number gate missing: rh check did not flag the typed result"; exit 1; }
echo "number gate blocks a typed result: ok"
rh log --kind baseline --name Typed --task TaskA --seed 0 --metric accuracy=0.99 >/dev/null
out=$(rh check --min-seeds 3 || true)
echo "$out" | grep -q "hand-logged results" || { echo "number gate missing: rh check accepted a hand-logged row"; exit 1; }
echo "$out" | grep -q "run record" && { echo "run records of the self-test do not verify"; exit 1; }
echo "hand-logged rows cannot back a paper, run records verify: ok"
rh status | head -14
echo; echo "SELFTEST OK"
if [ "${KEEP:-0}" != 1 ]; then rm -rf projects/selftest; fi
