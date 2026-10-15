# Architecture

```
browser ──HTTPS──▶ rhweb (FastAPI, one process)
                    ├─ pages: prompt box, study page, library, paper, credits, registry
                    ├─ public read-only API + llms.txt / sitemap / feeds / JSON-LD
                    ├─ SQLite: users, projects, events, ledger, papers, reviews
                    └─ Runner (background threads)
                         ├─ backend.clarify / backend.brief        (short model calls)
                         └─ run: GitHub repo ─▶ workspace (standalone rh project) ─▶ backend.run
                                   │                                         │
                                   │  push after every finished phase        ▼
                                   ▼                              `rh` CLI: runs registry, tables,
                              user's repository                   figures, citations, paper build
                         then verify_workspace ─▶ done ─▶ Submit ─▶ library/<id>/ + papers row (public)
                         ├─ review round: panel (one reviewer per model family) ─▶ area chair ─▶ decision rule
                         └─ revision: the owner's direction ─▶ backend.revise ─▶ verify ─▶ version 2 ─▶ final round
```

- `rh/` is the harness: project state machine, append-only run registry, statistics, tables,
  figures, literature search, citation verification, paper build, readiness check, knowledge registry.
- `rhweb/` is the platform. It never writes a result itself: it starts the agent in a workspace,
  watches `state.json`, pushes commits, and at the end runs its own verification.
- An agent backend is the only component that needs a model. `claude` runs headless Claude Code
  with `rhweb/agent/prompts/quick_study.md`; `mock` runs a fixed numpy experiment through the same
  plumbing (tests, demos).
- The venue ([REVIEW.md](REVIEW.md)): `rhweb/review.py` is the rubric, the decision rule and one
  review round; `rhweb/agent/reviewers.py` the reviewer backends; `rhweb/venue.py` the paper's
  states, the stored record, the person's direction and the revision.

## Project lifecycle (state x event)

Source: `rhweb/pipeline.py` (`Runner`), `rhweb/app.py` (routes). Every (state, event) pair not
listed is refused with HTTP 409 or ignored; nothing changes.

| # | State | Event | Guard | Next state | What happens |
|---|---|---|---|---|---|
| 1 | no project | seed submitted | signed in, allowed to run, seed >= 12 chars | clarifying | project row created; `backend.clarify` starts in the background |
| 2 | no project | seed submitted | not signed in | no project | seed kept in the session; redirect to sign-in; row 1 runs right after sign-in |
| 3 | no project | seed submitted | signed in, not on the allow-list | no project | 403 "invite-only"; library and registry stay readable |
| 4 | clarifying | questions returned | - | awaiting_answers | 3-5 questions stored and shown |
| 5 | clarifying | model error | - | failed | error shown; user starts again from the home page |
| 6 | clarifying or briefing | server restart | - | failed | "interrupted, start again" (no compute was held) |
| 7 | awaiting_answers | answers sent | - | briefing | answers stored (known question ids only); `backend.brief` starts |
| 8 | briefing | brief returned | - | awaiting_approval | brief stored (written once more if it plans a closed class); credit estimate computed and put to the owner: Confirm / Cancel |
| 9 | briefing | model error | - | failed | error shown |
| 10 | awaiting_approval | owner confirms the estimate (`confirm_credits`) | balance >= estimate, class open | queued | estimate held on the ledger |
| 11 | awaiting_approval | approve | estimate not confirmed (`confirm_credits` missing or not the estimate) | awaiting_approval | 409 "The estimated cost is N credits..."; nothing held |
| 11b | awaiting_approval | approve | balance < estimate | awaiting_approval | 402 "add credits"; nothing held (a closed class is refused with 409: a GPU study needs the Pro plan, which is coming soon, and a GPU host; a Linux-only one a Linux worker) |
| 12 | queued | worker slot free | not cancelled | running | GitHub repo created (private), workspace scaffolded, first commit pushed, agent started |
| 13 | queued | stop | - | cancelled | hold released |
| 14 | running | agent finished | platform checks pass | done | verification report committed and pushed; hold released, usage charged |
| 15 | running | agent finished | platform checks fail | failed | reasons stored and shown; usage charged; paper cannot be published |
| 16 | running | agent error, timeout, or GitHub error | - | failed | agent process group killed on timeout; usage charged |
| 17 | running | stop | - | cancelled | agent process group killed; usage charged |
| 18 | queued or running | server restart | attempts < 2 | queued | run resumes in the same workspace from the first unfinished phase |
| 19 | queued or running | server restart | attempts >= 2 | failed | hold released |
| 20 | failed or cancelled | run again | has a brief, balance >= estimate | queued | new hold; the existing workspace and repository are reused |
| 21 | done | submit (`POST .../publish`) | re-verification passes | done, paper `submitted` | paper id assigned; PDF, full text, source snapshot, number trace, integrity report and metadata copied to the library; the paper is public; repo made public if asked; review round 1 starts |
| 22 | done | submit | re-verification fails | done | 422 with the reasons; nothing submitted |
| 23 | done, has a paper | submit | - | unchanged | same paper id returned (idempotent; a lock prevents double submission) |
| 24 | any, has a paper | run again (`.../start`) | - | unchanged | 409: a submitted study changes only through a revision |

