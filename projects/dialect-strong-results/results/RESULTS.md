# Results — dialect-strong-results (generated 2026-09-15 from results/runs.jsonl and the DIALECT studies of record)

# Verdict: tier 1 (marginal) — target tier 4 (groundbreaking)

Method: DIALECT-XP | primary metric: crossplay_gap_aligned | primary task: cocarry

| Task | Ours | Best baseline | Their mean | Rel. gain | p | Cohen d | n |
|---|---|---|---|---|---|---|---|
| cocarry | 0.2653 | Oracle-relabelling | 0.274 | +3.2% | 0.513 | 0.11 | 10 |


The machine verdict compares the champion against the strongest *registered* comparator, which is the
probe-selected best single relabelling (a ceiling, not a prior method): the aligner is not better than
that ceiling, and that is the honest primary reading. Against the two prior-method comparators (global
G, Other-Play-style; no alignment) the champion is significantly better (paired p = 2.3e-05 and
1.1e-07). By the pre-registered ambition ladder (research.yaml `tier_definitions`) the result sits at
tier 2–3: aligned recovery of 60 % at K = 4 (below the 70 % bar) with both switches visible, though
the rate switch runs in the *opposite* direction from the pre-registered prediction.

## 1. Main table (group `main`; VAL success on the five tasks, cross-play metrics on co-carry)

| Method | Task | crossplay_gap_aligned | crossplay_gap_unaligned | recovery_fraction | val_success | decoder_transfer_acc | bits_per_decision | n |
|---|---|---|---|---|---|---|---|---|
| AE-ground | speaker_listener | — | — | — | 0.24 ± 0.10 | — | — | 10 |
| RIAL | speaker_listener | — | — | — | 0.20 ± 0.05 | — | — | 10 |
| Eccles-biases | speaker_listener | — | — | — | 0.22 ± 0.04 | — | — | 10 |
| ST-DRU | speaker_listener | — | — | — | 0.25 ± 0.06 | — | — | 10 |
| DRU | speaker_listener | — | — | — | 0.21 ± 0.05 | — | — | 10 |
| IB-VQ | speaker_listener | — | — | — | 0.26 ± 0.06 | — | — | 10 |
| Engineered | speaker_listener | — | — | — | **0.75 ± 0.03** | — | **1.29 ± 0.00** | 10 |
| Silence | speaker_listener | — | — | — | 0.23 ± 0.04 | — | — | 10 |
| Oracle | speaker_listener | — | — | — | _0.47 ± 0.13_ | — | — | 10 |
| DIALECT-XP | speaker_listener | — | — | — | 0.24 ± 0.07 | — | — | 10 |
| AE-ground | speaker_listener_dense | — | — | — | 0.28 ± 0.13 | — | — | 10 |
| RIAL | speaker_listener_dense | — | — | — | 0.23 ± 0.06 | — | — | 10 |
| Eccles-biases | speaker_listener_dense | — | — | — | 0.30 ± 0.05 | — | — | 10 |
| ST-DRU | speaker_listener_dense | — | — | — | 0.23 ± 0.05 | — | — | 10 |
| DRU | speaker_listener_dense | — | — | — | 0.24 ± 0.03 | — | — | 10 |
| IB-VQ | speaker_listener_dense | — | — | — | 0.28 ± 0.06 | — | — | 10 |
| Engineered | speaker_listener_dense | — | — | — | **0.78 ± 0.02** | — | **1.29 ± 0.00** | 10 |
| Silence | speaker_listener_dense | — | — | — | 0.21 ± 0.04 | — | — | 10 |
| Oracle | speaker_listener_dense | — | — | — | _0.75 ± 0.04_ | — | — | 10 |
| DIALECT-XP | speaker_listener_dense | — | — | — | 0.32 ± 0.05 | — | — | 10 |
| AE-ground | bimanual | — | — | — | 0.33 ± 0.06 | — | — | 10 |
| RIAL | bimanual | — | — | — | 0.33 ± 0.06 | — | — | 10 |
| Eccles-biases | bimanual | — | — | — | 0.47 ± 0.12 | — | — | 10 |
| ST-DRU | bimanual | — | — | — | 0.43 ± 0.16 | — | — | 10 |
| DRU | bimanual | — | — | — | 0.47 ± 0.19 | — | — | 10 |
| IB-VQ | bimanual | — | — | — | 0.38 ± 0.11 | — | — | 10 |
| Engineered | bimanual | — | — | — | **0.97 ± 0.08** | — | **1.29 ± 0.00** | 10 |
| Silence | bimanual | — | — | — | 0.28 ± 0.06 | — | — | 10 |
| Oracle | bimanual | — | — | — | _0.77 ± 0.20_ | — | — | 10 |
| DIALECT-XP | bimanual | — | — | — | 0.44 ± 0.12 | — | — | 10 |
| AE-ground | cocarry | — | — | — | 0.46 ± 0.10 | — | — | 10 |
| RIAL | cocarry | — | — | — | 0.91 ± 0.06 | — | — | 10 |
| Eccles-biases | cocarry | — | — | — | 0.81 ± 0.09 | — | — | 10 |
| ST-DRU | cocarry | — | — | — | _0.92 ± 0.12_ | — | — | 10 |
| DRU | cocarry | — | — | — | 0.85 ± 0.16 | — | — | 10 |
| IB-VQ | cocarry | — | — | — | 0.78 ± 0.13 | — | — | 10 |
| Engineered | cocarry | — | — | — | 0.92 ± 0.03 | — | **1.16 ± 0.00** | 10 |
| Silence | cocarry | — | — | — | 0.62 ± 0.13 | — | — | 10 |
| Oracle | cocarry | — | — | — | **0.98 ± 0.01** | — | — | 10 |
| Global-alignment-G | cocarry | 0.38 ± 0.08 | _0.66 ± 0.12_ | 0.42 ± 0.09 | — | _0.45 ± 0.00_ | — | 10 |
| Oracle-relabelling | cocarry | _0.27 ± 0.07_ | 0.66 ± 0.12 | _0.59 ± 0.07_ | — | 0.45 ± 0.00 | — | 10 |
| No-alignment | cocarry | 0.66 ± 0.12 | 0.66 ± 0.12 | 0.00 ± 0.00 | — | 0.45 ± 0.00 | — | 10 |
| DIALECT-XP | cocarry | **0.27 ± 0.08** | **0.66 ± 0.12** | **0.60 ± 0.10** | 0.81 ± 0.11 | **0.45 ± 0.00** | — | 10 |
| AE-ground | mission_fv_h48d8 | — | — | — | 0.68 ± 0.07 | — | — | 10 |
| RIAL | mission_fv_h48d8 | — | — | — | 0.68 ± 0.06 | — | — | 10 |
| Eccles-biases | mission_fv_h48d8 | — | — | — | 0.57 ± 0.04 | — | — | 10 |
| ST-DRU | mission_fv_h48d8 | — | — | — | _0.74 ± 0.06_ | — | — | 10 |
| DRU | mission_fv_h48d8 | — | — | — | 0.68 ± 0.06 | — | — | 10 |
| IB-VQ | mission_fv_h48d8 | — | — | — | 0.68 ± 0.06 | — | — | 10 |
| Engineered | mission_fv_h48d8 | — | — | — | **0.77 ± 0.06** | — | — | 10 |
| Silence | mission_fv_h48d8 | — | — | — | 0.68 ± 0.05 | — | — | 10 |
| Oracle | mission_fv_h48d8 | — | — | — | 0.69 ± 0.06 | — | — | 10 |
| DIALECT-XP | mission_fv_h48d8 | — | — | — | 0.71 ± 0.06 | — | — | 10 |

