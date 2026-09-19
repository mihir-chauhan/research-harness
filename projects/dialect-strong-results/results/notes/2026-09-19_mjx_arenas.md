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

## First learning result on the blind variant (single seed, not yet reportable)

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
