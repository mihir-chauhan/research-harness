---
name: rh-results
description: Phase 6 of the research harness. Aggregate the registry into results tables (markdown + LaTeX), statistical tests, and publication figures; check integrity with rh check.
---

# Phase: results

Everything here is generated from `results/runs.jsonl`. Do not hand-edit tables.

## Procedure
1. `rh check --min-seeds <len(seeds)>` — fix any HARD FAIL that concerns missing runs first
   (paper-related fails are expected at this point).
2. Tables:
   - `rh table --group main` (all metrics, all tasks) -> results/tables/main.{md,tex}
   - `rh table --group abl_components --metrics <primary>`; one per ablation group
   - `rh compare --group main --metric <primary>` and for each ablation group
3. Figures (IEEE column width by default, `--wide` for double column):
   - `rh fig bars --group main --metric <primary>`
   - `rh fig ablation --group abl_components --metric <primary> --task <primary task>`
   - `rh fig sweep --group sweep_<p> --metric <primary> --param <p>` (`--logx` if log-spaced)
   - `rh fig curves --glob "results/raw/**/curve.csv" --smooth 5` if curves were saved
   - Any figure that explains the *mechanism* (e.g. a qualitative example, an analysis plot):
     write a script under `results/scripts/`, import `rh.figures` for palette/rcParams, save
     to results/figures as pdf+png.
   Open each PNG (Read tool) and check labels, overlap, legibility at 3.5 in width.
4. `results/RESULTS.md`: paste every markdown table, embed every PNG, and under each one write
   the 2-3 sentence takeaway with the significance numbers. Tie each hypothesis in research.yaml
   to a verdict: supported / partially / refuted, with the table row that decides it.
5. `rh paper sync` to copy .tex tables and .pdf figures into paper/generated/.
6. `rh verdict` — writes results/VERDICT.md with the ambition-ladder tier and exactly what blocks
   the next tier. Paste its header into RESULTS.md. This decides whether the orchestrator enters
   the improve phase (tier < target) or proceeds to the paper.

## Exit criteria
- results/tables/main.tex and .md exist; one table per ablation/sweep group.
- >= 3 figures in results/figures (bars, ablation, sweep or curves) as pdf+png.
- results/RESULTS.md has a verdict per hypothesis.
- `rh check` reports no run-related hard fails.
- results/VERDICT.md exists (any tier).