Mean ± std over seeds; bold = best, underline = second. Directions: crossplay_gap_aligned ↓, crossplay_gap_unaligned ↓, recovery_fraction ↑, val_success ↑, decoder_transfer_acc ↑, bits_per_decision ↓.

![fixes](figures/bars_fixes.png)

![references](figures/bars_references.png)

Takeaway: on the three arenas where DIAL/PPO self-play fails to emerge (speaker_listener, dense
speaker_listener, bimanual) and on the mission world, no emergence fix beats DIAL at matched rate and all
stay far below the oracle and engineered references. Co-carry is the exception: RIAL (0.91) and ST-DRU
(0.92) are above DIAL (0.81) and reach the engineered point (0.92); AE grounding hurts there (0.46).

```
                  task        ref          name      metric  ref_mean   mean     delta  n_ref  n   welch_p  paired_p  cohen_d
              bimanual DIALECT-XP     AE-ground val_success    0.4391 0.3328    0.1063     10 10   0.02234   0.04199    1.156
              bimanual DIALECT-XP           DRU val_success    0.4391  0.475  -0.03594     10 10    0.6166     0.602  -0.2287
              bimanual DIALECT-XP Eccles-biases val_success    0.4391 0.4656  -0.02656     10 10    0.6184    0.5773  -0.2267
              bimanual DIALECT-XP    Engineered val_success    0.4391  0.975   -0.5359     10 10 2.092e-09 3.925e-07   -5.396
              bimanual DIALECT-XP         IB-VQ val_success    0.4391 0.3844   0.05469     10 10     0.285    0.1289    0.493
              bimanual DIALECT-XP        Oracle val_success    0.4391 0.7719   -0.3328     10 10 0.0003662  0.001049   -2.061
              bimanual DIALECT-XP          RIAL val_success    0.4391 0.3328    0.1063     10 10   0.02234   0.04509    1.156
              bimanual DIALECT-XP        ST-DRU val_success    0.4391 0.4328   0.00625     10 10    0.9229    0.8939  0.04395
              bimanual DIALECT-XP       Silence val_success    0.4391 0.2844    0.1547     10 10  0.002228  0.006796      1.7
               cocarry DIALECT-XP     AE-ground val_success    0.8109 0.4562    0.3547     10 10 3.808e-07 2.791e-05    3.483
               cocarry DIALECT-XP           DRU val_success    0.8109 0.8531  -0.04219     10 10    0.5021    0.5647  -0.3073
               cocarry DIALECT-XP Eccles-biases val_success    0.8109 0.8094  0.001563     10 10    0.9721    0.9608  0.01589
               cocarry DIALECT-XP    Engineered val_success    0.8109 0.9156   -0.1047     10 10   0.01322   0.01505   -1.323
               cocarry DIALECT-XP         IB-VQ val_success    0.8109 0.7812   0.02969     10 10     0.592    0.6305   0.2443
               cocarry DIALECT-XP        Oracle val_success    0.8109 0.9797   -0.1688     10 10 0.0007235 0.0008242   -2.233
               cocarry DIALECT-XP          RIAL val_success    0.8109 0.9109      -0.1     10 10   0.02193   0.02664   -1.148
               cocarry DIALECT-XP        ST-DRU val_success    0.8109 0.9172   -0.1063     10 10   0.04686   0.08168  -0.9548
               cocarry DIALECT-XP       Silence val_success    0.8109 0.6234    0.1875     10 10  0.002247  0.009066    1.599
      mission_fv_h48d8 DIALECT-XP     AE-ground val_success    0.7141  0.675   0.03906     10 10    0.2008     0.263   0.5951
      mission_fv_h48d8 DIALECT-XP           DRU val_success    0.7141 0.6766    0.0375     10 10    0.1574    0.1645   0.6597
      mission_fv_h48d8 DIALECT-XP Eccles-biases val_success    0.7141 0.5687    0.1453     10 10 7.561e-06 1.008e-05    2.844
      mission_fv_h48d8 DIALECT-XP    Engineered val_success    0.7141 0.7734  -0.05937     10 10   0.03853   0.08366  -0.9987
      mission_fv_h48d8 DIALECT-XP         IB-VQ val_success    0.7141 0.6781   0.03594     10 10    0.1949    0.3137   0.6023
      mission_fv_h48d8 DIALECT-XP        Oracle val_success    0.7141 0.6859   0.02813     10 10    0.2916    0.3527   0.4859
      mission_fv_h48d8 DIALECT-XP          RIAL val_success    0.7141 0.6844   0.02969     10 10    0.2537    0.1659   0.5273
      mission_fv_h48d8 DIALECT-XP        ST-DRU val_success    0.7141 0.7391    -0.025     10 10    0.3681   0.03679   -0.413
      mission_fv_h48d8 DIALECT-XP       Silence val_success    0.7141 0.6844   0.02969     10 10    0.2358    0.1182   0.5489
      speaker_listener DIALECT-XP     AE-ground val_success    0.2391 0.2391         0     10 10         1         1        0
      speaker_listener DIALECT-XP           DRU val_success    0.2391 0.2125   0.02656     10 10    0.3099    0.2371    0.469
      speaker_listener DIALECT-XP Eccles-biases val_success    0.2391 0.2219   0.01719     10 10    0.4977     0.561   0.3106
      speaker_listener DIALECT-XP    Engineered val_success    0.2391 0.7469   -0.5078     10 10 3.436e-11 5.094e-09   -10.06
      speaker_listener DIALECT-XP         IB-VQ val_success    0.2391 0.2625  -0.02344     10 10     0.403     0.482  -0.3833
      speaker_listener DIALECT-XP        Oracle val_success    0.2391 0.4703   -0.2313     10 10 0.0002751  0.000966   -2.197
      speaker_listener DIALECT-XP          RIAL val_success    0.2391    0.2   0.03906     10 10    0.1492   0.07996   0.6767
      speaker_listener DIALECT-XP        ST-DRU val_success    0.2391 0.2484 -0.009375     10 10    0.7442    0.7723  -0.1482
      speaker_listener DIALECT-XP       Silence val_success    0.2391 0.2266    0.0125     10 10    0.6168    0.6209   0.2285
speaker_listener_dense DIALECT-XP     AE-ground val_success    0.3187 0.2797   0.03906     10 10    0.4001    0.4185   0.3901
speaker_listener_dense DIALECT-XP           DRU val_success    0.3187 0.2437     0.075     10 10  0.001831  0.001851    1.741
speaker_listener_dense DIALECT-XP Eccles-biases val_success    0.3187 0.3016   0.01719     10 10    0.4686     0.476   0.3312
speaker_listener_dense DIALECT-XP    Engineered val_success    0.3187 0.7828   -0.4641     10 10 7.973e-12   1.4e-09      -11
speaker_listener_dense DIALECT-XP         IB-VQ val_success    0.3187 0.2844   0.03437     10 10    0.2001    0.1944   0.5951
speaker_listener_dense DIALECT-XP        Oracle val_success    0.3187 0.7531   -0.4344     10 10 7.994e-13 1.329e-08   -9.383
speaker_listener_dense DIALECT-XP          RIAL val_success    0.3187 0.2344   0.08437     10 10  0.003269  0.008192    1.516
speaker_listener_dense DIALECT-XP        ST-DRU val_success    0.3187 0.2344   0.08437     10 10  0.002223  0.008192    1.595
speaker_listener_dense DIALECT-XP       Silence val_success    0.3187 0.2125    0.1062     10 10 0.0001175 0.0001663    2.261
```

