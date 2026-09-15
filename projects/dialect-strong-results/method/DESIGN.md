# DESIGN — DIALECT-XP (strong-results programme)

Code lives in the DIALECT repo (`/home/mihir/Data/DIALECT`, package `macrlwlc`); this project holds
bookkeeping, configs, results and the paper. Everything runs on CPU (`JAX_PLATFORMS=cpu`).

## Components (research.yaml: method.components) and where they live

| component | module | flag that disables / replaces it |
|---|---|---|
| `ghat_alignment` — per-public-context Hungarian codeword matching between two seeds' protocol dumps | `macrlwlc/analysis/arena_crossplay.py` (`align(mode="ghat"|"global"|"none"|"shuffled")`), reusing `crossplay._alignment_from_counts` | `--align none|global|ghat|shuffled` |
| `crossplay_matrix` — N×N mixed-team greedy evaluation on held-out VAL keys, sender-i codes translated per cell into receiver-j's codebook | same module (`pair_eval`, `crossplay_matrix`) | `--probe-keys` / `--eval-keys` split; `--n-probe` |
| `cross_seed_decoder` — lookup decoder code→engineered symbol fitted on seed A, applied to seed B with/without alignment | same module (`decoder_consistency`) | `--no-decoder` |
| `rate_switch` — slack-rate arm `vq_k32` and no-diversity arm `cocarry fixed_goal=true` | `macrlwlc/training/configs.py` (`vq_k32`), `macrlwlc/envs/cocarry.py` (`CoCarryConfig.fixed_goal`) | condition name / `--override fixed_goal=true` |
| learner (champion) — PPO + DIAL through a discrete channel | `macrlwlc/training/ppo.py`, `channels/{vq,categorical}.py` | condition name |
| fixes (baselines) — DRU / ST-DRU channel; RIAL; Eccles positive signalling + listening; AE grounding; IB | `channels/dru.py`; `PPOConfig` flags `rial`, `aux_pos_signal`, `aux_pos_listen`, `ae_ground`, `detach_msg_grad`, `ib_coef` | each flag defaults to off; `--trainer-override name=value` |

## Data flow

1. **Training** (unchanged path): `python -m macrlwlc.training.baselines --arena <a> --conditions <c> --seeds ... --tag <tag> --out results/arenas [--override k=v] [--trainer-override k=v]` writes `runs/<tag>_default_<cond>_s<seed>.{json,jsonl,msgpack}`; `scripts/engineered_probe.py` the engineered arm.
2. **Protocol dump**: `arena_crossplay dump` replays greedy episodes on the first `n_probe` VAL keys per checkpoint and stores `(code_0, code_1, cell, symbol, active)`; the public context cell for co-carry is `t_bucket(4) × object_region(3×3)`; `--context time` uses time only.
3. **Alignment**: for each ordered seed pair (i, j) and sender role, co-occurrence counts per cell → Hungarian → `perm[c, a]`; `global` pools cells; `shuffled` permutes cell labels (null).
4. **Cross-play**: mixed team (agent-0 net + codebook from i, agent-1 net + codebook from j) evaluated on the *held-out* VAL keys with sender codes translated through `perm`; unaligned = identity perm with the sender's own codebook. Matrix entries → self-play diagonal, unaligned/G/Ĝ off-diagonal; recovery fraction; seed-level cluster bootstrap (2000 resamples) for CIs and p-values; TOST for H1.
5. **Decoders**: per seed, majority-vote lookup code→symbol on probe steps; applied to another seed's held-out steps with/without alignment.
6. **Harness registry**: `method/train.py --task <t> --seed <s> --config <yaml> --out $RH_METRICS_FILE` wraps steps 1 (a training run) or 2–5 (a cross-play evaluation) and writes the flat metrics JSON named as in research.yaml; `rh run` logs it.

## Determinism
Greedy evaluation, deterministic VQ, stored keys: cross-play numbers are bit-reproducible given the checkpoints. Training is seed-deterministic on one host (JAX CPU); checkpoints are the artefact of record.

## Statistics (pre-registered, see proposal.md)
H1 at `vq_k4` primary (TOST margin 0.05); Holm within families; cluster bootstrap on seeds for every cross-play statistic; alignment fitted on probe keys, evaluated on held-out keys; shuffled-context null for Ĝ.

## Alignment modes and nulls (added 2026-09-14, setup phase)

Time-paired per-cell co-occurrence counts are sparse on co-carry (36 cells; the late-time cells
receive < 10 paired probe steps per seed pair), so the per-cell Hungarian falls back to the pooled
tie-breaker in most cells and the **shuffled-cell null equals Ĝ**. Three additions make H1/H2
testable rather than merely computable:

- `sem_ghat` / `sem_global`: white-box *semantic* pairing. Codes of runs i and j are paired through
  the state they are emitted in, (cell, engineered symbol), instead of through synchronised probe
  steps. Same experimenter-side stance as the mission-world `candidate_seen` context; the group Ĝ
  still acts per public cell only.
- `random`: an independent uniformly random permutation per cell. This is the null for "does the
  alignment carry any information": an inconsistent relabelling is *better* than the identity
  (a consistently wrong one), so recovery must be measured against `random`, not `none`.
- `oracle_global`: the best single relabelling for the pair, chosen by coordinate ascent on the
  **probe** keys (exhaustive over K! per role for K ≤ 4, single-swap local search otherwise),
  evaluated on VAL. It is a ceiling, never a method: if oracle relabelling cannot close the gap,
  the residual is protocol incompatibility beyond relabelling (the two seeds partition the state
  differently), which is exactly what T3's A9 says cannot be aligned by Ĝ.
- P3 statistic: Spearman ρ between the off-diagonal cross-play entries and min(self_i, self_j).

Pre-registered champion for H1 remains `ghat` on `time_region` at vq_k4 (research.yaml); the other
modes are ablations (`experiments/configs/abl_alignment__*.yaml`).
