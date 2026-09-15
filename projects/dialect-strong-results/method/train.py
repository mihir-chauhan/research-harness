"""Harness entrypoint: runs one DIALECT job and writes a flat metrics JSON.

    python method/train.py --task <task> --seed <seed> --config <yaml> --out $RH_METRICS_FILE

The YAML config selects the job kind:
  kind: train      -> one training run (baselines CLI or engineered probe); metric val_success,
                      bits_per_decision
  kind: crossplay  -> one cross-play study over seeds; metrics crossplay_gap_aligned,
                      crossplay_gap_unaligned, recovery_fraction, decoder_transfer_acc
Everything runs from the DIALECT repo on CPU. Results stay in the DIALECT results tree (the
artefact of record); this wrapper only reports numbers to the registry.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

DIALECT = Path(os.environ.get("DIALECT_REPO", "/home/mihir/Data/DIALECT"))
PY = str(DIALECT / ".venv/bin/python")
TASK_ARENA = {"cocarry": "cocarry", "speaker_listener": "speaker_listener", "speaker_listener_dense": "speaker_listener",
              "bimanual": "bimanual", "mission_fv_h48d8": "mission"}
TASK_OVERRIDES = {"speaker_listener_dense": ["--override", "shaping=0.1"],
                  "mission_fv_h48d8": [x for kv in ["width=16", "height=16", "n_buildings=0", "n_blobs=0", "n_distractors=8",
                                                    "confusable_frac=0.0", "uav_alias_rate=0.0", "ugv_fov_radius=1",
                                                    "ugv_class_blind=true", "false_verify_penalty=0.0", "empty_verify_cost=0.0",
                                                    "horizon=48"] for x in ("--override", kv)]}
TASK_TAG = {"cocarry": "cc", "speaker_listener": "sl", "speaker_listener_dense": "sls", "bimanual": "bm", "mission_fv_h48d8": "fv_h48d8"}
TASK_STEPS = {"cocarry": 1_500_000, "speaker_listener": 2_000_000, "speaker_listener_dense": 2_000_000, "bimanual": 1_500_000, "mission_fv_h48d8": 2_500_000}
TASK_OUT = {"mission_fv_h48d8": "results/commgap"}


def run_train(task, seed, cfg, limit):
    arena = TASK_ARENA[task]
    tag = cfg.get("tag", TASK_TAG[task])
    if cfg.get("suffix"):  # baseline/ablation arms get their own run ids (summaries are resumable by id)
        tag = f"{tag}_{cfg['suffix']}"
    out = cfg.get("out", TASK_OUT.get(task, "results/arenas"))
    steps = int(limit) if limit else int(cfg.get("total_env_steps", TASK_STEPS[task]))
    if limit:  # smoke runs never touch the results of record
        tag, out = f"smoke_{tag}", "results/smoke"
    cond = cfg["condition"]
    env = os.environ | {"JAX_PLATFORMS": "cpu"}
    if cond == "engineered" and arena == "mission":
        # the mission world's engineered comparator is the structured-record scripted sender
        cond = "nl_scripted"
        cmd = [PY, "scripts/scripted_probe.py", "--seeds", str(seed), "--total-env-steps", str(steps), "--tag", tag, "--out", out]
    elif cond == "engineered":
        cmd = [PY, "scripts/engineered_probe.py", "--arena", arena, "--seeds", str(seed), "--total-env-steps", str(steps), "--tag", tag, "--out", out]
    else:
        cmd = [PY, "-m", "macrlwlc.training.baselines", "--envs", "default", "--conditions", cond, "--seeds", str(seed),
               "--total-env-steps", str(steps), "--tag", tag, "--out", out]
        if arena != "mission":
            cmd += ["--arena", arena]
    cmd += TASK_OVERRIDES.get(task, [])
    for kv in cfg.get("overrides", []):
        cmd += ["--override", kv]
    for kv in cfg.get("trainer_overrides", []):
        cmd += ["--trainer-override", kv]
    if task == "bimanual":
        cmd += ["--trainer-override", "entropy_coef=0.05"]
    subprocess.run(cmd, cwd=DIALECT, env=env, check=True)
    summary = json.loads((DIALECT / out / "runs" / f"{tag}_default_{cond}_s{seed}.json").read_text())
    m = {"val_success": summary["val_success"]}
    if "bits_per_decision" in summary:
        m["bits_per_decision"] = summary["bits_per_decision"]
    return m


def run_crossplay(task, seed, cfg, limit):
    del seed
    arena = TASK_ARENA[task]
    tag = cfg.get("tag", TASK_TAG[task])
    seeds = [str(s) for s in cfg.get("seeds", list(range(10)))]
    n_probe = int(limit) if limit else int(cfg.get("n_probe", 128))
    out = cfg.get("out", "results/crossplay")
    if limit:
        out, seeds = "results/smoke/crossplay", seeds[:3]
    cmd = [PY, "-m", "macrlwlc.analysis.arena_crossplay", "--arena", arena, "--tag", tag, "--condition", cfg["condition"],
           "--seeds", *seeds, "--n-probe", str(n_probe), "--context", cfg.get("context", "time_region"), "--out", out,
           "--n-boot", str(cfg.get("n_boot", 2000))]
    if cfg.get("modes"):
        cmd += ["--modes", *cfg["modes"]]
    result = DIALECT / out / f"{tag}_{cfg['condition']}_{cfg.get('context', 'time_region')}.json"
    # Studies are resumable like the training summaries: an existing result file of record is
    # re-read, not recomputed (set force: true in the config to recompute).
    if cfg.get("force") or not result.exists():
        subprocess.run(cmd, cwd=DIALECT, env=os.environ | {"JAX_PLATFORMS": "cpu"}, check=True)
    r = json.loads(result.read_text())
    s, mode = r["stats"], cfg.get("align", "sem_ghat")
    dec = r["decoder"].get(mode, r["decoder"]["ghat"])  # decoders are fitted for ghat / sem_ghat only
    rec = s[f"{mode}_recovery"]["point"] if f"{mode}_recovery" in s else 0.0  # identity defines zero recovery
    return {"crossplay_gap_aligned": s[f"{mode}_gap"]["point"], "crossplay_gap_unaligned": s["none_gap"]["point"],
            "recovery_fraction": rec, "decoder_transfer_acc": dec["aligned"], "self_play_success": s["self"]["point"]}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--task", required=True)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--config", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--limit", default=None, help="smoke: env steps (train) or probe episodes (crossplay)")
    a = p.parse_args()
    cfg = yaml.safe_load(open(a.config))
    kind = cfg.get("kind", "train")
    metrics = run_train(a.task, a.seed, cfg, a.limit) if kind == "train" else run_crossplay(a.task, a.seed, cfg, a.limit)
    Path(a.out).write_text(json.dumps(metrics))
    print(json.dumps(metrics))


if __name__ == "__main__":
    main()