## Paper lifecycle (state x event)

Source: `rhweb/venue.py`, `rhweb/pipeline.py` (`Runner.start_review`, `_review`, `start_revision`,
`_revise`), `rhweb/app.py`, `rhweb/cli.py`. The paper's state is `papers.status`; "round running"
is `papers.decision.pending`. Every pair not listed is refused (HTTP 409 on the site, `REFUSED` on
the command line) and nothing changes. The process and the decision rule: [REVIEW.md](REVIEW.md).

| # | Paper state | Event | Guard | Next state | What happens |
|---|---|---|---|---|---|
| P1 | none | submit (site) | publish gate passes | submitted, round running | row 21; round 1 queued in a review slot |
| P2 | none | `rhweb submit` | publish gate passes | submitted | no round starts; the operator runs `rhweb review` |
| P3 | published (row from before reviews existed) | database opened | - | submitted | one-time migration: round 1, no reviews, shown as "Awaiting review" |
| P4 | submitted | start round (automatic after P1 and P12; `rhweb review`; `POST .../review`) | no round running, this round not decided | submitted, round running | reviewers read a copy made from the stored source snapshot |
| P5 | submitted, round running | round decided: accept | - | accepted | reviews, meta-review, decision stored in one transaction |
| P6 | submitted, round running | round decided: revise or reject | not the final round | revise or rejected | stored; the owner is asked for a direction |
| P7 | submitted, round running | round decided: not accept | final round | rejected_final | stored; the review is over |
| P8 | submitted, round running | too few valid reviews, or no meta-review after 3 attempts | - | submitted | nothing stored; the round can be run again (P4) |
| P9 | submitted, round running | server stops | - | submitted, round running | reviewer processes stopped; the round starts again on restart |
| P10 | revise or rejected | owner sends a direction | owner, 20-4000 characters, may run compute, balance >= estimate, workspace present | revising | direction stored under the person's name; estimate held; project queued (`_revise`) |
| P11 | revise or rejected | owner withdraws | owner; no revision running | withdrawn | withdrawal stored; paper and reviews stay public |
| P12 | revising | author finished | publish gate passes and the response letter exists | submitted (version + 1, round + 1) | previous version's files moved to `v<N>/`; response letter stored; next round starts (P4) |
| P13 | revising | author finished, gate fails; author error; time limit; stop | - | revise or rejected (as decided) | nothing stored in the library; usage charged; the owner may direct again or withdraw |
| P14 | revising | server restart | attempts < 3 | revising | the revision resumes in the same workspace |
| P15 | revising | any start of the author without a stored direction | - | revise or rejected | refused before the backend is called |
| P16 | any decided state | `rhweb review --force` | not revising, not withdrawn | as the new decision says | the current round runs again; its reviews, meta-review and decision are replaced |

Platform checks (rows 14, 15, 21, 22, P12, P13): `paper/main.pdf` exists; at least two systems have runs in
the `main` group; every cited reference is verified against arXiv, Crossref, DataCite or OpenAlex; `rh check` prints
READY (three or more seeds for the method and each baseline, no placeholder text, every `\input`
and `\cite` resolves).

![Project lifecycle](lifecycle.png)

The flowchart shows the project lifecycle up to row 20; the submission rows and the paper lifecycle
above are newer than the picture.
