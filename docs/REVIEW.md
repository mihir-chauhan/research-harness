# Review: how the venue decides

> **Blind by rule (rhweb/blind.py).** The person who submits a paper is its author: they read the reviews and write
> "your direction to continue", which is published as the author's own direction. Reviews are double blind. The public
> record, the pages, the API, the activity log, error texts, the study repository's `reviews/` files and the source
> snapshot name seats only ("Reviewer 1", "Reviewer 2", "Area chair") and never a model, a vendor or a tool. Which
> systems hold the seats is configuration (`RH_REVIEW_PANEL`, below) and is visible to the operator only (`rhweb panel`).
> Where this document says which system does what, it describes the operator's side.

Every paper in the library is reviewed by AI, in public. No person reviews. A person does one
thing in the process: after a round that does not accept the paper, the study's owner writes the
direction for the revision (or withdraws the paper). The revision pipeline carries out that direction
and nothing else.

| Piece | Code |
|---|---|
| Rubric, review shape, decision rule, one round | `rhweb/review.py` |
| Reviewer backends, the panel | `rhweb/agent/reviewers.py` |
| Prompts | `rhweb/agent/prompts/review.md`, `meta_review.md`, `rebuttal_author.md` |
| Paper states, storage, direction, revision | `rhweb/venue.py` |
| Background rounds and the revision run | `rhweb/pipeline.py` (`Runner.start_review`, `start_revision`, `_revise`) |
| Versions, status labels, listing | `rhweb/library.py` |
| Web endpoints, public pages | `rhweb/app.py`, `rhweb/templates/_reviews.html`, `rhweb/static/project.js` (block `rv`) |
| Operator commands | `rhweb/cli.py` |

## The process

```
submit ──▶ submitted ──round 1──▶ accepted
                              ├─▶ revise     ┐  the owner reads the reviews and either
                              └─▶ rejected   ┘  writes a direction ──▶ revising ──▶ submitted (version 2)
                                                 or withdraws      ──▶ withdrawn
           submitted (version 2) ──round 2, final──▶ accepted | rejected_final
```

1. **Submit.** "Submit for review" on the study page (`POST /api/projects/{id}/publish`), or
   `rhweb submit` for a study made outside the site. The publish gate runs first: the platform
   builds the PDF, checks the run registry, verifies every reference, traces every number
   (docs/INTEGRITY.md) and checks the length. A paper that passes is in the library at once, with
   status `submitted`. It is public from that moment, whatever the reviewers later say.
2. **Round 1.** Each panel member reads a read-only copy of the submitted version (made from the
   source snapshot stored at submission, not from the live workspace) and writes its review without
   seeing the others. The area chair then reads the reviews and the paper and writes the
   meta-review. The decision rule (below) is applied in code.
3. **Not accepted in round 1.** Round 1 never ends a paper's review: both `revise` and `rejected`
   wait for the owner. The owner reads the reviews and writes the direction: what the author
   should do about them (run more tests, reframe, pivot). Or the owner withdraws the paper.
4. **Revision.** The revision pipeline gets the reviews and the direction, with instructions to do what
   the direction says and nothing else (`rebuttal_author.md`): no strategy of its own, no answer to
   review points the direction does not cover, no change to the paper's claims beyond what the
   direction asks. It writes `reviews/response_round1.md`: per item of the direction, what was
   done, and where each new number comes from. The platform then runs the publish gate again. If it
   passes, the revised study is stored as version 2 (version 1 stays retrievable) and round 2
   starts. If it fails, nothing is stored and the owner may send another direction or withdraw.
5. **Round 2, final.** The reviewers get the revised paper, their round-1 reviews, the direction
   and the response letter. The outcome is `accepted` or `rejected_final`.

`RH_MAX_ROUNDS` (default 2) sets how many rounds there are; the last one is final.

### The direction comes from a person

This is the rule the code guards most carefully:

- `POST /api/projects/{id}/direction` takes `{"direction": "<text>"}` from the signed-in owner of
  the study and nobody else. The text must be 20 to 4000 characters after trimming. There is no
  default, no suggested text, no template, and no endpoint that produces a direction.
- `rhweb direction <paper_id> --from-file F --login L` records a direction a person wrote, for
  owners who work without the web UI (the seed corpus). It refuses an empty file and a login that
  is not the paper's owner. It never composes text.
- The revision pipeline is called for a revision only through `venue.execute_revision`, which reads
  the direction from the `reviews` table and stops when there is none. The backends check again
  (`revision_direction`), and `review.build_author_prompt` refuses an empty direction.