Cross-play comparators on co-carry (per-seed rows, seed as cluster, both team roles):

```
   task        ref               name                metric  ref_mean   mean     delta  n_ref  n   welch_p  paired_p  cohen_d
cocarry DIALECT-XP Global-alignment-G crossplay_gap_aligned    0.2653  0.384   -0.1187     10 10  0.004142 2.277e-05   -1.468
cocarry DIALECT-XP       No-alignment crossplay_gap_aligned    0.2653 0.6604   -0.3951     10 10 1.755e-07 1.121e-07   -3.916
cocarry DIALECT-XP Oracle-relabelling crossplay_gap_aligned    0.2653  0.274 -0.008681     10 10     0.804    0.5134  -0.1127
```

## 2. Cross-play phase diagram (co-carry, K = 2/4/8/32 and fixed goal; seed-level cluster bootstrap)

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

![ablation](figures/ablation_abl_alignment_crossplay_gap_aligned.png)

![sweep](figures/sweep_sweep_K_K_crossplay_gap_aligned.png)

![recovery](figures/ablation_sweep_K_recovery.png)

## 3. Ablation groups (registry tables)

### abl_alignment
| Method | crossplay_gap_aligned | recovery_fraction | crossplay_gap_unaligned | n |
|---|---|---|---|---|
| Ours-align-none | 0.66 ± 0.12 | 0.00 ± 0.00 | **0.66 ± 0.12** | 10 |
| Ours-align-global | 0.38 ± 0.08 | 0.42 ± 0.09 | _0.66 ± 0.12_ | 10 |
| Ours-align-global_norm | 0.44 ± 0.08 | 0.33 ± 0.07 | 0.66 ± 0.12 | 10 |
| Ours-align-sem_ghat | 0.31 ± 0.08 | 0.53 ± 0.08 | 0.66 ± 0.12 | 10 |
| Ours-align-sem_global | 0.39 ± 0.09 | 0.41 ± 0.09 | 0.66 ± 0.12 | 10 |
| Ours-align-oracle_global | 0.27 ± 0.07 | 0.59 ± 0.07 | 0.66 ± 0.12 | 10 |
| Ours-align-shuffled | **0.26 ± 0.09** | **0.61 ± 0.10** | 0.66 ± 0.12 | 10 |
| Ours-align-random | 0.46 ± 0.11 | 0.30 ± 0.09 | 0.66 ± 0.12 | 10 |
| DIALECT-XP | _0.27 ± 0.08_ | _0.60 ± 0.10_ | 0.66 ± 0.12 | 10 |

