# The research swarm, its live view, and the cross-study learner

## Why

A single agent writing a paper from one pass of experiments has the opposite problem of a real researcher: real
researchers run far more experiments than the paper can hold and then cut down to eight pages. The swarm makes a study
run many attempts, in several directions at once, judged by a verifier the agents cannot move, and writes the paper from
that record.

## How a study runs as a swarm (`RH_SWARM=on`)

1. **Groundwork (stage A).** One agent does the literature and the setup, makes a validation split separate from the
   test split, and starts the swarm: `rh swarm init --metric M --task T --seeds <validation seeds> --lock <files that
   define the test split> --agents 4 --biases ... -- <command with {seed} and {out}>`. The platform scores the current
   method as node n0.
2. **The swarm (stage B).** Each agent has a *bias*, a stance about where the improvement is: mechanism first, borrow
   from another field, contrarian, simplest thing, sweep the regime, theory guided. Each agent works in its own git
   worktree (`.swarm/<agent>`, branch `swarm/<agent>`). One round = one change by one agent (a short session of its own,
   sandboxed to its worktree), then the **platform** runs the verifier on the validation seeds in that worktree. The
   change is kept (committed on the agent's branch) only if it beats that agent's own best; otherwise it is reverted.
   A round that touches a locked file is refused. Every verifier run is an `rh run` row (group `swarm`, split val).
3. **Freeze and write (stage C).** `rh swarm freeze` brings the champion's code into the study and writes
   `results/SWARM.md` (the champion's lineage, the elites of each approach cell, the agents that never improved, the
   owner's directions). One agent then runs the main experiments on the **test** split with the champion and writes the
   paper (at most 8 pages of main text) from that record. `rh check` refuses main results measured before the freeze.

### Who gets the next round (the allocator, `rh/swarm.py: pick`)

Not greedy, on purpose: an agent that is behind now may find a better basin later.

| Order | Rule | Borrowed from |
|---|---|---|
| 1 | An agent created by the owner's direction takes the next free slot | (human in the loop) |
| 2 | **Exploration floor**: an agent that has had no round in `ceil(1/floor)` allocations gets one (floor 0.1: at least 1 in 10). Nobody is retired; a first gain after 2+ reverted rounds is reported as a *late bloomer* | bandits with forced exploration |
| 3 | **Thompson sampling** on each agent's record of kept rounds, Beta(1 + kept, 1 + reverted) with older outcomes discounted (0.85 per round), plus a **novelty bonus** 0.15 / (1 + rounds already spent in the agent's approach cell) | Bayesian bandits; novelty search |
| on a new best | **Followers**: up to `follow` (2) new agents start from the node that set a new best for the whole swarm, with follower biases (refine it, stress it, transplant the runner-up's idea) | particle swarms, tree search |

The **MAP-Elites archive** keeps the best node of each cell (approach family × size of the change), so the paper can
report the design space, not only the winner. The allocation is seeded, so a swarm can be replayed exactly.

### Steering

On the study page (tab *Exploration*) the owner sees the whole tree as it grows: agents as lanes, every node with its
score, kept or reverted, breakthroughs and the champion marked. Clicking a node shows its change, its scores and its
parent, and three actions: *Pursue this path* (a new agent starts there), *Adjust this idea* (the same, with the owner's
words as the agent's bias), *Stop this line* (the agent is parked). A direction waits in `swarm_steer` until the run
takes it before its next round; on an executor it travels in the heartbeat answer. A direction adds two rounds to the
budget, so it does not use up the swarm's own.

### Containment (what model-written code can reach)

The engine (`rh swarm`) is the platform's code and checks every path and id it reads from `results/swarm.json`
(relative paths only, no `..`, no links followed out of a tree, ids and commits in their own formats). A round's agent
session may write only its own worktree; the verifier runs in a fresh scoring tree (the base commit plus the agent's
in-scope files, the study's `data/` linked read-only) behind a guard that lets it write only there. On macOS both are
enforced by the per-run sandbox profile. In the Linux container the jail confines a study to its own user but not to
one folder of it, so there an agent session could write through its worktree's `data/` link into the study's dataset;
the verifier still scores the base commit's code and split.

### Cost

Off by default (`RH_SWARM=off`): with the model backend every round is a short model session. Budget: `RH_SWARM_ROUNDS`
(default 12 on the model backend, 14 in the demo), `RH_SWARM_PARALLEL` (3). Every session's model usage and CPU is added
to the study's charge (`_MeterPool`): parallel sessions are summed, not overwritten. The demo agent (no model) runs the
same swarm for free on staging.

## The cross-study learner (`rhweb/god.py`, admin tab *Learner*)

It looks across studies to learn which starting biases find improvements in which field, and proposes how new swarms
should start. **It changes nothing by itself.**

**What it may read.** Only studies whose owner said yes (profile page toggle; `users.research_consent`, off by default)
and the platform's own seed-corpus studies. Of those, only structure: field, bias keys, kept or reverted, scores
relative to the study's own baseline, round numbers. Never the seed, brief, code, change descriptions or a person's
directions (a test checks that none of these reach it). A deleted account's swarm records go with it.

**How it learns.** Training studies → per field and bias, how often a lineage reached the study's best → a proposed
order of starting biases. **Verifier:** a held-out split of studies (fixed by a hash of the study id, never used for
fitting) replays each study: the share of its best gain that the proposed first biases reached, versus the current
order (off-policy "replay" evaluation, Li et al. 2011). Kept only if it wins by a margin on at least 3 held-out studies;
otherwise recorded as reverted. Kept proposals wait for a person on the admin page; an approved one is written to
`<data>/god/priors.json` and used by the next swarms of that field. Notes about biases that never win are only notes:
changing a prompt is a code change through a pull request and the ship gate.

**Privacy and terms (to decide before production):** the consent text on the profile page is the only notice today.
The privacy policy should say what the learner reads (structure only, opt-in) before this goes live, and published
papers' swarm trees are public on the paper page (`/papers/<id>/swarm.json`, change descriptions included, the owner's
direction texts removed): authors should be told that publishing makes the search tree public.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `RH_SWARM` | off | on: every study runs as a swarm |
| `RH_SWARM_ROUNDS` | 0 (backend default) | round budget per study |
| `RH_SWARM_PARALLEL` | 3 | rounds at once in one study |
| `RH_DEMO_SEED` | unset | 1 on a test copy (demo agent + env label + not stemma.pub): seed a demo library on an empty disk |
