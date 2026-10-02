---
name: rh-ablations
description: Phase 5 of the research harness. Design and run ablations and sensitivity sweeps that isolate why the method works, using config flags on the same protocol and seeds as the main experiments.
---

# Phase: ablations

Goal: evidence that each component matters and that the gain is not an artefact of one
hyperparameter, one seed, or one task.

## Design (write experiments/ABLATIONS.md first)
For every component in `research.yaml: method.components`: one "Ours w/o <component>" variant
(remove or replace with the obvious simple alternative). Add:
- a "naive combination" variant that a reviewer would call the trivial version of our idea,
- one sensitivity sweep over the key hyperparameter (>= 4 values, group `sweep_<param>`),
- one robustness axis relevant to the claim (noise / scale / horizon / budget), if feasible.
Pick the primary task (and a second if budget allows) for ablations; all seeds. Update
`research.yaml: ablations` to the final list (name, removes, group) — `rh check` verifies each
has runs.

## Run
`rh run --kind ablation --name "Ours w/o <X>" --group abl_components --task <t> --seed <s> --config experiments/configs/abl_components__no_<x>.yaml --metrics-file ... -- python method/train.py ...`
Sweeps: `--group sweep_<param> --config <cfg with the value>`; the value must be present in the
config so `rh fig sweep --param <param>` can read it from the registry row.
Also list the full method rows in each ablation group so every table is self-contained: re-use
the main-group runs with `rh log --kind method --name <method> --group abl_components --task <t>
--seed <s> --from-run <run_id>` (ids from `rh runs --group main`). `--from-run` copies the run's
metrics and provenance from the registry; never type metrics (`rh log --metric ...` rows are
hand-logged and `rh check` refuses them in any group the paper uses).

## Analyse
`rh agg --group abl_components`, `rh compare --group abl_components --metric <primary>`.
Write `results/ABLATION_NOTES.md`: for each variant, the delta, whether it is significant
(p < 0.05 paired by seed), and the one-sentence mechanistic explanation. If a component does not
matter, say so; consider removing it from the method's story (record with `rh decide`).

## Exit criteria
- Every ablation in research.yaml has n = len(seeds) rows on the primary task.
- One sweep group with >= 4 values.
- results/ABLATION_NOTES.md written with deltas and p-values pasted from `rh compare`.