Mean ± std over seeds; bold = best, underline = second. Directions: crossplay_gap_aligned ↓, recovery_fraction ↑, crossplay_gap_unaligned ↓.

```
   task        ref                     name                metric  ref_mean   mean     delta  n_ref  n   welch_p  paired_p  cohen_d
cocarry DIALECT-XP        Ours-align-global crossplay_gap_aligned    0.2653  0.384   -0.1187     10 10  0.004142 2.277e-05   -1.468
cocarry DIALECT-XP   Ours-align-global_norm crossplay_gap_aligned    0.2653 0.4425   -0.1773     10 10 9.389e-05 4.256e-07   -2.234
cocarry DIALECT-XP          Ours-align-none crossplay_gap_aligned    0.2653 0.6604   -0.3951     10 10 1.755e-07 1.121e-07   -3.916
cocarry DIALECT-XP Ours-align-oracle_global crossplay_gap_aligned    0.2653  0.274 -0.008681     10 10     0.804    0.5134  -0.1127
cocarry DIALECT-XP        Ours-align-random crossplay_gap_aligned    0.2653 0.4646   -0.1993     10 10 0.0001849 8.154e-07   -2.129
cocarry DIALECT-XP      Ours-align-sem_ghat crossplay_gap_aligned    0.2653 0.3122  -0.04687     10 10    0.2035  0.002443  -0.5902
cocarry DIALECT-XP    Ours-align-sem_global crossplay_gap_aligned    0.2653 0.3903    -0.125     10 10  0.004327 3.357e-05   -1.462
cocarry DIALECT-XP      Ours-align-shuffled crossplay_gap_aligned    0.2653 0.2606  0.004688     10 10    0.9019    0.6217  0.05594
```

