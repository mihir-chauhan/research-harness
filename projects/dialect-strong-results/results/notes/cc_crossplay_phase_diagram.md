# Cross-play phase diagram — tag `cc`, context `time_region`

n = 10 seeds per condition; entries are off-diagonal means over ordered seed pairs on 64 held-out VAL episodes with seed-level cluster-bootstrap 95% CIs (128 probe episodes for alignment). Modes: `none` identity relabelling; `random` an independent random permutation per cell (information-free null); `global` pooled Hungarian; `global_norm` Hungarian on per-cell-normalised counts; `oracle_global` best single relabelling selected on the probe keys (ceiling, not a method); `ghat` per-cell Hungarian (Ĝ); `shuffled` Ĝ with cell labels permuted (null for context-dependence); `sem_*` white-box pairing through (cell, engineered symbol).

| quantity | vq_k2 (K=2) | vq_k4 (K=4) | vq_k8 (K=8) | vq_k32 (K=32) |
|---|---|---|---|---|
| self-play | 0.672 [0.591, 0.759] | 0.811 [0.745, 0.869] | 0.892 [0.834, 0.944] | 0.956 [0.942, 0.970] |
| none cross-play | 0.259 [0.166, 0.403] | 0.151 [0.107, 0.235] | 0.142 [0.108, 0.184] | 0.130 [0.102, 0.168] |
| silence cross-play | 0.203 [0.138, 0.282] | 0.125 [0.104, 0.148] | 0.116 [0.106, 0.128] | 0.120 [0.097, 0.142] |
| modal cross-play | 0.297 [0.217, 0.384] | 0.189 [0.160, 0.216] | 0.220 [0.197, 0.246] | 0.224 [0.192, 0.256] |
| random cross-play | 0.435 [0.385, 0.488] | 0.346 [0.306, 0.385] | 0.325 [0.293, 0.355] | 0.332 [0.298, 0.366] |
| global cross-play | 0.368 [0.296, 0.468] | 0.427 [0.341, 0.534] | 0.753 [0.635, 0.890] | 0.806 [0.760, 0.850] |
| global_norm cross-play | 0.363 [0.292, 0.468] | 0.368 [0.277, 0.474] | 0.722 [0.601, 0.870] | 0.734 [0.650, 0.816] |
| ghat cross-play | 0.455 [0.371, 0.542] | 0.546 [0.468, 0.624] | 0.781 [0.688, 0.885] | 0.854 [0.820, 0.884] |
| shuffled cross-play | 0.475 [0.412, 0.551] | 0.550 [0.481, 0.632] | 0.791 [0.705, 0.890] | 0.862 [0.826, 0.896] |
| sem_global cross-play | 0.335 [0.248, 0.452] | 0.421 [0.335, 0.540] | 0.748 [0.622, 0.890] | 0.770 [0.679, 0.837] |
| sem_ghat cross-play | 0.416 [0.350, 0.506] | 0.499 [0.422, 0.571] | 0.763 [0.677, 0.859] | 0.835 [0.785, 0.876] |
| ghat recovery fraction | 0.476 [0.364, 0.609] | 0.598 [0.474, 0.698] | 0.852 [0.775, 0.934] | 0.877 [0.839, 0.913] |
| sem_ghat recovery fraction | 0.381 [0.237, 0.496] | 0.527 [0.417, 0.622] | 0.828 [0.753, 0.908] | 0.854 [0.798, 0.897] |
| residual gap after oracle relabelling (self − oracle_global) | 0.301 [0.196, 0.392] | 0.274 [0.204, 0.324] | 0.074 [0.036, 0.107] | — |
| Ĝ − G (Hungarian) | 0.088 [0.052, 0.136] (P(≤0) = 0.000) | 0.119 [0.053, 0.186] (P(≤0) = 0.000) | 0.028 [-0.012, 0.059] (P(≤0) = 0.084) | 0.048 [0.024, 0.076] (P(≤0) = 0.001) |
| Ĝ − shuffled-cell null | -0.019 [-0.053, 0.014] (P(≤0) = 0.859) | -0.005 [-0.047, 0.037] (P(≤0) = 0.591) | -0.010 [-0.043, 0.018] (P(≤0) = 0.741) | -0.008 [-0.027, 0.011] (P(≤0) = 0.816) |
| Ĝ − random-permutation null | 0.020 [-0.030, 0.074] (P(≤0) = 0.204) | 0.199 [0.127, 0.274] (P(≤0) = 0.000) | 0.456 [0.367, 0.553] (P(≤0) = 0.000) | 0.522 [0.483, 0.560] (P(≤0) = 0.000) |
| normalised G − G | -0.005 [-0.028, 0.014] (P(≤0) = 0.748) | -0.059 [-0.128, 0.009] (P(≤0) = 0.952) | -0.031 [-0.092, 0.001] (P(≤0) = 0.972) | -0.072 [-0.162, 0.007] (P(≤0) = 0.954) |

