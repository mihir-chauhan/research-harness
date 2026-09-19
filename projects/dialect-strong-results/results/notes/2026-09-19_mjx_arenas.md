# Physical arenas in MuJoCo: what they are and what the first probes showed

2026-09-19. Three continuous-control arenas were added so the theory and the
emergence verdict are tested on physically simulated teams rather than only on grid
worlds. Each is a MuJoCo model stepped through MJX inside the existing JAX trainer, so
the same PPO code, the same channels and the same evaluation protocol apply.

## The arenas

| arena | team | hidden variable | payoff structure |
| --- | --- | --- | --- |
| `mjx_bimanual` | two Cartesian hands holding a bar | which of four ring targets | dense, immediate |
| `mjx_uavugv` | aerial scout and unicycle ground vehicle | which sector holds the goal | delayed, terminal |
| `mjx_bihumanoid` | two mobile humanoid upper bodies carrying a box | which of four floor zones | dense lift, delayed delivery |

The three vary the axes the paper cares about. The bimanual arena has an immediate
payoff and tight physical coupling. The UAV-UGV arena separates sensing from actuation
and pays only at the end, which is the structure under which emergence failed in the
grid arenas. The bi-humanoid arena keeps the bimanual structure but raises control
difficulty from Cartesian to articulated, so a change in the verdict there would be a
statement about control difficulty rather than about reward structure.

The humanoids are upper bodies on velocity-controlled planar bases, not bipeds.
Walking is a research problem of its own and would consume the compute budget without
touching the question. Every claim says "mobile humanoid upper body".

## The zero-gap control, and why the bimanual arena needed a second variant

The first learnability runs on `mjx_bimanual` at its default configuration put the
oracle, the no-communication baseline and the VQ arm all at 1.00 evaluation success by
1.6M environment steps. That is not a training artefact. Agent 1 observes the bar, and
agent 0 knows the target, so agent 0 can simply steer and agent 1 can follow the
object. The shared bar *is* a channel, and an explicit one buys nothing.

This is worth reporting rather than hiding. It is exactly what T1 predicts: optimal
messages are sufficient statistics for the receiver's advantage, and when the receiver
can already read that statistic off the shared physical state, the advantage and
therefore the optimal message content are both empty. The default configuration is
kept as a negative control with a measured gap of approximately zero.

`BimanualConfig.partner_blind` closes the physical channel. Agent 1 keeps its own hand
position and velocity and the clock, and loses the bar pose, the bar velocity, the
tilt and its partner's hand. The registered `blind` variant turns this on. The
learnability probe was relaunched on `blind`.

## Scripted feasibility

`scripts/mjx_feasibility.py` in the DIALECT repository runs a hand-written controller
on each arena twice: once told the hidden variable and once denied it. The difference
is the largest communication gap any learner could close, and it is generated into
`results/mjx/feasibility.json` rather than typed into prose. The UAV-UGV arena's first
run gave an informed success of 1.000 against an uninformed 0.156 over 32 episodes,
and the bi-humanoid arena solved every informed episode while failing every episode
sent to a neighbouring zone.

## What this changes about the plan

Seeds are spent only on arenas with a demonstrated gap. The default bimanual
configuration graduates from candidate measurement arena to control. The cross-play
and partition instruments still need porting to continuous actions before the
identifiability leg of T3 can be run on any of these.

## RETRACTED: first learning result on the blind variant

At 1.6M environment steps on `mjx_bimanual` with the physical channel closed, the
oracle and a four-code learned discrete channel both reach 1.00 evaluation success
while the no-communication baseline sits at 0.25, which is exactly the four-target
chance rate. The gap is therefore large, and a two-bit learned protocol closes all of
it.

That is the opposite of what the grid arenas showed. There, emergence failed and the
engineered sender beat silence by a small margin. The difference between the two
settings is the payoff structure: here the message is needed at every control step and
its effect on return is immediate, whereas the grid arenas pay only at the end of the
episode. If this survives ten seeds it is the paper's positive capability result, and
it turns the emergence verdict from a flat negative into a statement about when
emergence works.

This is one seed. Nothing goes into the paper until the full arm set has run at n=10.


## Retraction and what replaced it

The section above is wrong and is kept only so the record shows what was believed and
why. The four-code arm's 1.00 came from a trainer defect, not from a protocol.

The continuous policy clipped each Gaussian sample to the action bound before storing
it, then scored that clipped value against a mean that is free to drift past the
bound. Once the mean drifts, the stored log-probability stops tracking it and the
importance ratio explodes. On that run approximate KL went 0.025 at update 50, 7.1 at
100 and 78.6 at the end, and on the no-communication arm past a million, while policy
entropy stayed flat. The 1.00 at update 50 was the transient before the blow-up; by
the end of training the same arm sat at 0.48.

