# Ablation notes (co-carry, n = 10 seeds; numbers from `results/notes/cc_crossplay_phase_diagram.md`, generated in DIALECT by `scripts/crossplay_summary.py`)

Each cross-play study is one registry row (point estimate); the seed-level statistics below are the
cluster-bootstrap contrasts from the study JSONs (2000 resamples over seeds, ordered pairs of distinct
seeds). "Δ" is the difference in off-diagonal cross-play success; P(≤0) is the bootstrap one-sided
probability that the contrast is ≤ 0.

## Components (group `abl_alignment`, K = 4 unless stated)
| variant | cross-play | Δ vs Ours (Ĝ) | significance | reading |
|---|---|---|---|---|
| Ours (Ĝ, per-cell) | 0.546 [0.468, 0.624] | — | — | recovery 0.60 [0.47, 0.70]; gap to self-play 0.265 [0.204, 0.339] |
| w/o alignment (identity) | 0.151 [0.107, 0.235] | −0.395 | P(≤0)=0.000 | identity is *worse than random*: a consistent wrong map misleads the receiver |
| random per-cell permutation (null) | 0.346 [0.306, 0.385] | −0.199 [−0.274, −0.127] | P(≤0)=0.000 | Ĝ carries information at K = 4 and 8; **not** at K = 2 (Δ = 0.020 [−0.030, 0.074]) |
| w/o per-context (global G, Hungarian) | 0.427 [0.341, 0.534] | −0.119 [−0.186, −0.053] | P(≤0)=0.000 | the pre-registered H2 contrast; see the two rows below before reading it as context dependence |
| normalised G | 0.368 [0.277, 0.474] | −0.178 | n.s. vs G (Δ −0.059 [−0.128, 0.009]) | re-weighting cells does not rescue the single-permutation solver |
| best single relabelling (oracle ceiling) | 0.537 [0.465, 0.623] | −0.009 [−0.058, 0.049] | P(≤0)=0.366 (n.s.) | **a single relabelling does as well as Ĝ** at K = 4 and better at K = 8 (Δ +0.037 [0.008, 0.076]); Ĝ > G is a solver effect, not context dependence |
| shuffled cells (null) | 0.550 [0.481, 0.632] | +0.005 [−0.037, 0.047] | n.s. at every K | cell identity carries no information: P2 negative |
| semantic Ĝ / semantic G | 0.499 / 0.421 | −0.047 / −0.125 | — | white-box pairing does not beat time pairing |
| silence (zero message) | 0.125 [0.104, 0.148] | −0.421 | — | comm-trained receivers collapse without a message (silence-trained arm: 0.62) |
| modal (partner's per-cell mode) | 0.189 [0.160, 0.216] | −0.357 | — | right statistics, no information: still collapse → receiver over-reliance |

Mechanistic summary: alignment recovers 60 % of the gap at K = 4 because the ten seeds' senders agree
up to relabelling on 74 % of achievable steps (partition diagnostic), and *any* good single
relabelling gets the same recovery; what alignment cannot recover is receiver brittleness (silence /
modal rows) plus the remaining sender disagreement. Per-context alignment is not a component that
matters; it can be dropped from the method story (recorded with `rh decide`).

## Sweep (group `sweep_K`): K = 2 / 4 / 8 / 32
| K | self-play | Ĝ cross-play | recovery | residual after oracle relabelling | gap to oracle self-play |
|---|---|---|---|---|---|
| 2 | 0.672 | 0.455 | 0.476 [0.364, 0.609] | 0.301 [0.196, 0.392] | 0.31 |
| 4 | 0.811 | 0.546 | 0.598 [0.474, 0.698] | 0.274 [0.204, 0.324] | 0.17 |
| 8 | 0.892 | 0.781 | 0.852 [0.775, 0.934] | 0.074 [0.036, 0.107] | 0.09 |
| 32 | 0.956 | 0.854 | 0.877 [0.839, 0.913] | — (oracle mode not run at K = 32) | 0.02 |
Recovery rises monotonically with rate; the residual after the best relabelling tracks how far self-play
is from the optimum. This is the *opposite* of H3a's naive reading (alignment should work when the rate
binds): it works when the rate is slack.

## Robustness
- `abl_diversity` (fixed goal): silence = oracle = 0.92, identity cross-play 0.576, Ĝ 0.623, oracle
  relabelling 0.772. With nothing to say there is no orbit; the collapse is a receiver artefact.
- `abl_context` (time-only, 4 cells): Ĝ 0.542 vs 0.546 with 36 cells; shuffled = Ĝ again. Context
  granularity is irrelevant, consistent with the null results above.
