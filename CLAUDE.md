# Research Harness — agent instructions

This repository is a Claude Code harness that runs a research programme end to end:
direction → novelty search → method → baselines → experiments → ablations → results → thesis + IEEE paper.

## How to work here
- Entry point: `/research <direction>` (or `/research --project <slug>` to resume). It orchestrates
  the phase skills `rh-novelty`, `rh-setup`, `rh-baselines`, `rh-experiments`, `rh-ablations`,
  `rh-results`, `rh-paper`. `/rh-status` shows where a project is.
- All bookkeeping goes through the `rh` CLI (`rh --help`). Do not hand-write tables, figures, or
  state; the skills tell you which `rh` command to use.
- Each research project lives in `projects/<slug>/` with its own `.venv`, `research.yaml`
  (manifest), `state.json` (phase machine), `results/runs.jsonl` (append-only registry).
- Subagents in `.claude/agents/`: `lit-scout`, `repo-engineer`, `experiment-runner`, `reviewer`,
  `paper-writer`. Spawn them where the skills say so; they are the intended parallelism.

## Non-negotiables
1. **Provenance.** No experimental number appears in proposal/thesis/paper unless it is in
   `results/runs.jsonl` (via `rh run` or `rh log`). Numbers reported by other papers are allowed
   only when cited and labelled "reported".
2. **Fair baselines.** Same tasks, splits, metric definitions, seeds, and comparable tuning budget.
   Pinned commits, isolated envs, reproduction fidelity recorded in `baseline.yaml`.
3. **No test-set tuning.** Tune on validation within the budget written in `experiments/PROTOCOL.md`.
4. **Negative results are results.** If the method loses, narrow the claim; never hide a run.
5. **Ablations are config flags**, never code forks.
6. **`rh check` must print READY** before the paper is declared finished.
7. Never `git push` or commit without being asked. Never `sudo`.

## Compute
Two RTX 5080 (16 GB each). Run one job per GPU with `CUDA_VISIBLE_DEVICES`; background long runs
and do independent work meanwhile. Budget the whole matrix in the setup phase.

## Beads Issue Tracker
This project uses **bd** for task tracking. Run `bd prime` for the workflow. Create one issue per
baseline, per experiment group, per ablation; claim and close them as work proceeds. Use
`bd remember` for durable facts (env quirks, dataset locations). Conservative git profile: report
`git status` at handoff; no commits or pushes unless asked.


<!-- BEGIN BEADS INTEGRATION v:1 profile:minimal hash:6cd5cc61 -->
## Beads Issue Tracker

This project uses **bd (beads)** for issue tracking. Run `bd prime` to see full workflow context and commands.

### Quick Reference

```bash
bd ready              # Find available work
bd show <id>          # View issue details
bd update <id> --claim  # Claim work
bd close <id>         # Complete work
```

### Rules

- Use `bd` for ALL task tracking — do NOT use TodoWrite, TaskCreate, or markdown TODO lists
- Run `bd prime` for detailed command reference and session close protocol
- Use `bd remember` for persistent knowledge — do NOT use MEMORY.md files

**Architecture in one line:** issues live in a local Dolt DB; sync uses `refs/dolt/data` on your git remote; `.beads/issues.jsonl` is a passive export. See https://github.com/gastownhall/beads/blob/main/docs/SYNC_CONCEPTS.md for details and anti-patterns.

## Agent Context Profiles

The managed Beads block is task-tracking guidance, not permission to override repository, user, or orchestrator instructions.

- **Conservative (default)**: Use `bd` for task tracking. Do not run git commits, git pushes, or Dolt remote sync unless explicitly asked. At handoff, report changed files, validation, and suggested next commands.
- **Minimal**: Keep tool instruction files as pointers to `bd prime`; use the same conservative git policy unless active instructions say otherwise.
- **Team-maintainer**: Only when the repository explicitly opts in, agents may close beads, run quality gates, commit, and push as part of session close. A current "do not commit" or "do not push" instruction still wins.

## Session Completion

This protocol applies when ending a Beads implementation workflow. It is subordinate to explicit user, repository, and orchestrator instructions.

1. **File issues for remaining work** - Create beads for anything that needs follow-up
2. **Run quality gates** (if code changed) - Tests, linters, builds
3. **Update issue status** - Close finished work, update in-progress items
4. **Handle git/sync by active profile**:
   ```bash
   # Conservative/minimal/default: report status and proposed commands; wait for approval.
   git status

   # Team-maintainer opt-in only, unless current instructions forbid it:
   git pull --rebase
   git push
   git status
   ```
5. **Hand off** - Summarize changes, validation, issue status, and any blocked sync/commit/push step

**Critical rules:**
- Explicit user or orchestrator instructions override this Beads block.
- Do not commit or push without clear authority from the active profile or the current user request.
- If a required sync or push is blocked, stop and report the exact command and error.
<!-- END BEADS INTEGRATION -->