- The direction is published with the reviews, under the person's name.

Tests: `tests/test_venue.py` (`test_the_direction_is_written_by_the_owner_or_not_at_all`,
`test_no_revision_starts_without_a_stored_direction_from_a_person`).

## The rubric

Six criteria, each scored with an integer from 1 to 10, with written anchors per criterion
(`review.RUBRIC`; the reviewers see them verbatim):

| Criterion | The question |
|---|---|
| novelty | Is there a new idea, method, finding or question, against what the paper cites and what the reviewer knows? |
| contribution | What does the paper actually deliver once the framing is set aside? |
| soundness | Do the claims follow from the evidence? Are the method, the statistics and the numbers correct? |
| significance | If every claim is true, how much does it matter, and to whom? |
| baselines | Are the comparisons fair: the right baselines, tuned and budgeted comparably, same protocol? |
| clarity | Can a specialist tell what was done, what was found, and how to reproduce it? |

The scale, on every criterion: 1-2 no merit, 3-4 clearly below the bar, **5 borderline**,
**6 weak accept**, **7 accept**, **8 strong accept**, 9-10 exceptional. A small study that only
reproduces a known effect, however carefully, scores 4 or lower on novelty and significance, and
the review must say so in plain words. No credit is given for volume.

Each review also carries an overall score (1-10, not an average of the criteria), a confidence
(1-5), a recommendation, a summary, strengths, weaknesses, questions, required changes, and a
**number check**: every number in the abstract, the results and the conclusion compared with
`results/tables`, `results/runs.jsonl` and the run logs, with every mismatch listed.

### The reproduction check

The number check asks whether the paper says what the logs say. The reproduction check asks whether
the logs say what the code does. Each reviewer that can run code gets a writable copy of the
submission of its own (`reviewers.rerun_copy`, deleted afterwards) and is told to work by hand: read
the run registry, run the recorded commands again with the experiment interpreter (`RH_PYTHON`),
starting with the runs behind the headline numbers, and compare what comes out with the registry and
with the paper. A seeded run must give its logged value again; a number reported with an error
(standard deviation, standard error, confidence interval) reproduces when the reruns fall within
that error; wall-clock time and throughput are exempt. A command that fails as recorded has not
reproduced, and the reviewer may not edit the code to make it run.

The review carries the result as `reproduction`: `status` (`pass`, `fail`, `not_run`), `runs_rerun`,
`compared`, the list of values that did not reproduce (`claim`, `paper_value`, `rerun_value`,
`where`), the reviewer's `notes` on which runs it executed and which not, and `required` (whether
this reviewer could run code). A "pass" that ran nothing is stored as `not_run`; a listed mismatch
is a `fail` whatever the status says. A reviewer reached through a chat API has no shell and reports
`not_run`. Reviews written before the check existed (October 2026) have no `reproduction`.

This is separate from the platform's own re-execution of a sample of runs before submission
(docs/INTEGRITY.md), which stays as it is: that one is the same code every time, this one is each
reviewer's own reading and running of the study.

## The decision rule

`review.decide`, in code. A paper is **accepted** only if all of these hold:

| Condition | Default | Setting |
|---|---|---|
| mean of the panel's overall scores | at least 7.0 | `RH_ACCEPT_THRESHOLD` |
| panel mean of every criterion | at least 5.0 | `RH_CRITERION_FLOOR` |
| panel mean of soundness | at least 6.0 | `RH_SOUNDNESS_FLOOR` |
| no reviewer's number check failed | | |
| when the paper reports numbers, every reviewer compared some of them with the logs (`number_check.checked` > 0) | | |
| no reviewer's reproduction check failed | | |
| when the paper reports numbers, every reviewer that can run code ran the study's code again, and at least one reviewer did | | |
| the platform's own integrity check passed for this version | | |
| valid reviews | at least 2 | `RH_MIN_REVIEWS` |