Takeaway: identity relabelling (Δ +0.40, p = 1e-07) and a random per-cell permutation (Δ +0.20,
p = 8e-07) are far worse than Ĝ, so Ĝ carries information. But the shuffled-cell null (Δ +0.005,
p = 0.62) and the best single relabelling (Δ +0.009, p = 0.51) are indistinguishable from Ĝ: per-context
alignment is not a load-bearing component (decision #3), and the pre-registered Ĝ > G contrast
(Δ +0.12, p = 2e-05) is a solver effect, not context dependence.

### sweep_K
| Method | crossplay_gap_aligned | recovery_fraction | crossplay_gap_unaligned | n |
|---|---|---|---|---|
| Ours-K2 | 0.22 ± 0.12 | 0.50 ± 0.11 | **0.41 ± 0.17** | 10 |
| Ours-K4 | 0.27 ± 0.08 | 0.60 ± 0.10 | _0.66 ± 0.12_ | 10 |
| Ours-K8 | _0.11 ± 0.04_ | _0.85 ± 0.05_ | 0.75 ± 0.10 | 10 |
| Ours-K32 | **0.10 ± 0.03** | **0.88 ± 0.03** | 0.83 ± 0.03 | 10 |
| DIALECT-XP | 0.27 ± 0.08 | 0.60 ± 0.10 | 0.66 ± 0.12 | 10 |

Mean ± std over seeds; bold = best, underline = second. Directions: crossplay_gap_aligned ↓, recovery_fraction ↑, crossplay_gap_unaligned ↓.

```
   task        ref     name                metric  ref_mean   mean   delta  n_ref  n   welch_p  paired_p  cohen_d
cocarry DIALECT-XP  Ours-K2 crossplay_gap_aligned    0.2653 0.2165 0.04878     10 10    0.2996    0.2925   0.4796
cocarry DIALECT-XP Ours-K32 crossplay_gap_aligned    0.2653 0.1019  0.1634     10 10 8.375e-05 0.0001409    2.737
cocarry DIALECT-XP  Ours-K4 crossplay_gap_aligned    0.2653 0.2653       0     10 10         1       NaN        0
cocarry DIALECT-XP  Ours-K8 crossplay_gap_aligned    0.2653 0.1111  0.1542     10 10  0.000112 0.0004632    2.381
```

Takeaway: the aligned gap falls from 0.27 (K = 4) to 0.11 (K = 8, p = 5e-04) and 0.10 (K = 32,
p = 1e-04); recovery rises 0.50 → 0.60 → 0.85 → 0.88. Alignment works when the rate is slack, not
when it binds.

### abl_diversity (fixed goal) and abl_context (time-only cells)
| Method | crossplay_gap_aligned | recovery_fraction | crossplay_gap_unaligned | n |
|---|---|---|---|---|
| Ours-fixed-goal | _0.29 ± 0.07_ | _0.14 ± 0.12_ | **0.34 ± 0.05** | 10 |
| DIALECT-XP | **0.27 ± 0.08** | **0.60 ± 0.10** | _0.66 ± 0.12_ | 10 |

Mean ± std over seeds; bold = best, underline = second. Directions: crossplay_gap_aligned ↓, recovery_fraction ↑, crossplay_gap_unaligned ↓.

| Method | crossplay_gap_aligned | recovery_fraction | crossplay_gap_unaligned | n |
|---|---|---|---|---|
| Ours-context-time | _0.27 ± 0.04_ | _0.59 ± 0.04_ | **0.66 ± 0.12** | 10 |
| DIALECT-XP | **0.27 ± 0.08** | **0.60 ± 0.10** | _0.66 ± 0.12_ | 10 |

Mean ± std over seeds; bold = best, underline = second. Directions: crossplay_gap_aligned ↓, recovery_fraction ↑, crossplay_gap_unaligned ↓.

```
   task        ref            name                metric  ref_mean   mean    delta  n_ref  n  welch_p  paired_p  cohen_d
cocarry DIALECT-XP Ours-fixed-goal crossplay_gap_aligned    0.2653 0.2944 -0.02917     10 10   0.3976    0.3939  -0.3877
```
```
   task        ref              name                metric  ref_mean   mean     delta  n_ref  n  welch_p  paired_p  cohen_d
cocarry DIALECT-XP Ours-context-time crossplay_gap_aligned    0.2653 0.2691 -0.003819     10 10   0.8967    0.8268 -0.05912
```

Takeaway: with a fixed goal the messages have no task value (silence = oracle = 0.92) yet cross-play
still collapses (identity 0.58) and no relabelling restores it (oracle 0.77): receiver over-reliance
without message content. Context granularity (4 vs 36 cells) changes nothing (Δ 0.004, p = 0.83).

## 4. Emergence fixes at matched rate (H5), n = 10, VAL (selection split) and TEST (confirmatory)

# Emergence fixes at matched rate (H5) — metric `val_success`

n = 10 seeds per arm; mean ± 95% t-CI; paired differences are seed-paired with Holm correction within each arena's family of fixes (the reference arms are not corrected). Positive Δ = fix better. Coefficients were selected on speaker_listener seeds 0–2 (results/notes in the rh project).

## speaker_listener (`sl`)

| arm | success | Δ vs DIAL vq_k4 | p (Holm) | Δ vs silence | p | Δ vs oracle | p |
|---|---|---|---|---|---|---|---|
| *DIAL vq_k4* | 0.239 ± 0.047 | | | | | | |
| *silence* | 0.227 ± 0.029 | | | | | | |
| *oracle* | 0.470 ± 0.095 | | | | | | |
| *engineered* | 0.747 ± 0.020 | | | | | | |
| AE grounding (Lin 2021), λ=1 | 0.239 ± 0.068 | +0.000 ± 0.071 | 1.000 | +0.013 ± 0.079 | 0.729 | -0.231 ± 0.120 | 0.002 |
| Eccles biases (2019), λ=0.01 | 0.222 ± 0.030 | -0.017 ± 0.064 | 1.000 | -0.005 ± 0.033 | 0.752 | -0.248 ± 0.106 | 0.001 |
| IB penalty (Farooq & Iqbal 2026), λ=0.001 | 0.263 ± 0.040 | +0.023 ± 0.072 | 1.000 | +0.036 ± 0.045 | 0.105 | -0.208 ± 0.089 | 0.001 |
| RIAL (Foerster 2016) | 0.200 ± 0.034 | -0.039 ± 0.045 | 0.480 | -0.027 ± 0.045 | 0.215 | -0.270 ± 0.100 | 0.000 |
| DRU (Foerster 2016), 2 bits | 0.212 ± 0.033 | -0.027 ± 0.047 | 1.000 | -0.014 ± 0.038 | 0.426 | -0.258 ± 0.091 | 0.000 |
| ST-DRU (Vanneste 2022), 2 bits | 0.248 ± 0.043 | +0.009 ± 0.071 | 1.000 | +0.022 ± 0.059 | 0.425 | -0.222 ± 0.103 | 0.001 |

## speaker_listener (dense) (`sls`)

| arm | success | Δ vs DIAL vq_k4 | p (Holm) | Δ vs silence | p | Δ vs oracle | p |
|---|---|---|---|---|---|---|---|
| *DIAL vq_k4* | 0.319 ± 0.039 | | | | | | |
| *silence* | 0.212 ± 0.027 | | | | | | |
| *oracle* | 0.753 ± 0.026 | | | | | | |
| *engineered* | 0.783 ± 0.017 | | | | | | |
| AE grounding (Lin 2021), λ=1 | 0.280 ± 0.093 | -0.039 ± 0.104 | 0.837 | +0.067 ± 0.083 | 0.099 | -0.473 ± 0.101 | 0.000 |
| Eccles biases (2019), λ=0.01 | 0.302 ± 0.035 | -0.017 ± 0.052 | 0.837 | +0.089 ± 0.030 | 0.000 | -0.452 ± 0.056 | 0.000 |
| IB penalty (Farooq & Iqbal 2026), λ=0.001 | 0.284 ± 0.043 | -0.034 ± 0.055 | 0.583 | +0.072 ± 0.057 | 0.018 | -0.469 ± 0.038 | 0.000 |
| RIAL (Foerster 2016) | 0.234 ± 0.040 | -0.084 ± 0.057 | 0.041 | +0.022 ± 0.047 | 0.316 | -0.519 ± 0.042 | 0.000 |
| DRU (Foerster 2016), 2 bits | 0.244 ± 0.019 | -0.075 ± 0.039 | 0.011 | +0.031 ± 0.032 | 0.058 | -0.509 ± 0.031 | 0.000 |
| ST-DRU (Vanneste 2022), 2 bits | 0.234 ± 0.037 | -0.084 ± 0.057 | 0.041 | +0.022 ± 0.040 | 0.242 | -0.519 ± 0.049 | 0.000 |

## bimanual (`bm`)

| arm | success | Δ vs DIAL vq_k4 | p (Holm) | Δ vs silence | p | Δ vs oracle | p |
|---|---|---|---|---|---|---|---|
| *DIAL vq_k4* | 0.439 ± 0.083 | | | | | | |
| *silence* | 0.284 ± 0.040 | | | | | | |
| *oracle* | 0.772 ± 0.141 | | | | | | |
| *engineered* | 0.975 ± 0.057 | | | | | | |
| AE grounding (Lin 2021), λ=1 | 0.333 ± 0.042 | -0.106 ± 0.101 | 0.252 | +0.048 ± 0.044 | 0.033 | -0.439 ± 0.148 | 0.000 |
| Eccles biases (2019), λ=0.01 | 0.466 ± 0.085 | +0.027 ± 0.104 | 1.000 | +0.181 ± 0.094 | 0.002 | -0.306 ± 0.184 | 0.005 |
| IB penalty (Farooq & Iqbal 2026), λ=0.001 | 0.384 ± 0.075 | -0.055 ± 0.074 | 0.516 | +0.100 ± 0.086 | 0.028 | -0.388 ± 0.136 | 0.000 |
| RIAL (Foerster 2016) | 0.333 ± 0.042 | -0.106 ± 0.103 | 0.252 | +0.048 ± 0.048 | 0.048 | -0.439 ± 0.148 | 0.000 |
| DRU (Foerster 2016), 2 bits | 0.475 ± 0.136 | +0.036 ± 0.150 | 1.000 | +0.191 ± 0.159 | 0.024 | -0.297 ± 0.175 | 0.004 |
| ST-DRU (Vanneste 2022), 2 bits | 0.433 ± 0.117 | -0.006 ± 0.103 | 1.000 | +0.148 ± 0.115 | 0.017 | -0.339 ± 0.143 | 0.000 |

## co-carry (`cc`)

| arm | success | Δ vs DIAL vq_k4 | p (Holm) | Δ vs silence | p | Δ vs oracle | p |
|---|---|---|---|---|---|---|---|
| *DIAL vq_k4* | 0.811 ± 0.076 | | | | | | |
| *silence* | 0.623 ± 0.091 | | | | | | |
| *oracle* | 0.980 ± 0.005 | | | | | | |
| *engineered* | 0.916 ± 0.024 | | | | | | |
| AE grounding (Lin 2021), λ=1 | 0.456 ± 0.069 | -0.355 ± 0.103 | 0.000 | -0.167 ± 0.109 | 0.007 | -0.523 ± 0.067 | 0.000 |
| Eccles biases (2019), λ=0.01 | 0.809 ± 0.064 | -0.002 ± 0.070 | 1.000 | +0.186 ± 0.116 | 0.006 | -0.170 ± 0.062 | 0.000 |
| IB penalty (Farooq & Iqbal 2026), λ=0.001 | 0.781 ± 0.096 | -0.030 ± 0.135 | 1.000 | +0.158 ± 0.139 | 0.030 | -0.198 ± 0.096 | 0.001 |
| RIAL (Foerster 2016) | 0.911 ± 0.044 | +0.100 ± 0.085 | 0.133 | +0.287 ± 0.129 | 0.001 | -0.069 ± 0.043 | 0.006 |
| DRU (Foerster 2016), 2 bits | 0.853 ± 0.116 | +0.042 ± 0.160 | 1.000 | +0.230 ± 0.142 | 0.005 | -0.127 ± 0.111 | 0.030 |
| ST-DRU (Vanneste 2022), 2 bits | 0.917 ± 0.083 | +0.106 ± 0.123 | 0.327 | +0.294 ± 0.145 | 0.001 | -0.062 ± 0.084 | 0.127 |

## mission fv_h48d8 (`fv_h48d8`)

| arm | success | Δ vs DIAL vq_k4 | p (Holm) | Δ vs silence | p | Δ vs oracle | p |
|---|---|---|---|---|---|---|---|
| *DIAL vq_k4* | 0.714 ± 0.041 | | | | | | |
| *silence* | 0.684 ± 0.036 | | | | | | |
| *oracle* | 0.686 ± 0.042 | | | | | | |
| AE grounding (Lin 2021), λ=1 | 0.675 ± 0.052 | -0.039 ± 0.074 | 0.658 | -0.009 ± 0.056 | 0.713 | -0.011 ± 0.058 | 0.682 |
| Eccles biases (2019), λ=0.01 | 0.569 ± 0.031 | -0.145 ± 0.037 | 0.000 | -0.116 ± 0.044 | 0.000 | -0.117 ± 0.058 | 0.001 |
| IB penalty (Farooq & Iqbal 2026), λ=0.001 | 0.678 ± 0.044 | -0.036 ± 0.076 | 0.658 | -0.006 ± 0.065 | 0.832 | -0.008 ± 0.048 | 0.720 |
| RIAL (Foerster 2016) | 0.684 ± 0.039 | -0.030 ± 0.045 | 0.658 | +0.000 ± 0.051 | 1.000 | -0.002 ± 0.064 | 0.957 |
| DRU (Foerster 2016), 2 bits | 0.677 ± 0.040 | -0.037 ± 0.056 | 0.658 | -0.008 ± 0.037 | 0.644 | -0.009 ± 0.051 | 0.685 |
| ST-DRU (Vanneste 2022), 2 bits | 0.739 ± 0.045 | +0.025 ± 0.023 | 0.184 | +0.055 ± 0.040 | 0.013 | +0.053 ± 0.066 | 0.104 |

# Emergence fixes at matched rate (H5) — metric `test_success`

n = 10 seeds per arm; mean ± 95% t-CI; paired differences are seed-paired with Holm correction within each arena's family of fixes (the reference arms are not corrected). Positive Δ = fix better. Coefficients were selected on speaker_listener seeds 0–2 (results/notes in the rh project).

## speaker_listener (`sl`)

| arm | success | Δ vs DIAL vq_k4 | p (Holm) | Δ vs silence | p | Δ vs oracle | p |
|---|---|---|---|---|---|---|---|
| *DIAL vq_k4* | 0.167 ± 0.028 | | | | | | |
| *silence* | 0.186 ± 0.029 | | | | | | |
| *oracle* | 0.381 ± 0.106 | | | | | | |
| AE grounding (Lin 2021), λ=1 | 0.206 ± 0.052 | +0.039 ± 0.067 | 0.892 | +0.020 ± 0.064 | 0.489 | -0.175 ± 0.096 | 0.003 |
| Eccles biases (2019), λ=0.01 | 0.194 ± 0.030 | +0.027 ± 0.041 | 0.892 | +0.008 ± 0.049 | 0.728 | -0.188 ± 0.093 | 0.001 |
| IB penalty (Farooq & Iqbal 2026), λ=0.001 | 0.188 ± 0.048 | +0.020 ± 0.047 | 0.945 | +0.002 ± 0.064 | 0.957 | -0.194 ± 0.090 | 0.001 |
| RIAL (Foerster 2016) | 0.195 ± 0.048 | +0.028 ± 0.060 | 0.945 | +0.009 ± 0.052 | 0.691 | -0.186 ± 0.129 | 0.010 |
| DRU (Foerster 2016), 2 bits | 0.197 ± 0.030 | +0.030 ± 0.039 | 0.709 | +0.011 ± 0.043 | 0.580 | -0.184 ± 0.127 | 0.010 |
| ST-DRU (Vanneste 2022), 2 bits | 0.181 ± 0.028 | +0.014 ± 0.045 | 0.945 | -0.005 ± 0.041 | 0.803 | -0.200 ± 0.099 | 0.001 |

## speaker_listener (dense) (`sls`)

| arm | success | Δ vs DIAL vq_k4 | p (Holm) | Δ vs silence | p | Δ vs oracle | p |
|---|---|---|---|---|---|---|---|
| *DIAL vq_k4* | 0.202 ± 0.040 | | | | | | |
| *silence* | 0.127 ± 0.017 | | | | | | |
| *oracle* | 0.694 ± 0.035 | | | | | | |
| AE grounding (Lin 2021), λ=1 | 0.222 ± 0.079 | +0.020 ± 0.089 | 1.000 | +0.095 ± 0.079 | 0.023 | -0.472 ± 0.088 | 0.000 |
| Eccles biases (2019), λ=0.01 | 0.206 ± 0.031 | +0.005 ± 0.041 | 1.000 | +0.080 ± 0.041 | 0.002 | -0.487 ± 0.046 | 0.000 |
| IB penalty (Farooq & Iqbal 2026), λ=0.001 | 0.220 ± 0.058 | +0.019 ± 0.050 | 1.000 | +0.094 ± 0.065 | 0.010 | -0.473 ± 0.076 | 0.000 |
| RIAL (Foerster 2016) | 0.134 ± 0.025 | -0.067 ± 0.059 | 0.161 | +0.008 ± 0.023 | 0.464 | -0.559 ± 0.047 | 0.000 |
| DRU (Foerster 2016), 2 bits | 0.136 ± 0.036 | -0.066 ± 0.056 | 0.161 | +0.009 ± 0.042 | 0.622 | -0.558 ± 0.055 | 0.000 |
| ST-DRU (Vanneste 2022), 2 bits | 0.148 ± 0.025 | -0.053 ± 0.052 | 0.188 | +0.022 ± 0.029 | 0.127 | -0.545 ± 0.044 | 0.000 |

## bimanual (`bm`)

| arm | success | Δ vs DIAL vq_k4 | p (Holm) | Δ vs silence | p | Δ vs oracle | p |
|---|---|---|---|---|---|---|---|
| *DIAL vq_k4* | 0.442 ± 0.094 | | | | | | |
| *silence* | 0.377 ± 0.039 | | | | | | |
| *oracle* | 0.816 ± 0.116 | | | | | | |
| AE grounding (Lin 2021), λ=1 | 0.344 ± 0.024 | -0.098 ± 0.099 | 0.254 | -0.033 ± 0.042 | 0.111 | -0.472 ± 0.110 | 0.000 |
| Eccles biases (2019), λ=0.01 | 0.439 ± 0.112 | -0.003 ± 0.154 | 1.000 | +0.062 ± 0.131 | 0.309 | -0.377 ± 0.178 | 0.001 |
| IB penalty (Farooq & Iqbal 2026), λ=0.001 | 0.359 ± 0.099 | -0.083 ± 0.108 | 0.467 | -0.017 ± 0.113 | 0.739 | -0.456 ± 0.145 | 0.000 |
| RIAL (Foerster 2016) | 0.344 ± 0.024 | -0.098 ± 0.081 | 0.136 | -0.033 ± 0.042 | 0.111 | -0.472 ± 0.110 | 0.000 |
| DRU (Foerster 2016), 2 bits | 0.455 ± 0.127 | +0.013 ± 0.182 | 1.000 | +0.078 ± 0.140 | 0.239 | -0.361 ± 0.149 | 0.000 |
| ST-DRU (Vanneste 2022), 2 bits | 0.436 ± 0.117 | -0.006 ± 0.121 | 1.000 | +0.059 ± 0.129 | 0.326 | -0.380 ± 0.120 | 0.000 |

## co-carry (`cc`)

| arm | success | Δ vs DIAL vq_k4 | p (Holm) | Δ vs silence | p | Δ vs oracle | p |
|---|---|---|---|---|---|---|---|
| *DIAL vq_k4* | 0.772 ± 0.087 | | | | | | |
| *silence* | 0.627 ± 0.106 | | | | | | |
| *oracle* | 0.939 ± 0.012 | | | | | | |
| AE grounding (Lin 2021), λ=1 | 0.441 ± 0.054 | -0.331 ± 0.100 | 0.000 | -0.186 ± 0.112 | 0.005 | -0.498 ± 0.052 | 0.000 |
| Eccles biases (2019), λ=0.01 | 0.780 ± 0.083 | +0.008 ± 0.108 | 0.873 | +0.153 ± 0.136 | 0.031 | -0.159 ± 0.077 | 0.001 |
| RIAL (Foerster 2016) | 0.863 ± 0.034 | +0.091 ± 0.086 | 0.083 | +0.236 ± 0.133 | 0.003 | -0.077 ± 0.026 | 0.000 |

Mission fv_h48d8 reference checkpoints predate checkpoint saving, so the mission rows are VAL only.

## 5. Hypothesis verdicts

| id | statement (short) | verdict | deciding row |
|---|---|---|---|
| H1 (primary) | Ĝ-aligned cross-play ≡ self-play at vq_k4 (TOST 0.05) | **refuted** | aligned gap 0.265 [0.204, 0.339]; TOST fails at every K, including with the oracle-relabelling ceiling (residual 0.274 [0.204, 0.324]) |
| H2 | Ĝ > G; shuffled null does not beat G | **partially** (formally supported, mechanistically refuted) | Ĝ − G = 0.119 [0.053, 0.186] (p = 2e-05) but shuffled = Ĝ (Δ 0.005) and best single relabelling = Ĝ (Δ 0.009): no context dependence |
| H3a | slack rate (vq_k32) lowers recovery by ≥ 0.2 | **refuted, opposite direction** | recovery 0.88 at K = 32 vs 0.60 at K = 4 (gap Δ = 0.163, p = 1e-04) |
| H3b | fixed goal lowers recovery by ≥ 0.2 | **partially** | recovery 0.15 (Ĝ) vs 0.60, but the fixed-goal messages have no task value, so the switch is a receiver artefact, not an orbit effect |
| H4 | aligned decoder ≥ within − 0.05; unaligned ≤ chance + 0.05 | **refuted** (aligned 0.450 vs within 0.595 at K = 4; unaligned 0.282 < chance 0.430 satisfies the second half) | decoder table in §2 |
| H5 | each fix < 50 % of the engineered gain on sl and bm | **supported** | every fix ≤ +0.04 vs DIAL on sl/sls/bm/mission; engineered gain 0.52 (sl), 0.69 (bm) |
| H5a | DRU ≥ 50 % of engineered gain on sls, < 50 % on sl | **refuted** (DRU 0.244 on sls = +0.03 vs silence, 6 % of the engineered gain) | fixes table §4 |
| H5b | AE-grounded VQ or ST-DRU ≥ 50 % of engineered gain on sl | **not triggered** | AE 0.239 = DIAL; ST-DRU 0.248 |
| H7 | early receiver TV predicts final success | **not run** (early-TV logging was not added; deprioritised for the cross-play leg) | — |

New findings not pre-registered (recorded in results/notes/2026-09-14_setup_finding.md before the
n = 10 tables were read for them): identity relabelling is worse than a random one; comm-trained
receivers collapse without a message (silence 0.125 vs the silence-trained arm 0.62); sender partitions
agree up to relabelling on 74 % (K = 4) to 80 % (K = 8, 32) of achievable steps, so most of the K = 4
residual is receiver brittleness; RIAL and ST-DRU beat DIAL on co-carry.