The policy is now a tanh-squashed diagonal Gaussian with the change-of-variables
correction, checked against a numerical Jacobian. Optimisation is healthy: approximate
KL around 0.003 and a clipped fraction around 0.03 across arms.

Re-run at two million steps with the corrected trainer:

| arena | oracle | no communication | four-code learned channel |
| --- | --- | --- | --- |
| bimanual, blind | 1.00 | 0.25 | 0.25 |
| UAV-UGV | 1.00 | 0.00 | in flight |

The learned channel does not emerge. Its codebook perplexity is exactly 1.00 with four
codes allocated, which is a sender emitting one constant symbol regardless of the
target. The oracle reaches 1.00 by update 30 on the same arena, so neither the control
problem nor the arena is the obstacle.

That is the grid-world result reproduced in physically simulated continuous control,
with a larger gap and cleaner controls than the grid arenas gave. The UAV-UGV arena is
the sharpest instance so far: a full 1.00 gap between oracle and silence, and it
trains in about three minutes per two million steps, roughly four times cheaper than
the bimanual arena.

The next control is the engineered sender, which hands the receiver the correct symbol
over the same two-bit channel. If it closes the gap, the failure is in learning to
speak; if it does not, the receiver cannot use the symbol either, and that is a
different paper.


## The engineered control settles it: the channel is sufficient, the learner is not

All four arms at two million steps with the corrected trainer, one seed:

| arena | oracle | silence | engineered two-bit sender | learned four-code channel |
| --- | --- | --- | --- | --- |
| bimanual, blind | 1.00 | 0.25 | 1.00 | 0.25 |
| UAV-UGV | 1.00 | 0.00 | 0.86 | 0.38 |

The engineered sender hands the receiver the correct symbol over exactly the channel
the learned arm has: four codes, one bit per decision per agent. On the bimanual arena
it recovers the oracle outright. On the UAV-UGV arena it recovers most of a gap that
runs the full width from zero to one. So the receiver can act on a two-bit symbol, the
rate is sufficient, and nothing about the arenas prevents a protocol from working.

The learned channel is what fails. On the bimanual arena its codebook perplexity sits
at 1.00 across all four allocated codes for the whole run, which is a sender emitting
one constant symbol; success never leaves the four-target chance rate.

The UAV-UGV arena is more interesting, and the two-million-step number understates it.
Perplexity there holds at 1.00 for most of training and then lifts to 1.12 in the last
few updates, with training success moving off zero at the same moment. The protocol is
beginning to emerge exactly when the budget runs out. That arena costs about three
minutes per two million steps, so the honest thing is to train it long rather than
report the transient; a fifteen-million-step run is in flight.

This is the paper's claim, now in physically simulated continuous control rather than
grid worlds: information is not the bottleneck, emergence is. And the arenas are
better instruments than the grids were, because the gap is the full width of the
metric instead of a few points of success.


## A protocol emerges on the UAV-UGV arena, given budget

The two-million-step number was the pre-emergence transient, as suspected. Trained to
thirteen million steps, one seed, the four-code learned channel goes from a constant
symbol to a nearly saturated codebook:

| steps | codebook perplexity (max 4.0) | train success |
| --- | --- | --- |
| 1.6M | 1.00 | 0.00 |
| 3.3M | 2.09 | 0.58 |
| 6.6M | 2.45 | 0.87 |
| 9.8M | 3.35 | 0.83 |
| 13.1M | 3.59 | 0.98 |

Evaluation success reaches 0.98 against silence at 0.00, and it exceeds the engineered
two-bit sender's 0.86. Approximate KL stays between 0.02 and 0.05 throughout, so this
is a real protocol found by a healthy learner, not another artefact.

That is a positive capability result: rate-limited emergent communication solving a
physically simulated aerial-plus-ground task from scratch. It matters that it took
thirteen million steps, because at two million the same run looks like a flat failure.

Whether the bimanual arena also emerges given the same budget is now the open
question, and the contrast only exists if it does not. A fifteen-million-step run is in
flight.

## The bi-humanoid arena cannot be blinded, and that is itself the finding

Its blind variant shows no gap at all: oracle and no-communication both sit at exactly
1.00 by 1.6M steps. Masking the box pose out of agent 1's observation did not close the
side channel, because the robots are attached to the box by handle constraints, so the
partner's pad position is rigidly tied to the box end. Agent 1 reads the box through
its own proprioception. You cannot blind an agent that is bolted to the object.

Taken with the bimanual default configuration, that is two arenas and two distinct
mechanisms -- vision in one, proprioception through a rigid constraint in the other --
where physical coupling substitutes for communication and the measured gap is zero.
Both are kept as controls. The pattern across all four configurations is that a
communication gap exists only where the agents are not physically coupled.


## Pre-registered: the emergent code is a steering signal, not a name

