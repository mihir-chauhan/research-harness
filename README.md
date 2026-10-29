# research-harness

Turns a one-line research seed into a finished study: sharpened question, implemented method,
baselines, experiments over several seeds, ablations, tables and figures generated from a run
registry, and a paper in IEEE conference format. Two ways to use it:

- **The platform** (`rhweb/`): a website with a single prompt box. The agent asks clarifying
  questions, writes a brief, creates a GitHub repository for the user, runs the study in the
  background, builds `paper/main.pdf`, and one click submits the paper to a public,
  machine-readable library, where a double-blind panel of reviewers and an area chair
  review it in public and a fixed rule decides. See [The platform](#the-platform).
- **The harness** (`rh` CLI + Claude Code skills): run `/research <direction>` in a terminal for
  the full, self-looping programme described below.

## The platform

```
uv sync --extra web --extra dev                 # once
RH_AGENT=mock .venv/bin/rhweb serve             # http://127.0.0.1:8787, no model needed (demo pipeline)
scripts/serve.sh start                          # server + free public URL (Cloudflare quick tunnel)
.venv/bin/rhweb code                            # the owner code for sign-in (local use)
.venv/bin/rhweb papers                          # papers with status, round and score; `rhweb review <id>` runs a round
.venv/bin/python -m pytest                      # tests (offline: mock agent, fake GitHub, fake citation index)
```

What a user does: type a seed, answer 3-5 questions, approve the brief and its cost estimate, watch
the eight stations (clarify, brief, repository, literature, experiments, results, paper, publish),
read the PDF, submit it for review. If the first round does not accept it, read the reviews and
write their direction for the one revision as the author (or withdraw); the revision does what the direction says,
and a final round decides.

| Piece | Where | Notes |
|---|---|---|
| Web app, routes, pages | `rhweb/app.py`, `rhweb/templates/`, `rhweb/static/` | FastAPI + Jinja + vanilla JS, SQLite, no build step |
| Job pipeline | `rhweb/pipeline.py` | state machine in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (with flowchart) |
| Agent backends | `rhweb/agent/backends.py`, `rhweb/agent/prompts/` | `claude` = headless Claude Code; `mock` = fixed numpy experiment, no model |
| Sign-in and repositories | `rhweb/github.py` | GitHub OAuth (web + device flow) or the owner code; one private repo per study |
| Credits (paywall stub) | `rhweb/billing.py`, [docs/BILLING.md](docs/BILLING.md) | Basic plan: free credits and credit packs for CPU studies; GPU studies wait for the Pro plan (coming soon) and a GPU host; hold on approval, settle on finish; packs by card through Stripe Checkout once its keys are set (test mode by default) |
| Library | `rhweb/library.py`, [docs/LIBRARY_API.md](docs/LIBRARY_API.md) | JSON API, JSON-LD, BibTeX, llms.txt, sitemap, feeds, source snapshots, every version of a revised paper |
| Review | `rhweb/review.py`, `rhweb/venue.py`, `rhweb/agent/reviewers.py`, [docs/REVIEW.md](docs/REVIEW.md) | rubric, decision rule in code, panel of one reviewer per model family plus an area chair, human-written revision direction, public record |
| Knowledge registry | `rh/knowledge/fields/*.yaml`, `rh know` | standard benchmarks, datasets, simulators, baselines per field, each with a checked reference |
| Number integrity | `rh/numbers.py`, `rh numbers`, `rh values`, `rh const`, [docs/INTEGRITY.md](docs/INTEGRITY.md) | every number in a paper is traced to a logged run, a recomputed statistic, a run setting or a declared constant; run records carry code, log and metrics hashes; the platform re-runs a sample |
| Field graph | `rhweb/ontology.py`, `/fields`, `/api/v1/ontology` | domains, fields, subfields and topics with their papers |
| Citation gate | `rh/citations.py`, `rh lit verify` | every cited reference must resolve on arXiv, Crossref, DataCite or OpenAlex with a matching title |
| Venue templates | `rh/venues.py`, `templates/paper/` | `ieee-icra` (default), `preprint`; ICLR / ICML / NeurIPS / CoRL are slots |
| GitHub and git as a mirror | [docs/GITHUB.md](docs/GITHUB.md), `rhweb/mirror.py` | the platform's copy is the source; an outside change to a repository is rejected and overwritten |
| Deployment and GitHub OAuth setup | [docs/DEPLOY.md](docs/DEPLOY.md), `scripts/serve.sh` | settings, tunnel, who may start compute |
| The run queue | `rhweb/queue.py`, `rhweb/pgqueue.py`, [docs/QUEUE.md](docs/QUEUE.md) | first come, first served; a study joins the line once its owner confirms its estimated cost and then needs nobody's browser; survives restarts; `loadtest/queue_load.py` |
| Model work on another machine | `rhweb/remote.py`, `rhweb/executor.py`, [docs/EXECUTOR.md](docs/EXECUTOR.md), `deploy/box/` | the site keeps accounts, queue and library; an executor with the model logins calls it for work and needs no open port |

Honesty rules the platform enforces rather than trusts: a study only reaches "done" when the PDF
builds, the method and at least one baseline have three or more seeds in the run registry, and
every cited reference is verified; submitting re-runs those checks. Every paper says how it was
produced (by the autonomous AI research pipeline) and shows where it stands at the venue: awaiting
review, under review, accepted, rejected or withdrawn, with every review and the decision next to
it. A number in the text that no logged run supports blocks the paper (docs/INTEGRITY.md), and a
reviewer that finds a number not matching the logs blocks its acceptance.

Compute is not fully sandboxed yet: a study runs model-written code on the host. Signals are
confined (a study cannot stop any process outside itself), files and network are not. Keep
`RH_ALLOWED_USERS` limited to trusted accounts until runs are containerised (docs/DEPLOY.md).

## The harness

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
rh numbers | values --list | const add N V     rh runs | agg | compare --metric M [--ref N]   # rh log rows are hand-logged and cannot support a paper
rh table --group G [--metrics a,b]              rh fig bars|ablation|curves|sweep ...
rh lit search|citations|repos|cite|verify       rh baseline "<Name>" --repo URL --paper ID --year Y
rh paper init|sync|build|venues                 rh thesis
rh know list|show <field>|route "<seed>"        # registry of standard benchmarks and baselines
rh init <slug> --path DIR --profile quick       # standalone project in its own repository
rh verdict | budget | jobs | tick | reopen <phase>   # loop machinery
rh iter new "<hypothesis>" --prediction "..." --move <type> | iter close <n> --outcome ... | iter list
rh supersede --group G --name N                  # retire the old champion's rows (append-only)
rh climb init --metric M --task T --lock <test files> -- <cmd {seed} {out}> | climb try "<change>" | climb freeze | climb status
                                                 # validation-split hillclimb: keep if better, revert if not, budget, locked test
rh git init [--create NAME | --remote URL] | git commit -m MSG --push | git status | git guard MSG
rh check [--min-seeds 3]                        # readiness report; READY required to finish
```

Contract for any experiment command: it receives `--seed`, writes a flat JSON `{metric: value}`
to the path in `$RH_METRICS_FILE`, and metric names match `research.yaml`.

## Layout

```
.claude/skills/      research, rh-novelty, rh-setup, rh-baselines, rh-experiments, rh-ablations, rh-results, rh-improve, rh-paper, rh-status
.claude/agents/      lit-scout, repo-engineer, experiment-runner, reviewer, paper-writer, strategist
rh/                  CLI + library (state, registry, stats, tables, figures, lit, citations, paper, checks, knowledge)
rhweb/               the web platform (app, pipeline, agent backends, billing, library)
templates/           project scaffold, paper templates (ieee, preprint), thesis outline
docs/                architecture + lifecycle flowchart, deployment, billing design, library API
projects/<slug>/     one directory per research project
```
