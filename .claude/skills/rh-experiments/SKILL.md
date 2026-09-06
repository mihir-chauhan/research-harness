---
name: rh-experiments
description: Phase 4 of the research harness. Run the main experiments for our method across all tasks and seeds under the same protocol as the baselines, monitor, debug failures, and keep the registry complete.
---

# Phase: experiments

Goal: `group: main` rows for our method on every task and every seed, produced under the exact
protocol the baselines used.

## Procedure
1. Protocol freeze: write `experiments/PROTOCOL.md` — eval split, number of episodes/samples,
   metric definitions, training budget (steps/epochs/wall-clock), hyperparameter tuning budget
   for ours *and* for baselines, hardware. This is what the paper's Setup section will cite.
   Our tuning budget must not exceed the baselines' by more than documented.
2. Launch: for each task and seed,
   `CUDA_VISIBLE_DEVICES=<g> rh run --kind method --name "<method.name>" --group main --task <t> --seed <s> --config experiments/configs/main__ours.yaml --metrics-file results/raw/main_<t>_s<s>.json -- python method/train.py --task <t> --seed <s> --config ... --out results/raw/main_<t>_s<s>.json`
   Two at a time (one per GPU) unless memory allows more. Use `run_in_background`; while waiting,
   draft `paper/sections/setup.tex` and `method.tex` from PROTOCOL.md and DESIGN.md.
3. Monitor: on each completion notification, check `rh runs --group main --all`. For a failed
   row read the log tail, fix, re-run the same seed. Never change the method between seeds; if a
   fix changes the method, delete/ignore prior rows (`--tag stale` on the re-run and note it) and
   re-run all seeds.
4. Sanity: compare to the smoke/full-scale run from setup; if a task is far off, investigate
   before continuing.
5. After all runs: `rh agg --group main`, `rh compare --group main --metric <primary>`. If ours
   does not beat the best baseline on the primary metric, do NOT tune on the test set. Options in
   order: (a) check protocol mismatch, (b) tune on a validation split within the documented
   budget, (c) narrow the claim (e.g. "matches SOTA at 3x lower cost"). Record with
   `rh decide experiments "..."`. Negative results are reported, not hidden.

## Exit criteria
- `rh agg --group main` shows the method with n = len(seeds) on every task.
- experiments/PROTOCOL.md exists and matches what actually ran (budgets, splits).
- `rh compare --group main --metric <primary>` output saved in results/tables/.
- bd issues for main experiments closed.