Decoder consistency (lookup code → engineered symbol; fitted on seed A, applied to seed B's codes after Ĝ relabelling):

| quantity | vq_k2 (K=2) | vq_k4 (K=4) | vq_k8 (K=8) | vq_k32 (K=32) |
|---|---|---|---|---|
| within-seed | 0.616 | 0.595 | 0.635 | 0.651 |
| aligned Ĝ (B → A) | 0.462 | 0.450 | 0.534 | 0.567 |
| unaligned | 0.416 | 0.282 | 0.196 | 0.133 |
| majority chance | 0.426 | 0.430 | 0.412 | 0.376 |
| aligned semantic Ĝ | 0.527 | 0.496 | 0.571 | 0.602 |

P3 (snap-in) Spearman ρ(off-diagonal cross-play, min self-play of the pair): vq_k2: ghat 0.29, oracle_global 0.17; vq_k4: ghat 0.19, oracle_global 0.35; vq_k8: ghat 0.76, oracle_global 0.69; vq_k32: ghat 0.19

Companion table for `ccfix_vq_k4` (same tag conventions):

| quantity | value |
|---|---|
| self-play | 0.917 [0.911, 0.923] |
| none cross-play | 0.576 [0.501, 0.649] |
| silence cross-play | 0.570 [0.478, 0.676] |
| modal cross-play | 0.612 [0.504, 0.724] |
| random cross-play | 0.695 [0.610, 0.769] |
| global cross-play | 0.588 [0.482, 0.690] |
| global_norm cross-play | 0.593 [0.491, 0.695] |
| oracle_global cross-play | 0.772 [0.702, 0.822] |
| ghat cross-play | 0.623 [0.525, 0.721] |
| shuffled cross-play | 0.630 [0.524, 0.740] |
| sem_global cross-play | 0.589 [0.482, 0.692] |
| sem_ghat cross-play | 0.623 [0.529, 0.719] |
| residual gap after oracle relabelling | 0.146 [0.094, 0.217] |

Partition agreement (message-blind senders on identical states; chance-adjusted = (agreement − 1/K) / (ceiling − 1/K)):

| quantity | vq_k2 (K=2) | vq_k4 (K=4) | vq_k8 (K=8) | vq_k32 (K=32) |
|---|---|---|---|---|
| cross-seed NMI | 0.076 [0.038, 0.115] | 0.189 [0.161, 0.218] | 0.253 [0.231, 0.276] | 0.350 [0.325, 0.377] |
| best-relabelling agreement | 0.722 [0.652, 0.795] | 0.634 [0.578, 0.692] | 0.619 [0.582, 0.668] | 0.502 [0.471, 0.534] |
| within-run ceiling (real vs blind) | 0.932 | 0.771 | 0.740 | 0.621 |
| chance (1/K) | 0.500 | 0.250 | 0.125 | 0.031 |
| chance-adjusted agreement | 0.51 | 0.74 | 0.80 | 0.80 |
