# THEORY.md — what the cross-play residual is made of (improve iteration 004)

## Setting
Two teams trained independently (seeds i, j) with a rate-limited channel of K codewords. T3 (paper,
`theory/t3_identifiability.md`) says: under A3/A4/A9 the *optimal* protocol is unique up to the
relabelling group Ĝ. Empirically PPO's protocols are ε-suboptimal, and cross-play after the best
relabelling still loses a residual ρ_ij = S_i − X^*_ij (S = self-play success, X^* = mixed-team success
under the best single relabelling, selected on probe episodes).

## Proposition 1 (residual decomposition, informal)
Let a_ij ∈ [0, 1] be the fraction of decision steps on which sender j's code, after the best
relabelling, equals the code sender i would have emitted in the same state (the *orbit agreement*,
measured teacher-forced), and let β_i = (S_i − Z_i)/S_i be receiver i's *dependence* on the channel,
where Z_i is the team's success when the message is removed. Assume (i) success is a
per-episode 0/1 outcome monotone in the number of correctly decoded steps, (ii) a mis-decoded step
costs at most what a missing message costs, and (iii) the two error sources act on disjoint steps.
Then
    ρ_ij ≤ (1 − a_ij) · S_i · c_1 + β_i · S_i · c_2,
with c_1, c_2 ≤ 1 population constants (the per-step loss of success per disagreeing, resp.
per unreadable, step). In words: **no relabelling can close a gap that comes from senders carving
the state differently (first term) or from receivers that fall over when the code statistics
shift (second term)**, and the two add.

Sketch. Fix an episode. Steps split into those where the relabelled foreign code equals the home
code (the receiver is in distribution: no loss) and those where it differs. On a differing step the
receiver acts on a wrong-but-valid code; by (ii) the expected loss is at most the loss of a missing
message on that step, which summed over the episode is bounded by the dependence β_i · S_i
(the message's whole contribution). The fraction of differing steps is 1 − a_ij; by (i) and (iii)
the expected success loss is at most linear in each term with constants c_1, c_2 ≤ 1. □

The interesting content is not the bound but its two *measurable* regressors: the orbit distance
is a property of the senders (T3's object), the dependence is a property of the receivers
(absent from T3). Corollary: a training change that lowers β (dropout, other-play) can only shrink
the second term, and other-play makes a_ij irrelevant by making receivers label-invariant, which
is why iteration 003 collapsed self-play — a label-invariant receiver forfeits log₂K! bits of the
labelling; a change that raises a_ij needs the senders to land on a common partition (slack rate
does this: a rises 0.51 → 0.74 → 0.80 from K = 2 → 4 → 8).

## Numerical check (pre-registered in iterations/004.md)
`results/scripts/check_decomposition.py` fits ρ = b1·(1 − a)·S + b2·β·S across the seven
co-carry populations and reports R², the coefficients and leave-one-out errors. The prediction is
R² ≥ 0.8 with b1, b2 > 0 and max |LOO| ≤ 0.06. Output: `results/tables/decomposition_check.md`.

## Limits
Seven populations, two regressors: this is a consistency check of a decomposition, not a test of a
sharp bound; c_1, c_2 are fitted, not derived. Assumption (iii) fails when a differing code also
changes the receiver's later belief (recurrent receivers), which would make the terms interact;
the LOO errors tell how much that matters here.
