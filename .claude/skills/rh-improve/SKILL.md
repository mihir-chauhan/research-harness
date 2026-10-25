---
name: rh-improve
description: Improve phase of the research harness. Runs hypothesis-driven iterations (diagnose -> one change with a pre-registered prediction -> validate -> promote/discard) that push the result up the ambition ladder toward a groundbreaking claim; forces a change of strategy after repeated non-improvement and pivots the claim when needed. Use when rh verdict is below the target tier and budget remains.
---

# Phase: improve

Goal: raise `rh verdict` to the target tier. Each iteration is one disciplined experiment on the
method or the claim, never blind tuning. Read `results/VERDICT.md` first: it says exactly which
criterion blocks the next tier — that criterion picks the move.

## Iteration procedure (one per invocation unless runs are short)
0. `rh budget` — if it exits 3, stop: `rh phase improve done --note "budget exhausted at tier N"`.
   `rh iter list` — if the non-improving streak >= patience, you MUST pick a different move type
   than the last `patience` iterations used.
1. **Diagnose** (write it into the iteration file): per-task and per-seed results
   (`rh runs --group main`, `rh agg`), learning curves, ablation deltas, failure cases from logs,
   where the best baseline still wins, variance across seeds. What is the *mechanistic* reason the
   gain is small / unstable / task-specific? What does the method's own theory predict should
   happen in which regime?
2. **Choose one move** (ordered by typical payoff toward tier 4; justify the choice):
   - `mechanism` — sharpen the component ablations show matters; remove the ones that don't;
     fix an identified failure mode (e.g. collapse at long horizon) with a principled change.
   - `regime` — find where the idea *should* dominate (scale, horizon, noise, heterogeneity,
     partial observability, budget) and add that task/axis. Breakthroughs are usually "works where
     nothing else does", not "+2% everywhere". Baselines must run in the new regime too.
   - `theory` — derive a guarantee/bound/identifiability result the empirics confirm; a theorem
     with matching curves is a bigger claim than any margin. Put it in `method/THEORY.md` with a
     numerical check script under `results/scripts/`.
   - `efficiency` — same quality at an order of magnitude less compute/data/communication/params;
     add the cost metric to research.yaml and log it for every system.
   - `scale` — more benchmarks/tasks so the claim is general (only after tier 2 on current ones).
   - `combine` — stack an orthogonal SOTA component only if the ablation still shows *our*
     component carries the gain.
   - `tune` — validation-split hyperparameter search within the documented budget; baselines get
     the same budget. Cheapest move, smallest ceiling; never twice in a row.
   - `pivot` — after patience is exhausted across move types: return to `rh-novelty` with the
     evidence so far and sharpen/redirect the claim within the user's direction; record with
     `rh decide improve "pivot: ..."` and `rh reopen setup` if the method changes materially.
   For unclear cases spawn 2 `strategist` agents with VERDICT.md, ABLATION_NOTES.md, the landscape
   and the iteration history; they return ranked moves with predicted effect sizes. Pick one.
3. **Pre-register**: `rh iter new "<hypothesis>" --prediction "<metric moves from X to >= Y on
   task T; ablation Z becomes significant>" --move <type>`. Fill Diagnosis/Change in the file.
4. **Implement as a config flag / new variant** (never a fork): variant name `Ours-vN` in group
   `iter_NNN`. Validation run on the primary task with all seeds (`rh run --kind method --name
   "Ours-vN" --group iter_NNN --tag vN ...`), plus the current champion in the same group if not
   already comparable. Background the runs; return to the orchestrator if they are long.
   For `tune` and `mechanism` moves that a single validation score can judge, drive the variant with
   `rh climb` instead of hand-picking: `rh climb init --metric <primary> --task <primary task> --seeds <val
   seeds> --lock <test-split files> --rounds 4 --patience 2 -- <run.py ... --split val --seed {seed} --out
   {out}>`, then one targeted change per `rh climb try "<change>"` (kept if the validation mean beats the
   champion by more than `--min-delta`, the scope restored otherwise), and `rh climb freeze` before step 5.
   The climb never touches the test split; `rh check` fails while a climb is open, if a locked test file
   changed, or if main runs of the method predate a freeze that changed it (re-run them: `rh reopen experiments`).
5. **Decide** with `rh compare --group iter_NNN --metric <primary> --ref "Ours-vN"`:
   - improved (prediction met, p < alpha on validation): promote. Update
     `experiments/configs/main__ours.yaml`, bump `method.summary/components` in research.yaml,
     `rh supersede --group main --name "<method>"` and for each ablation/sweep group, then
     `rh reopen experiments` so experiments → ablations → results re-run for the new champion.
     `rh iter close N --outcome improved --note "..."`.
   - no_change / worse: keep the champion, close with the outcome and the *lesson* (this is
     content for the paper's analysis section). Do not delete the runs.
   - failed: fix and re-run once; then close as failed with the cause.
6. `rh verdict`; write the one-paragraph "what we learned" into `results/ITERATION_LOG.md`.

## Stop conditions (checked every iteration)
- `rh verdict` exit 0 → `rh phase improve done --note "target tier reached"`.
- `rh budget` exit 3 → done with the honest tier and a list of untried moves.
- User said stop.
- Ethics of reporting: if the best honest tier is 1-2, the paper says so; the improve log becomes
  the "negative results and analysis" material. Never inflate.

## Exit criteria
- results/VERDICT.md exists; either TARGET REACHED, or `rh budget` reports exhaustion.
- Every iteration has a file with diagnosis, prediction, result, and a closed outcome.
- If any variant was promoted: main/ablation groups contain only the champion's rows (older ones
  superseded) and PROTOCOL.md notes the version history.
- results/ITERATION_LOG.md summarises all iterations (kept, discarded, why).