Cross-play's decoder fits code to *engineered symbol*, which on the UAV-UGV arena is
the goal sector. On a protocol that solves the task at 0.98 success, that decoder reads
0.29 within seed, barely above the 0.25 four-sector chance rate. The code is carrying
something; it is not the sector's name.

T1 says the optimal message is a sufficient statistic for the receiver's *advantage*,
not for the sender's private variable. Here the receiver acts every control step, so
its advantage is a steering correction rather than a label it hears once at the start.
The prediction is therefore that the code tracks the bearing the ground vehicle must
turn through and ignores the fixed sector label.

First seed, all four codes in use over 2508 steps, normalised mutual information with
the transmitted code:

| candidate meaning | NMI | lookup lift over majority |
| --- | --- | --- |
| already aligned with the goal | 0.336 | +0.010 |
| bearing bucket | 0.266 | +0.126 |
| goal sector (the engineered symbol) | 0.106 | +0.138 |
| range bucket | 0.037 | +0.037 |
| clock | 0.042 | +0.001 |
| turn direction alone | 0.024 | +0.000 |

The direction matches the prediction, and the clock control rules out the code being a
timer. It also explains why the engineered two-bit sender, which names the sector,
reaches only 0.86 where the learned code reaches 0.98: naming the sector is not the
advantage-sufficient statistic, so a hand-designed protocol that names it is
measurably worse than the one the agents find.

This is registered as a hypothesis, not reported as a result. Six candidate meanings on
one seed is an exploratory sweep, and the alignment row's high NMI comes with almost no
lift because that variable is skewed. It gets seed-level bootstrap intervals and Holm
correction across the candidates once the ten-seed set lands, and only then does any of
it go in the paper.


## Correction: the engineered sender is not worse, it was undertrained

The previous section argued that the learned code beats the engineered sector-naming
sender, 0.98 against 0.86, and read that as evidence that naming the sector is not the
advantage-sufficient statistic. The 0.86 was measured at two million steps. At fifteen
million, the budget the ten-seed set uses, the engineered sender reaches 1.000, the
same as the oracle.

So the comparison does not support the stronger claim. What survives is the descriptive
part: the code that *emerges* tracks the receiver's steering state rather than the
sector label, even though a protocol that names the sector would also work. That is
still worth reporting, because it says something about which of several sufficient
protocols a learner finds, but it is no longer evidence that the engineered one is
suboptimal.

This is the second time a two-million-step reading has pointed the wrong way on this
arena. Nothing from below fifteen million steps goes in the paper.

## Ten-seed set, first six runs

| arm | seed 0 | seed 1 |
| --- | --- | --- |
| oracle | 1.000 | 1.000 |
| engineered two-bit | 1.000 | running |
| learned four-code | 0.984 | running |
| silence | 0.000 | 0.000 |

The gap is the full width of the metric and the learned protocol very nearly closes it.


## The bimanual failure is a listening failure, not a speaking failure

Earlier this was recorded as "the message collapsed to one constant code". That was
true at two million steps and false by thirteen. Run to fifteen million, the two
arenas' codebooks look like this:

| steps | bimanual blind: perplexity / success | UAV-UGV: perplexity / success |
| --- | --- | --- |
| 1.6M | 1.00 / 0.29 | 1.00 / 0.00 |
| 3.3M | 1.00 / 0.27 | 2.09 / 0.58 |
| 6.6M | 1.00 / 0.27 | 2.45 / 0.87 |
| 9.8M | 2.27 / 0.26 | 3.35 / 0.83 |
| 13.1M | 2.95 / 0.25 | 3.59 / 0.98 |

On the bimanual arena the sender does eventually learn to vary its symbol: perplexity
reaches 2.95 of a maximum 4.0. Success never moves off the four-target chance rate.
The sender speaks and the receiver does not listen. On the UAV-UGV arena the two rise
together.

That is the positive-signalling versus positive-listening distinction, and it is
sharper here than an ablation could make it, because the engineered arm pins down what
the receiver is capable of. Handed a *fixed, correct* two-bit code, the same receiver
on the same arena reaches 1.000 inside two million steps. Handed a *learned,
co-adapting* code, it is still at chance after fifteen million. Neither party is
individually incapable. The joint learning dynamics are what fail.

There is a plausible mechanism, and it is specific to physically coupled teams. In the
bimanual arena both hands act on one object, so acting on a symbol that is not yet
reliable actively destroys progress: the receiver pushes the wrong way, fights its
partner, and drops the bar. Early attempts at listening are punished, so listening
never gets off the ground. In the UAV-UGV arena the aerial agent cannot damage the
ground vehicle, so the receiver can experiment with acting on the message at no cost
to the team.

If that mechanism is right, the listening-bonus fix already implemented as a trainer
flag should rescue the bimanual arena specifically, and should do little on UAV-UGV
where listening already emerges. That is the next experiment and it is pre-registered
here before it runs.


