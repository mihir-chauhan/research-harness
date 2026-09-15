# Verdict: tier 1 (marginal) — target tier 4 (groundbreaking)

Method: DIALECT-XP | primary metric: crossplay_gap_aligned | primary task: cocarry

| Task | Ours | Best baseline | Their mean | Rel. gain | p | Cohen d | n |
|---|---|---|---|---|---|---|---|
| cocarry | 0.2653 | Oracle-relabelling | 0.274 | +3.2% | 0.513 | 0.11 | 10 |

| Ablation | Delta vs full | p | Matters? |
|---|---|---|---|
| Ours-align-none | -0.3951 | 1.12e-07 | yes |
| Ours-align-global | -0.1187 | 2.28e-05 | yes |
| Ours-align-global_norm | -0.1773 | 4.26e-07 | yes |
| Ours-align-sem_ghat | -0.04687 | 0.00244 | yes |
| Ours-align-sem_global | -0.125 | 3.36e-05 | yes |
| Ours-align-oracle_global | -0.008681 | 0.513 | NO |
| Ours-align-shuffled | +0.004688 | 0.622 | NO |
| Ours-align-random | -0.1993 | 8.15e-07 | yes |
| Ours-K2 | +0.04878 | 0.292 | NO |
| Ours-K4 | -0 | nan | NO |
| Ours-K8 | +0.1542 | 0.000463 | NO |
| Ours-K32 | +0.1634 | 0.000141 | NO |
| Ours-fixed-goal | -0.02917 | 0.394 | NO |
| Ours-context-time | -0.003819 | 0.827 | NO |

## Why this tier
- not significant on: cocarry

## To reach the next tier
- p < 0.05 on every task (more seeds or a larger effect)

TARGET NOT REACHED
