"""Log the cross-play studies of record as *per-seed* registry rows so that rh verdict / compare
can run seed-paired statistics. Per seed i (cluster), the aligned gap is
self_i − mean_{j≠i} cross[i, j] for the given alignment mode; recovery is the per-seed analogue.
Replaces the single study-level rows (status kept in the JSON of record).

    python results/scripts/log_crossplay_seeds.py
"""

import json
import subprocess
from pathlib import Path

import numpy as np

DIALECT = Path("/home/mihir/Data/DIALECT/results/crossplay")
CFG = "experiments/configs"
# (study file, mode, kind, name, group, config)
SPECS = [
    ("cc_vq_k4_time_region", "ghat", "method", "DIALECT-XP", "main", f"{CFG}/main__ours.yaml"),
    ("cc_vq_k4_time_region", "global", "baseline", "Global-alignment-G", "main", f"{CFG}/abl_alignment__global.yaml"),
    ("cc_vq_k4_time_region", "none", "baseline", "No-alignment", "main", f"{CFG}/abl_alignment__none.yaml"),
    ("cc_vq_k4_time_region", "oracle_global", "baseline", "Oracle-relabelling", "main", f"{CFG}/abl_alignment__oracle_global.yaml"),
]
for m in ["none", "global", "global_norm", "sem_ghat", "sem_global", "oracle_global", "shuffled", "random"]:
    SPECS.append(("cc_vq_k4_time_region", m, "ablation", f"Ours-align-{m}", "abl_alignment", f"{CFG}/abl_alignment__{m}.yaml"))
SPECS.append(("cc_vq_k4_time_region", "ghat", "method", "DIALECT-XP", "abl_alignment", f"{CFG}/main__ours.yaml"))
for k in [2, 4, 8, 32]:
    SPECS.append((f"cc_vq_k{k}_time_region", "ghat", "ablation", f"Ours-K{k}", "sweep_K", f"{CFG}/sweep_K__k{k}.yaml"))
SPECS.append(("cc_vq_k4_time_region", "ghat", "method", "DIALECT-XP", "sweep_K", f"{CFG}/main__ours.yaml"))
SPECS.append(("ccfix_vq_k4_time_region", "ghat", "ablation", "Ours-fixed-goal", "abl_diversity", f"{CFG}/abl_diversity__fixed_goal.yaml"))
SPECS.append(("cc_vq_k4_time_region", "ghat", "method", "DIALECT-XP", "abl_diversity", f"{CFG}/main__ours.yaml"))
SPECS.append(("cc_vq_k4_time", "ghat", "ablation", "Ours-context-time", "abl_context", f"{CFG}/abl_context__time.yaml"))
SPECS.append(("cc_vq_k4_time_region", "ghat", "method", "DIALECT-XP", "abl_context", f"{CFG}/main__ours.yaml"))


def per_seed(r, mode):
    self_play = np.asarray(r["self_play"])
    m = np.asarray(r["matrices"][mode])
    none = np.asarray(r["matrices"]["none"])
    n = len(self_play)
    rows = []
    for i in range(n):
        off = [j for j in range(n) if j != i]
        cross = np.nanmean(np.concatenate([m[i, off], m[off, i]]))  # seed i as either team member
        raw = np.nanmean(np.concatenate([none[i, off], none[off, i]]))
        rec = (cross - raw) / (self_play[i] - raw) if self_play[i] > raw else 0.0
        dec = r["decoder"].get(mode, r["decoder"]["ghat"])["aligned"]
        rows.append({"crossplay_gap_aligned": float(self_play[i] - cross), "crossplay_gap_unaligned": float(self_play[i] - raw),
                     "recovery_fraction": float(rec), "decoder_transfer_acc": float(dec), "self_play_success": float(self_play[i])})
    return rows


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--study"); ap.add_argument("--mode", default="ghat"); ap.add_argument("--kind", default="method")
    ap.add_argument("--name"); ap.add_argument("--group"); ap.add_argument("--config")
    a = ap.parse_args()
    specs = [(a.study, a.mode, a.kind, a.name, a.group, a.config)] if a.study else SPECS
    for study, mode, kind, name, group, cfg in specs:
        r = json.loads((DIALECT / f"{study}.json").read_text())
        for seed, met in zip(r["seeds"], per_seed(r, mode)):
            cmd = ["rh", "log", "--kind", kind, "--name", name, "--group", group, "--task", "cocarry", "--seed", str(seed), "--config", cfg,
                   "--note", f"per-seed row from study {study}.json mode {mode} (seed as cluster; both team roles)"]
            for k, v in met.items():
                cmd += ["--metric", f"{k}={v}"]
            subprocess.run(cmd, check=True, capture_output=True)
        print(f"logged {name} [{group}] x {len(r['seeds'])}")


if __name__ == "__main__":
    main()
