---
name: rh-setup
description: Phase 2 of the research harness. Implement the proposed method, data/environment pipeline, configs, and a smoke test that writes metrics in the harness format. Produces method/, experiments/configs/, and a logged sanity run.
---

# Phase: setup

Goal: a working implementation of *our* method that runs end-to-end on every task in
`research.yaml`, writes metrics in the registry format, and is seed-deterministic.

## Procedure
1. Read `proposal.md` and `research.yaml`. Write `method/DESIGN.md` first: modules, data flow,
   where each component (from `research.yaml: method.components`) lives, and the config flag that
   disables/replaces it (ablations must be flags, not forks). Keep it under a page.
2. Environment: `cd projects/<slug> && uv venv .venv && uv pip install ...` (torch/jax per need;
   check `nvidia-smi` and pick the matching CUDA wheel). Record exact versions in
   `method/ENV.md` (`uv pip freeze > method/requirements.lock`).
3. Data / environments: download or build under `projects/<slug>/data/` (gitignored). Write the
   loader with a `--limit` flag for fast smoke tests. Record dataset versions, splits, licences.
4. Implement the method. Entry point contract:
   `python method/train.py --task <task> --seed <seed> --config <yaml> --out $RH_METRICS_FILE`
   writes a flat JSON `{metric: value}` using exactly the metric names in research.yaml, and a
   `curve.csv` (step,value,seed,name) next to it if training is iterative.
5. Configs: `experiments/configs/main__ours.yaml` (full method) plus one config per ablation
   listed in research.yaml (`abl_<group>__<variant>.yaml`).
6. Smoke test on every task with `--limit` small:
   `rh run --kind sanity --name "Ours" --group smoke --task <t> --seed 0 --metrics-file /tmp/m.json -- python method/train.py ...`
   Fix until every task passes. Then one *full-scale* run on the primary task, seed 0, to get the
   wall-clock and memory footprint; put both in `research.yaml: compute` and compute the total
   budget: (#tasks x #seeds x (1 + #baselines + #ablations)) x hours. If it exceeds ~4 GPU-days,
   reduce tasks/seeds/ablations and record why with `rh decide setup "..."`.
7. Determinism check: run seed 0 twice on the smallest task; metrics must match to 1e-6 or you
   must document the nondeterministic source in method/ENV.md.
8. `bd create` one issue per (task) for the main experiments, one per ablation, one per baseline.

## Exit criteria
- method/DESIGN.md, method/ENV.md, method/requirements.lock exist.
- `rh runs --group smoke` shows an ok sanity row for every task in research.yaml.
- One full-scale run logged (`group: main`, seed 0) with duration recorded.
- research.yaml: method.entrypoint set, compute.max_hours_per_run set, budget decision recorded.
