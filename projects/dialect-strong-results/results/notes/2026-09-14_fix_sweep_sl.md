# Validation sweep of the emergence fixes (speaker_listener, seeds 0–2, 2M steps, VAL success)

Reference (n = 10, results/arenas/sl_frontier_table.md in DIALECT): no_comm 0.227, vq_k4 0.239, cat_k4 0.208, oracle 0.470, engineered 0.747.

| arm | coefficient | mean VAL success (n = 3) |
|---|---|---|
| AE grounding (Lin) | 0.1 / **1.0** / 10 | 0.250 / **0.349** / 0.344 |
| Eccles biases | **0.01** / 0.1 / 1.0 | **0.219** / 0.083 / 0.078 |
| IB penalty | **0.001** / 0.01 / 0.1 | **0.281** / 0.234 / 0.255 |
| RIAL (cat_k4) | — | 0.177 |
| DRU (2 bits) | — | 0.224 |
| ST-DRU (2 bits) | — | 0.292 |

Selection rule (pre-stated): the coefficient with the best mean VAL success on speaker_listener seeds 0–2 is
promoted to n = 10 on every task; DRU/ST-DRU/RIAL have no coefficient. Selected: AE 1.0, Eccles 0.01,
IB 0.001. Bold = promoted. Eccles' signalling bias collapses the policy at ≥ 0.1 (below silence);
RIAL is below silence; only AE grounding and ST-DRU are clearly above the DIAL vq_k4 arm at n = 3.
