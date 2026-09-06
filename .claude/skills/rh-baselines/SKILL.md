---
name: rh-baselines
description: Phase 3 of the research harness. Find the commonly used SOTA baseline repositories and the strongest work from the last two years, clone and set them up locally in isolated envs, reproduce reported numbers, adapt their outputs to the harness metrics, and run them on our tasks with multiple seeds.
---

# Phase: baselines

Goal: fair, reproducible comparisons against (1) the acknowledged SOTA / standard baselines the
community actually uses and (2) the strongest methods published in the last 24 months. Every
baseline runs under *our* evaluation protocol, on *our* tasks, with the same seeds.

## Choosing baselines (3-6 total)
1. From `research.yaml: baselines` and `literature/landscape.md`, plus fresh searches:
   `rh lit repos "<task/method keywords>" --since <thisyear-2> --min-stars 20`, and
   `rh lit citations <central arxiv id> --since <thisyear-2>` to find the newest competitors.
   WebSearch "<benchmark> leaderboard" / "<benchmark> state of the art 2025 2026".
2. Selection rules: official code preferred; else the most-starred faithful reimplementation
   (record which). At least one classic standard baseline, at least one from the last 2 years,
   and the current SOTA on the primary task. Prefer repos pushed within 12 months. Record
   `why_this_baseline` for each. Drop nothing silently: if a candidate is excluded (no code,
   incompatible licence, needs 80 GB GPU), write it in `baselines/EXCLUDED.md` with the reason.

## Setting up each baseline (parallel via `repo-engineer` agents, one per baseline)
Spawn up to 3 `repo-engineer` agents at once (they share 2 GPUs; setup is mostly CPU). Each gets:
the baseline name, repo URL, paper id, our tasks, our metric definitions (paste them), the
harness contract, and the project path. Each must:
1. `rh baseline "<Name>" --repo <url> --paper <id> --year <yyyy>`; `git clone` into
   `baselines/<slug>/repo`, `git checkout` a specific commit, record it in baseline.yaml.
2. Create an isolated env in the baseline dir (`uv venv .venv`, `uv pip install -r ...`). Pin
   CUDA-matched wheels. Patches go in `patches/*.diff` and are applied by `setup`.
3. Reproduce one number from the paper on its original benchmark (smallest config) and record
   `reported_numbers` vs `reproduced` in baseline.yaml. If our tasks differ from the paper's,
   adapt the data loader minimally and document it.
4. Write `run.sh <task> <seed> <metrics_out>` and `adapter.py` so the output uses our metric
   names with identical definitions (same eval split, same episode count, same tolerance).
   Cross-check by evaluating one of *our* checkpoints or a trivial policy with both pipelines
   when possible.
5. Smoke test via `rh run --kind sanity --group smoke --name "<Name>" ...` on each task.
6. Return: commit, env summary, reproduction fidelity, any protocol caveats.

## Running
For each baseline x task x seed in `research.yaml: seeds`:
`rh run --kind baseline --name "<Name>" --group main --task <t> --seed <s> --metrics-file <path> --cwd baselines/<slug> -- bash run.sh <t> <s> <path>`
Keep both GPUs busy (CUDA_VISIBLE_DEVICES) and background long runs. Give each baseline a tuning
budget comparable to ours (document it: "default hyperparameters from the official repo" or
"grid of N over X"). Failed runs are re-run once after a fix; failures stay in the registry.

## Exit criteria
- >= 3 baselines/<slug>/baseline.yaml with repo, commit, paper, year, why_this_baseline,
  reported vs reproduced numbers; >= 1 with year >= thisyear-2.
- `rh agg --group main` shows every baseline with n = len(seeds) on every task.
- baselines/EXCLUDED.md lists every considered-but-dropped candidate with a reason.
- research.yaml: baselines list updated to what actually ran.
