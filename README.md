# research-harness

A Claude Code harness that turns a one-line research direction into a finished study:
sharpened novel contribution, implemented method, locally reproduced SOTA + recent baselines,
main experiments, ablations, results tables and figures, a long-form thesis, and an
IEEE-formatted paper.

```
git clone https://github.com/mihir-chauhan/research-harness.git && cd research-harness
./setup.sh                     # rh CLI (global), tectonic (LaTeX), git checks, beads; add --global for /research from any directory
claude                         # start a NEW Claude Code session in this directory
/research <your direction>     # runs the whole pipeline; pauses at the proposal gate
/research --project <slug>     # resume later
/rh-status                     # where are we
```

## On another machine
Everything Claude needs is in the repo: the slash commands are `.claude/skills/`, the subagents are
`.claude/agents/`, permissions are `.claude/settings.json` (no machine-specific paths), and the
project state travels in `projects/<slug>/` (state.json, research.yaml, runs.jsonl, tables, figures,
paper, thesis). So on a new machine:

1. `git clone ... && cd research-harness && ./setup.sh` (needs `uv`, `git`, and the Claude Code CLI;
   `setup.sh` installs `uv` and `tectonic` if missing).
2. Make sure that machine is logged in to git as you (`git config user.name/email` set and a
   credential helper or `GITHUB_TOKEN` that can push) — the harness commits and pushes as that user.
3. `claude` in the repo directory, then `/research --project <slug>` to continue an existing project.

What does *not* travel (gitignored, rebuilt per machine): project venvs, downloaded data, baseline
repo clones (`baselines/<name>/repo`, re-cloned at the pinned commit from `baseline.yaml`), raw run
outputs. `rh-setup`/`rh-baselines` rebuild them from the recorded commands. Run the loop on **one
machine at a time** per project; `state.json` and `runs.jsonl` are append-only but not merge-aware.
`git pull` before resuming.

## It loops until the result is groundbreaking (or the budget is spent)

`/research` hands itself to `/loop` (self-paced). Every wake-up runs one orchestrator tick: check
jobs in flight, advance the current phase, pace the next wake-up to the running experiments. After
the results phase, `rh verdict` scores the result on a fixed **ambition ladder**:

| Tier | Meaning | Criterion (primary metric) |
|---|---|---|
| 0 | not best | a baseline beats us on the primary task |
| 1 | marginal | best mean, but not significant or loses on some task |
| 2 | solid | p < alpha vs the best baseline on every task, all seeds run |
| 3 | strong | + relative gain >= `min_relative_gain` and Cohen d >= 0.8 everywhere, every ablation hurts significantly |
| 4 | groundbreaking | + gain >= `groundbreaking_gain` on the primary task, OR an accepted qualitative breakthrough (new capability / regime / order-of-magnitude cost) |

Thresholds live in `research.yaml: ambition` and are set before any result exists. While the tier is
below the target, the **improve** phase runs hypothesis-driven iterations (`rh iter`), each with one
change, a pre-registered prediction, validation-only selection, and a promote/discard decision;
promoted variants supersede the old champion (`rh supersede`, `rh reopen experiments`) and the
experiments/ablations/results phases re-run. After `patience` non-improving iterations the move type
must change (mechanism → regime → theory → efficiency → scale → combine → pivot). The loop stops on
target reached, `rh budget` exhausted, a user gate, or a hard block — never on "good enough".

## Git
The harness commits and pushes after every tick and phase with `rh git commit --push`, as the
logged-in user (whatever `git config user.name/email` says), with plain messages and no trailers.
A commit-msg hook plus `rh git guard` reject messages mentioning an assistant or a co-author.
`rh git init --create <name>` creates a private GitHub repo with the user's stored credential when
there is no remote yet.

## Pipeline

| Phase | Skill | Produces |
|---|---|---|
| 1 novelty | `rh-novelty` | `proposal.md`, `research.yaml` (gap, contribution, hypotheses), `literature/`, `reviews/novelty_review.md` |
| 2 setup | `rh-setup` | `method/` implementation, `experiments/configs/`, smoke + full-scale sanity run |
| 3 baselines | `rh-baselines` | `baselines/<name>/{baseline.yaml,repo,run.sh,adapter.py}`, reproduced numbers, main-group runs |
| 4 experiments | `rh-experiments` | `experiments/PROTOCOL.md`, our method's main-group runs |
| 5 ablations | `rh-ablations` | `experiments/ABLATIONS.md`, `abl_*`/`sweep_*` runs, `results/ABLATION_NOTES.md` |
| 6 results | `rh-results` | `results/tables/*.{md,tex}`, `results/figures/*.{pdf,png}`, `results/RESULTS.md` |
| 7 improve | `rh-improve` | `iterations/NNN.md`, `results/VERDICT.md`, `results/ITERATION_LOG.md`, promoted variants |
| 8 paper | `rh-paper` | `thesis/thesis.md`, `paper/main.pdf` (IEEEtran), `reviews/paper_review.md` |

State lives in `projects/<slug>/state.json`; every phase is resumable.

## The `rh` CLI

```
rh init <slug> --direction "..." [--auto]      rh status | next | phase <p> <status> | decide <p> "..."
rh run --kind method|baseline|ablation|sanity --name N --group G --task T --seed S --metrics-file F -- <cmd>
rh log ... --metric acc=0.9                     rh runs | agg | compare --metric M [--ref N]
rh table --group G [--metrics a,b]              rh fig bars|ablation|curves|sweep ...
rh lit search|citations|repos|cite              rh baseline "<Name>" --repo URL --paper ID --year Y
rh paper init|sync|build                        rh thesis
rh verdict | budget | jobs | tick | reopen <phase>   # loop machinery
rh iter new "<hypothesis>" --prediction "..." --move <type> | iter close <n> --outcome ... | iter list
rh supersede --group G --name N                  # retire the old champion's rows (append-only)
rh git init [--create NAME | --remote URL] | git commit -m MSG --push | git status | git guard MSG
rh check [--min-seeds 3]                        # readiness report; READY required to finish
```

Contract for any experiment command: it receives `--seed`, writes a flat JSON `{metric: value}`
to the path in `$RH_METRICS_FILE`, and metric names match `research.yaml`.

## Layout

```
.claude/skills/      research, rh-novelty, rh-setup, rh-baselines, rh-experiments, rh-ablations, rh-results, rh-improve, rh-paper, rh-status
.claude/agents/      lit-scout, repo-engineer, experiment-runner, reviewer, paper-writer, strategist
rh/                  CLI + library (state, registry, stats, tables, figures, lit, paper, checks)
templates/           project scaffold, IEEEtran paper, thesis outline
projects/<slug>/     one directory per research project
```
