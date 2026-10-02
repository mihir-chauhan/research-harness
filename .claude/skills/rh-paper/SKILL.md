---
name: rh-paper
description: Phase 7 of the research harness. Write the long-form research thesis (markdown) and the IEEE-formatted conference paper (IEEEtran LaTeX) from the generated results, get an adversarial review, revise, and build the PDF.
---

# Phase: paper

Inputs: proposal.md, literature/landscape.md, method/DESIGN.md, experiments/PROTOCOL.md,
results/RESULTS.md, results/ABLATION_NOTES.md, baselines/*/baseline.yaml, refs.bib.

## Rules
- The paper claims exactly the tier `rh verdict` supports. Tier 4 language ("first to", "order of
  magnitude", "enables") requires TARGET REACHED and, for a qualitative breakthrough, an accepted
  `reviews/breakthrough_review.md` written by a `reviewer` agent that tried to break the claim.
  Tier 2-3: "consistently and significantly outperforms". Tier 1: "competitive with"; the
  contribution is then the analysis. Improve-phase iterations (`rh iter list`,
  results/ITERATION_LOG.md) become the analysis/negative-results subsection — they are evidence.
- Every experimental number comes from `\input{generated/*.tex}` or is copied verbatim from
  results/tables/*.md (thesis). Numbers quoted in prose must appear in a table.
  In the paper, a number in prose is written as `\rhval{<key>}` (`rh values --list` prints the
  keys); a setup fact no run records is declared with `rh const add <name> <value> --why "..."`.
  `rh numbers` must end with ALL NUMBERS TRACED: `rh check` fails on any number it cannot trace
  to the registry (docs/INTEGRITY.md).
- Every claim about prior work has a `\cite{}`; every cite key exists in refs.bib
  (`rh lit cite <id>` adds missing ones).
- No TODO/XXX/placeholder text remains (`rh check` fails on them).
- Write like a strong systems/ML paper: specific, quantitative, no hype words ("novel",
  "significantly" only with a p-value).

## Procedure
1. Thesis first (`rh thesis` if not present; edit `thesis/thesis.md`). Fill every section of the
   template in full prose: this is the long, complete account (aim 6-12k words). Include
   per-seed appendix (`rh runs --group main`), full hyperparameters (paste configs), and the
   exact reproduction commands from runs.jsonl provenance.
2. Paper (`paper/sections/*.tex`). Spawn `paper-writer` agents in parallel for independent
   sections (introduction+related, method, setup+results+ablations), each given the relevant
   inputs and the rules above; write abstract, limitations, conclusion yourself after reading
   their output. Target 6-8 pages IEEE conference two-column. Include: 1 method figure (draw
   with TikZ or matplotlib into results/figures), main table, ablation table, >= 2 result figures.
3. `rh paper build`. Fix every error; read the warnings summary (undefined cites, overfull boxes).
4. Adversarial review: spawn one `reviewer` agent with the PDF's .tex sources, RESULTS.md and
   the registry summary. It writes `reviews/paper_review.md` (scored like a venue review:
   novelty, soundness, clarity, reproducibility, with concrete line-level fixes). Address every
   item: fix, or rebut in `reviews/paper_response.md`. Second build.
5. `rh check` must print READY. Copy the final PDF to `projects/<slug>/<slug>.pdf`.

## Exit criteria
- thesis/thesis.md with no empty sections and a per-seed appendix.
- paper/main.pdf builds with zero undefined citations/references.
- reviews/paper_review.md and paper_response.md exist; no unaddressed "major" item.
- `rh check` prints READY.
