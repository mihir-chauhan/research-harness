# Ablation design (co-carry, n = 10 seeds, all on the studies of record in DIALECT `results/crossplay/`)

The champion is the Ĝ-aligned cross-play study at vq_k4 (`main__ours.yaml`). Its components
(research.yaml `method.components`) are the per-context alignment, the mixed-team cross-play matrix
and the cross-seed decoder. Every ablation below is evaluated on the same 90 ordered seed pairs,
the same 128 probe episodes and the same 64 VAL keys, with seed-level cluster-bootstrap CIs
computed in DIALECT (`scripts/crossplay_summary.py` → `results/crossplay/cc_summary.md`); the
registry rows carry the point estimates (one study = one row).

## Components (group `abl_alignment`)
| variant | removes / replaces | config |
|---|---|---|
| Ours w/o alignment (`none`) | identity relabelling | abl_alignment__none |
| Ours w/o per-context (`global`) | one pooled Hungarian permutation (the Other-Play-style G) | abl_alignment__global |
| Ours w/ normalised G | pooled Hungarian on per-cell-normalised counts | abl_alignment__global_norm |
| Ours w/ semantic pairing (`sem_ghat`, `sem_global`) | codes paired through (cell, engineered symbol) instead of time | abl_alignment__sem_* |
| **Ceiling**: best single relabelling (`oracle_global`) | selected on probe keys, not a method | abl_alignment__oracle_global |
| **Nulls**: `shuffled` (Ĝ on permuted cells), `random` (random perm per cell), `silence`, `modal` | information-free / receiver-brittleness controls | abl_alignment__shuffled, __random (silence/modal in the study JSON) |

Naive combination a reviewer would propose: "just solve one permutation" = `global`; the fairer
naive version is `oracle_global`, which we include as the ceiling.

## Sensitivity sweep (group `sweep_K`): codebook size K ∈ {2, 4, 8, 32} (bits 1, 2, 3, 5)
Same study at each rate; reads the rate-binding switch (H3a) and the residual-vs-K relation.

## Robustness axes
- `abl_diversity`: fixed-goal co-carry (no task diversity; H3b).
- `abl_context`: public context = time buckets only (4 cells instead of 36).
- Partition diagnostic (`--partition`) and decoder consistency accompany every point (DIALECT tables).

## Not run
Population-level cross-play (≥ 2 checkpoints per seed) and a stronger learner (more steps /
population-based training): CPU budget; listed as limitations.