## Rate-return on the UAV-UGV arena, first seed

| bits per message | success |
| --- | --- |
| 1 (two codes) | 0.875 |
| 2 (four codes) | 0.984 |
| 3 (eight codes) | 1.000 |

Monotone, and the one-bit point is the interesting one. Naming which of four sectors
holds the goal needs two bits; with one bit a naming protocol can separate at best two
of the four and should cap somewhere near half. Reaching 0.875 on a single bit is hard
to reconcile with naming and easy to reconcile with steering, which is the reading the
message-semantics analysis already pointed to. One seed per rate so far.

## The contrast, settled

The bimanual blind learned channel finished its fifteen-million-step run at 0.297,
against 1.000 for both the oracle and the engineered two-bit sender on the same arena.
Paired with the UAV-UGV arena's 0.941 at five seeds, the two arenas separate cleanly:
a protocol emerges where the agents are not physically coupled and fails where they
are coupled but masked.


## The listening bonus is doing something, early

The pre-registered test is running on the bimanual blind arena. It is too early to
call, but the intermediate diagnostics say the intervention is biting rather than
sitting inert:

| update | with listening bonus: perplexity / listening metric | unmodified run: perplexity |
| --- | --- | --- |
| 50 | 1.00 / 0.0012 | 1.00 |
| 80 | 1.25 / 0.0198 | 1.00 |
| 90 | 1.56 / 0.0337 | 1.00 |

The listening metric measures how far the receiver's action distribution moves when
the message is removed, and it climbs by more than two orders of magnitude. The
codebook opens at update 80 where the unmodified run stayed shut until roughly 250.
Success has not moved yet, at 0.247 against the chance rate of 0.25, but the
unmodified run never moved at all across fifteen million steps, so the comparison only
becomes meaningful much later in training.

Note that this test would have measured nothing a few hours ago: the listening bonus
took a softmax over the receiver's action head, which on a tanh-squashed Gaussian is
not a distribution over anything. It now uses the closed-form divergence between the
message-fed and message-blind policies.

## T3's missing empirical leg is finally runnable

The identifiability theorem has been validated only exactly and on planted truths,
because no arena had ever produced protocols to align. The UAV-UGV arena produces
them: six independent seeds, each with a learned four-code protocol and a saved
checkpoint. Cross-play across those seeds, with the full null set and the per-context
alignment, is running now on CPU so it does not compete with training.


## Cross-play on six emerged protocols: they are not relabellings of each other

This is the first time the cross-play instrument has had real emerged protocols to
work on. Six independently trained seeds on the UAV-UGV arena, each reaching about
0.94 in self-play, sixteen probe episodes per pair, five hundred bootstrap resamples.

| pairing | cross-play success | recovery fraction | equivalent to self-play |
| --- | --- | --- | --- |
| identity (no alignment) | 0.227 | -- | no |
| best single global relabelling | 0.349 [0.130, 0.628] | 0.168 [-0.269, 0.451] | no |
| per-context relabelling | 0.293 [0.124, 0.476] | 0.091 [-0.343, 0.295] | no |
| shuffled-label control | 0.235 | 0.011 | no |
| random permutation control | 0.148 | -0.109 | no |
| silence | 0.128 | -- | -- |

Three things follow.

**Protocols emerge and are mutually unintelligible.** A sender from one seed paired
with a receiver from another scores 0.227 where each scores about 0.94 with itself.
The gap is 0.60 to 0.80 depending on alignment, and the bootstrap puts the probability
of no gap at zero in every mode.

**No relabelling fixes it.** The best single global permutation recovers 17 per cent
of the gap and the interval spans zero; the per-context version recovers 9 per cent
and also spans zero. The identifiability theorem predicts optimal protocols form one
orbit under relabelling, so on its own terms this is a negative empirical leg. The
careful statement is narrower than "the theorem is false": these protocols reach 0.94,
not the oracle's 1.000, so they are not optimal, and the generic-value-separation
assumption may simply not hold on this arena. What the data rule out is the practical
reading, that protocols found by independent runs differ only by naming.

**Per-context alignment is again not load-bearing.** The per-context minus global
difference is -0.056 with the bootstrap putting the probability of it being at most
zero at 0.71, so per-context alignment is if anything slightly worse. That replicates
the grid-world negative on a physically simulated arena. A methodological caveat
belongs with it: the paired-step counts per time bucket are 639, 268, 7 and 0, so the
later buckets fit a permutation on almost no data.

**A fourth thing, unlooked for.** The decoder from code to goal sector reads 0.365
within seed against a majority-class rate of 0.366. Exactly chance, on six seeds
rather than one. That independently corroborates the semantics finding: the emergent
code does not name the sector, which is why a decoder built to read sector names finds
nothing to read.