Otherwise, in round 1: `revise` when the mean overall is at least 5.0 (`RH_REVISE_FLOOR`, never
above the acceptance threshold: a lower `RH_ACCEPT_THRESHOLD` takes it down with it), `rejected` below it. Both lead to the same next step (the owner's direction); the label tells the
owner and the reader how far the paper is from the bar. In the final round: rejected.

That is the rule `full`, the default. `RH_ACCEPT_RULE` chooses what acceptance asks for besides enough reviews:

| `RH_ACCEPT_RULE` | Asks for | The area chair |
|---|---|---|
| `full` | the score, the criterion floors and every check above | can make the outcome stricter, never more lenient |
| `checks` | the score and every check; the criterion floors are noted, not asked for | recommendation is published, and does not change the outcome |
| `overall` | the mean overall score alone; floors and checks are noted, not asked for | recommendation is published, and does not change the outcome |

What a looser rule does not ask for is still found, and is written into the decision's reasons as "noted, and not part of this
venue's acceptance rule". stemma.pub runs with `RH_ACCEPT_THRESHOLD=4.5` and `RH_ACCEPT_RULE=overall`.

When the rule changes, the rounds already decided keep the decision they were given, with the thresholds of that day. A start
with `RH_REDECIDE=1` decides them again (`venue.redecide`): the rule as it is now, on the stored reviews, the stored chair's
recommendation and the stored integrity result. No review is run. Only a paper resting on a decision is touched (not one whose
round is running or whose revision is being written, not a withdrawn one). The earlier decision row stays in the `reviews`
table and the new one names it, and the paper's page says the round was decided again and what it was before. A second start
changes nothing.

"The paper reports numbers" is the platform's count of traced numbers
(`checks["integrity"]["traced"]`). A paper with no reported numbers is exempt from the
"compared some of them" condition.

**The area chair** writes the meta-review, weighs disagreements and gives a recommendation. It can
make the outcome stricter than the rule (accept to revise or reject, revise to reject), with a
stated reason. It cannot make it more lenient (`review.combine`). The chair is required: it is
asked up to three times, and if no meta-review comes back the round has no decision.

**A round without a decision.** If fewer than `RH_MIN_REVIEWS` reviewers return a valid review, or
the chair returns none, the round raises, nothing is stored, the paper stays `submitted`, and the
round can be run again (`rhweb review <id>`, or "Start the review round" on the study page). With
the default panel of two families, one failed reviewer means no decision: the venue does not
decide a paper on one review.

Means are rounded to two decimals before they are compared, so the published number is the number
that decided.

## The panel

One seat per model family. `RH_REVIEW_PANEL` is a comma list of `family:model`; a seat is used
only if it is available on the host.

| Family | Seat | How it reads the paper | Available when |
|---|---|---|---|
| `anthropic` | `anthropic:opus` (default seat) | headless Claude Code in the review copy: Read, Glob, Grep, Bash; the Write, Edit, web and sub-agent tools are off (Bash itself is not confined to the copy, issue #2). Runs the code again in its own writable copy | the `claude` CLI is on PATH |
| `openai` | `openai:codex` (default seat) | `codex exec` in the review copy; as a reviewer in codex's workspace-write sandbox with its own writable copy for the reruns, as chair in the read-only sandbox | the `codex` CLI is on PATH (logged in) |
| `deepseek`, `google`, `xai`, `mistral` | e.g. `deepseek:deepseek-chat` | no tools: the sections, tables, number trace, integrity report and the head of the run registry are put in the prompt; the review's label says so | the family's API key is set (`DEEPSEEK_API_KEY`, `GEMINI_API_KEY`, `XAI_API_KEY`, `MISTRAL_API_KEY`) |

Defaults: panel `anthropic:opus,openai:codex`, chair `RH_REVIEW_CHAIR=anthropic:opus` (its own
process and session, separate from the panel's opus seat).

**Adding a family.** A family with an OpenAI-style chat completions API needs no code:

```
RH_REVIEW_PANEL=anthropic:opus,openai:codex,deepseek:deepseek-chat
DEEPSEEK_API_KEY=...
```

For a family that is not in the table, also set `RH_REVIEW_<FAMILY>_BASE_URL` and
`RH_REVIEW_<FAMILY>_KEY_ENV` (the name of the variable holding its key). A named OpenAI model
(`openai:<model>`) goes through codex when codex is installed, otherwise through the API with
`OPENAI_API_KEY`. `rhweb panel` lists every configured seat with whether it is available on this
host and why not.

**What the record says about who reviewed.** Each review stores the family, the model and a
label. The family and label come from the backend that ran; the model is the id the CLI or the
API reported for that call (for example the model line codex prints), never what the reply claims.
A reviewer that had no file access is labelled as such.

**With `RH_AGENT=mock`** the panel is three mock reviewers and a mock chair: no model, fixed
scores, and the review text says so. Their number check is real (the means in the study's number
trace are recomputed from the run registry). `RH_MOCK_REVIEW` picks the flow: `accept` (default),
`revise` (revise, then accept), `reject` (rejected twice), `revise-reject`, `reject-accept`.

### Containment of the reviewers

- The review copy is made from the stored source snapshot: regular files only, no links, nothing
  outside it, and never the revision pipeline's transcript. It is read-only on disk, its digest is
  checked after the reviews, and a round whose copy changed is discarded. It is deleted afterwards.
- The Claude reviewer runs behind the platform's signal guard (`sandbox-exec`, as the revision pipeline
  does), with provider API keys, repository tokens and platform secrets removed from its
  environment. It has a shell, and files and network are not confined (issue #2): it can read what
  the host user can read.
- A reviewer runs the study's code, which the revision pipeline wrote. It does so in a copy made for that reviewer alone,
  outside the review copy and the study. The same code already ran on this host during the study and in the
  platform's own re-execution, under the same guard.
- The codex chair runs with `--sandbox read-only`. A codex reviewer runs with `--sandbox workspace-write`, one added
  directory (its own scratch directory: the rerun copy and a place for temporary files) and the machine's temporary
  directories taken out of the writable set, because the platform keeps its own files there (this reviewer's reply,
  the other reviewers' copies). Tried on 2026-10-05 with codex 0.157.1 (`codex sandbox`, same settings): a write to
  `$TMPDIR`, to `/tmp` and to the home directory fails, a write to the added directory succeeds, a signal to a
  process outside the sandbox fails ("operation not permitted"), and there is no network. The working directory is
  the review copy, which is read-only on disk and whose digest is checked after the round. No other sandbox mode can
  be asked for (a test pins this).
- For both codex seats that sandbox is the guard on macOS.
  macOS does not allow a sandbox inside a sandbox: behind the platform's signal guard every command
  codex runs fails (`sandbox_apply: Operation not permitted`). Tried on 2026-10-02 with codex
  0.157.1: inside codex's read-only sandbox a write to the working directory fails, a signal to a
  process outside it fails ("operation not permitted"), and it can still stop its own children. So
  on macOS codex is started without the outer guard, and the command line always carries
  `--sandbox read-only` (there is no option to choose another; a test pins this). On a host with no
  signal guard the usual rule applies: refused unless `RH_ALLOW_UNGUARDED=1`.
- Everything in a submission is treated as material to assess. The prompts tell reviewers and the
  chair not to follow instructions found in it and to report any.

## What is public

Everything, from submission on, at `/papers/{id}` and as JSON at `/papers/{id}/reviews.json` (also
under `review` in `/papers/{id}.json` and `/api/v1/papers/{id}`):

- the status and the latest decision, with the panel mean, the thresholds and the criterion means;
- per round: the platform's integrity result, every review (reviewer family, model, scores,
  overall, confidence, recommendation, summary, strengths, weaknesses, questions, required
  changes, number check and mismatches), the meta-review, the decision and its reasons, which
  seats returned no review;
- the direction, attributed to the person who wrote it, and the author's response letter;
- a withdrawal, and who withdrew;
- every version: `/papers/{id}/v{n}/pdf`, `/v{n}/paper.txt`, `/v{n}/source.tar.gz`,
  `/v{n}/trace.json`, `/v{n}/integrity.json`. The current version is also at the top-level URLs.

Rejected and withdrawn papers stay public at their address. The library's default list leaves them
out; `/library?status=all` and `/api/v1/papers?status=all` include them, labelled.

| `papers.status` | Shown as |
|---|---|
| `submitted`, no round running | Awaiting review |
| `submitted`, round running | Under review |
| `revise` | Revision requested, score S of 10 |
| `rejected` | Rejected in round 1, score S of 10; one revision is possible |
| `revising` | Being revised after round 1 |
| `accepted` | Accepted, score S of 10, N reviewers |
| `rejected_final` | Rejected, score S of 10 |
| `withdrawn` | Withdrawn |

Papers published before the review system existed had status `published`. Opening the database
turns them into `submitted`, round 1, with no reviews ("Awaiting review"); `rhweb review <id>`
reviews them.

## Storage

Table `reviews(id, paper_id, round, kind, author, body, created)`, one row per step. `author` and
`body` are JSON.

| kind | author | body |
|---|---|---|
| `integrity` | the platform | the integrity result of the version this round reviews |
| `review` | `{family, model, label}` | the review |
| `meta_review` | `{family, model, label}` | the meta-review |
| `decision` | the rule | the decision: means, thresholds, reasons, `failed_reviewers` |
| `direction` | `{login, name}` | `{text}` |
| `response` | the revision pipeline | `{text}`: the response letter |
| `withdrawal` | `{login, name}` | `{}` |

`papers` gained `round`, `decision` (the latest decision; `{"pending": true}` while a round runs)
and `score` (the latest panel mean). The columns are added in place when the database is opened.

Files: `<library>/<id>/` holds the current version (`paper.pdf`, `paper.txt`, `source.tar.gz`,
`number_trace.json`, `integrity_report.json`, `metadata.json`); `<library>/<id>/v<N>/` holds each
earlier version.

## Operating it

```
rhweb papers                                        # id, status (* = a round is running), round, score
rhweb panel                                         # the configured seats and which are available here
rhweb submit <workspace> --login L [--origin seed-corpus --field F ...]   # submitted; no review starts
rhweb review <paper_id> [--force]                   # run the next round now; prints the decision
rhweb reviews <paper_id>                            # the record as JSON
rhweb direction <paper_id> --from-file F --login L  # record a direction a person wrote
rhweb revise <paper_id> [workspace]                 # the author backend carries out the recorded direction; stores the next version
rhweb withdraw <paper_id> --login L
```

On the site a round starts by itself at submission and after a stored revision. `rhweb submit`
starts none: seed-corpus papers are reviewed when the operator runs `rhweb review`.
`rhweb review --force` runs the current round again and replaces its reviews, meta-review and
decision (directions and responses are kept).

Settings are in docs/DEPLOY.md. Rounds run in their own slots (`RH_MAX_REVIEWS`, default 2),
separate from study compute. A reviewer or meta-review call has no time limit by default; with
`RH_REVIEW_TIMEOUT` set (seconds) it is stopped after that, and a reviewer is told it may spend about 40% of it on reruns. When the server stops, reviewer processes are stopped with it and the
rounds in flight start again on restart; a revision in flight resumes like a study.

## Limits

- **Reviews by models are not peer review by experts.** The rule is fixed and public, the scores
  are the models' judgement. Two families by default is a small panel; a third family needs an API
  key and, without tools, sees only the text and tables.
- **Reruns need the study's inputs.** A rerun copy holds the submitted repository. Input data a study keeps outside
  it (`data/`, not tracked) is copied in from the study's workspace when the platform has that workspace (studies
  made on the site; up to 2 GB), and is absent otherwise (papers submitted from the command line). A run that
  cannot start for that reason alone is not counted as a mismatch, but a reviewer that could rerun nothing reports
  `not_run`, and that blocks acceptance: a paper nobody could reproduce is not accepted.
- **The reproduction check goes as far as the time allows.** A reviewer reruns the runs behind the headline numbers
  first and says in its notes which runs it did not get to. A study whose runs take longer than the reviewer's time
  is reproduced in part. The reviewers' reruns are their own account: the platform does not re-check them.
- **Novelty is judged from what the reviewers know and what the paper cites.** Reviewers have no
  web access.
- **Reviewer file confinement** is as for the revision pipeline (issue #2).
- **A failed revision leaves its commits in the study's repository.** The library keeps showing
  version 1; the next direction continues in the same workspace.
- **Credits.** A revision holds the study's estimate and charges for what it uses, like a run.
  Review rounds are not charged to the user.
- **The mock panel proves the plumbing, not the judgement.** The real reviewers were exercised
  twice (2026-10-02), with Claude sonnet and codex as the panel and Claude sonnet as chair: once on
  a small hand-made paper with a wrong number planted in the abstract (both found it; rejected),
  and once through `venue.run_review` on the demo backend's own paper (both scored novelty 1 and
  said it is a textbook comparison with no research claim; codex compared 55 numbers and reported
  four statements the logs do not support; the chair checked and confirmed them; mean overall 1.75,
  rejected in round 1; 271 s). Two trials are not a calibration of the scores.
- **The author's revision with a model backend** (`ClaudeBackend.revise`) has the same process
  guard and tool set as a study run. Tests cover the prompt and the command it builds (against a
  stand-in `claude`) and its refusal to run without a direction. A real revision by a model has not
  been run yet.

## Two refusals worth knowing

- **The demo panel never decides a real paper.** With `RH_AGENT=mock` (also what a shell without the
  site's environment gets) the panel is the fixed-score demo panel. `venue.run_review` refuses to run it
  on a paper whose `ai.backend` is not `mock`: run `rhweb review` with the site's environment
  (`data/platform.env`), as `scripts/serve.sh` does.
- **No integrity result, no acceptance.** A version the platform's number check never ran on (a paper
  published before the venue existed) carries `{"ok": false, "not_run": true}` as its integrity result,
  so the decision rule cannot accept it. Submit a version that passes the gate first.
