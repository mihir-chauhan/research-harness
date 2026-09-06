---
name: rh-novelty
description: Phase 1 of the research harness. Deep literature + code search around a research direction, identify the real gap, and sharpen the idea into a novel, falsifiable contribution in the same direction. Produces proposal.md, research.yaml (problem/gap/contribution/hypotheses), literature/, and refs.bib seeds.
---

# Phase: novelty

Goal: turn the user's direction into a contribution that is (a) clearly new relative to everything
findable, (b) in the *same* direction the user asked for, (c) testable with the compute we have
(2x RTX 5080 16 GB, days not weeks). "More novel" means a sharper mechanism, a stronger claim, or
an unexplored regime — not a bigger model.

## Procedure

### 1. Decompose the direction
Write down: the task family, the mechanism the user is proposing, the assumed setting, and the
metric of success. Extract 6-10 search queries covering synonyms, the underlying mechanism, the
closest adjacent fields, and "survey"/"benchmark" variants.

### 2. Search wide (parallel)
Spawn 3 `lit-scout` agents in one message, each with 2-3 of the queries and a distinct angle:
  A. direct prior work on the exact idea (2015-today),
  B. the last 24 months only (what is *currently* SOTA; arXiv + top venues),
  C. adjacent fields / mechanisms that could be transplanted (this is where novelty usually comes from).
Each scout must use `rh lit search "<q>" --since <yr> --limit 30`, `rh lit citations <arxiv_id>`
on the 2-3 most central papers (forward citation chase finds the newest work), WebSearch for
venue pages / blogs, and `rh lit repos "<q>" --since <yr-2>` for code. They return a structured
list: title, year, venue, arXiv id, one-line idea, one-line limitation, code URL, stars.

### 3. Build the landscape table
Merge scout results (dedupe), keep the 15-30 most relevant, and fill the Landscape table in
`proposal.md`. Read the abstracts (and skim the method section via WebFetch of the arXiv HTML
version `https://arxiv.org/html/<id>`) of the 5-8 closest works yourself. Do not rely on titles.

### 4. Find the gap and sharpen — aim at tier 4 from the start
The harness will keep iterating until `rh verdict` reaches the target tier (default 4,
groundbreaking) or the budget is spent, so choose a claim that *has* a path to tier 4: name the
regime where existing methods should fail outright, or the cost axis where an order-of-magnitude
gap is plausible, or the provable property nobody has. Write that path into proposal.md under
"Path to a groundbreaking result" and set `ambition.primary_metric/primary_task` in research.yaml.
Set the ambition thresholds now; they are frozen once results exist.
Answer explicitly, in writing:
- What do the closest 3 works actually do, and what exactly can they not do?
- Which assumption do they all share that we can relax?
- What would a reviewer say is "just X + Y"? Pre-empt it: name the non-obvious interaction.
- Which regime (data scale, horizon, noise, heterogeneity, budget) is unexplored and matters?
Propose 2-3 candidate sharpened contributions, score each on novelty / feasibility / fit-to-
direction / expected effect size (1-5 each), pick the best, and record the choice with
`rh decide novelty "<why>"`.

### 5. Adversarial pass
Spawn one `reviewer` agent with the draft proposal and the landscape table. It must try to find
prior work that already does this (it gets its own searches) and argue the contribution is
incremental. Address every point in a "Novelty checks performed" subsection; if it finds a
killer, go back to step 4.

### 6. Write the artifacts
- `proposal.md`: all sections filled. Every prior-work claim cites a BibTeX key.
- `research.yaml`: `problem`, `gap`, `contribution`, `hypotheses` (each with `test`), `tasks`,
  `metrics` (with directions), a provisional `baselines` list (>= 3 incl. >= 1 from the last 2
  years and the acknowledged SOTA), and a provisional `ablations` list (one per component).
- `paper/refs.bib`: `rh paper init` then `rh lit cite <arxiv ids...>` for every cited work.
- `literature/landscape.md`: the full table with notes (feeds Related Work later).

## Exit criteria (orchestrator verifies)
- proposal.md has no empty sections; contribution is one sentence and names a mechanism.
- >= 15 entries in literature/candidates.jsonl, >= 5 from the last 24 months.
- research.yaml: >= 2 hypotheses with tests, >= 3 baselines (>= 1 within 2 years), >= 1 task,
  >= 1 metric with direction, >= 2 ablations.
- reviews/novelty_review.md exists and each concern has a written response.
- proposal.md has a 'Path to a groundbreaking result' section; research.yaml ambition block filled.
