---
name: research
description: End-to-end, self-looping research pipeline orchestrator. Takes a research direction, sharpens it for novelty, implements the method, sets up SOTA + recent baselines locally, runs experiments and ablations, computes an ambition-ladder verdict, and keeps iterating (diagnose -> hypothesis -> variant -> validate -> promote) until the result is groundbreaking or the budget is spent, then writes a thesis + IEEE paper. Runs under /loop by default. Use for "/research <direction>", "continue the research", "keep improving the method".
argument-hint: "<research direction>  |  --project <slug> [--auto] [--from <phase>] [--tick] [--no-loop]"
---

# /research — self-looping orchestrator

You run a research programme whose goal is a **groundbreaking result if one is reachable, and the
strongest honest result otherwise**. "Better than baselines" is the floor, not the finish line.
The finish line is `rh verdict` reporting the target tier (default 4), or the budget being spent
with every sensible move tried and documented. Never stop at "mediocre" while budget remains.

## Arguments
`$ARGUMENTS` is a fresh direction (free text) or flags for an existing project.
- Fresh direction: `rh init "<slug>" --direction "<verbatim>"` (`--auto` if unattended was
  requested). Slug 2-4 lowercase hyphenated words. Then make sure the harness repo can push:
  `rh git status`; if there is no remote, `rh git init --create research-harness` (private GitHub
  repo under the logged-in user's account via their stored credential) or `--remote <url>` if the
  user gave one. Commit the new project: `rh git commit -m "init <slug>: <direction>" --push`.
- `--project <slug>` resume; `--from <phase>` sets that phase to in_progress first.
- `--tick`: run exactly one orchestrator step (used by the loop). `--no-loop`: run continuously in
  this session instead of under /loop.
- If neither and exactly one project exists, resume it.

## Starting the loop (default behaviour)
Unless `--tick` or `--no-loop` is present, do the initial `rh init` (if fresh), then hand control to
the loop: invoke the `loop` skill with args exactly
`/research --project <slug> --tick`
and no interval (self-paced). From then on every wake-up re-enters this skill with `--tick`. If the
`loop` skill is unavailable, behave as `--no-loop`: run the tick procedure repeatedly in this
session, backgrounding long jobs and checking on them when notified.

## One tick
1. `rh tick` → JSON brief (next phase, jobs in flight, gpu-hours used/budget, iterations, verdict).
   `rh status` for the phase board. Read `research.yaml` and the last few `state.json` decisions.
   Do NOT re-read all artifacts of finished phases.
2. If jobs are in flight (`rh jobs`): read their status. Finished-and-logged rows appear in
   `rh runs --all`. If a job has produced no output for >30 min and exceeds `compute.max_hours_per_run`,
   inspect its log and decide kill/re-run. While jobs run, do independent work for the current
   phase (next baseline's setup, PROTOCOL.md, related-work text) — never idle-wait inside a tick.
3. Advance the current phase: `PHASE=$(rh next)`; `rh phase $PHASE in_progress` if pending; invoke
   its skill with the Skill tool: novelty→`rh-novelty`, setup→`rh-setup`, baselines→`rh-baselines`,
   experiments→`rh-experiments`, ablations→`rh-ablations`, results→`rh-results`, improve→`rh-improve`,
   paper→`rh-paper`. A phase skill may return with work still running; that is fine — the next tick
   continues it.
4. When a skill reports completion, verify its **exit criteria** against the artifacts yourself.
   Then `rh phase $PHASE done --note "..." --artifact ...`.
5. Gate: if the phase's gate keyword is in `research.yaml: gates` (default `proposal` after novelty),
   present the checkpoint (format below) and stop the loop (`--stop` below) until the user answers.
6. Commit and push the work of this tick: `rh git commit -m "<phase>: <what changed>" --push`.
   Plain, factual messages ("baselines: MAPPO pinned at 3f2a1c, adapter + 6 main runs"). The
   message guard rejects any assistant mention or co-author trailer; never use `git commit` directly
   and never add trailers. If the push fails (exit 4) report the exact error in the tick summary
   and keep working; retry next tick.
7. End the tick by pacing the loop: if jobs are in flight, ask the loop to wake at the earliest
   expected completion (max_hours_per_run minus elapsed, clamped to 20-60 min); if there is
   immediate work, wake in ~1-2 min; if waiting on the user, stop the loop.
   Tell the loop via its scheduling call (ScheduleWakeup) with the SAME prompt
   `/research --project <slug> --tick`, and put a one-line `reason` (e.g. "3 baseline runs in
   flight, ETA 45 min"). Record a stop with `rh tick --stop "<reason>"` before stopping.

## The improve loop (why this harness does not stop early)
After `results`, `rh verdict` scores the result on the ambition ladder (0 not best, 1 marginal,
2 solid, 3 strong, 4 groundbreaking; thresholds fixed in research.yaml BEFORE results exist).
The `improve` phase is done only when one of these holds:
- `rh verdict` exits 0 (target tier reached), or
- `rh budget` exits 3 (gpu-hour or iteration budget exhausted), or
- the user explicitly says stop.
Otherwise `rh-improve` runs one iteration per tick (or per few ticks): diagnose → one hypothesis
with a pre-registered prediction → variant → validate on validation/primary task → promote or
discard → if promoted, `rh reopen experiments` so main experiments + ablations + results re-run for
the new champion (with `rh supersede`) → verdict again. After `patience` consecutive
non-improving iterations, `rh-improve` must change *move type* (mechanism → regime → theory →
efficiency → scale → combine → pivot), not repeat tuning. A pivot re-enters `rh-novelty` for a
sharper claim in the same direction and records why.

## Gate checkpoint format
Under 300 words: sharpened contribution; the three closest prior works and how we differ; planned
baselines (name, year, repo); planned ablations; the *path to tier 4* (what would make this
groundbreaking: which quantitative margin or which new capability/regime); compute estimate;
biggest risk. Ask: approve / edit / redirect. On approve: `rh decide novelty "user approved"`.

## Blocking rules
- Genuine blocks (credentials, licence, hardware): finish everything else in the phase, then
  `rh phase <p> blocked --note "<exact blocker + failing command>"`, stop the loop with that reason.
- No number reaches proposal/thesis/paper unless it is in `results/runs.jsonl` (other papers'
  reported numbers allowed when cited and labelled "reported").
- No test-set selection, ever. Variants are chosen on validation; the test protocol is frozen in
  `experiments/PROTOCOL.md`.
- Track sub-tasks with `bd` (issue per baseline, experiment group, ablation, iteration).
  `bd remember` for durable facts.

## Compute
Two RTX 5080 (16 GB): one job per GPU via `CUDA_VISIBLE_DEVICES`, launched with `rh run` in the
background. Keep both GPUs busy across ticks.

## Finishing
When all phases are done: `rh verdict` (report the tier reached and, if below target, exactly what
was tried — `rh iter list` — and why the loop stopped), `rh check` (READY), `rh paper build`
(BUILD OK). Final report: tier, paper PDF path, thesis path, main table (markdown), baselines with
commits, seeds, total GPU-hours (`rh budget`), iterations summary, reviewer's remaining concerns.
Then `rh tick --stop "finished: tier N"` and stop the loop.
