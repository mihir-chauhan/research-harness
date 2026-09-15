"""Numerical check of the residual-gap decomposition (method/THEORY.md, Proposition 1).

For each co-carry population p with a study JSON (self-play, oracle-relabelled cross-play, silence
cross-play) and a partition JSON (best-relabelling agreement, within-run ceiling, chance):
    residual_p  = self_p − oracle_relabelled_cross_p          (gap no relabelling can close)
    orbit_p     = 1 − (agree_p − 1/K) / (ceiling_p − 1/K)      (sender orbit distance, chance-adjusted)
    brittle_p   = (self_p − silence_p) / self_p                (receiver dependence on the channel)
Fits residual ~ b1*orbit*self + b2*brittle*self (no intercept: zero orbit distance and zero
dependence must give zero residual) and reports R^2, coefficients and leave-one-out errors.

    python results/scripts/check_decomposition.py
"""

import json
from pathlib import Path

import numpy as np

D = Path("/home/mihir/Data/DIALECT/results/crossplay")
POPS = [("cc_vq_k2", "K=2"), ("cc_vq_k4", "K=4 (champion)"), ("cc_vq_k8", "K=8"), ("ccfix_vq_k4", "fixed goal, K=4"),
        ("cc_drop25_vq_k4", "dropout 0.25"), ("cc_drop50_vq_k4", "dropout 0.5"), ("cc_op50_vq_k4", "other-play 0.5")]


def load(tag):
    s = json.loads((D / f"{tag}_time_region.json").read_text())["stats"]
    p = json.loads((D / f"{tag}_partition.json").read_text())
    self_, orc, sil = s["self"]["point"], s["oracle_global_cross"]["point"], s["silence_cross"]["point"]
    a = (p["relabel_agreement"]["point"] - p["chance_agreement"]) / (p["within_run_real_vs_blind"]["point"] - p["chance_agreement"])
    return dict(self=self_, residual=self_ - orc, orbit=1.0 - a, brittle=(self_ - sil) / self_, ghat=s["ghat_cross"]["point"])


def fit(X, y):
    b, *_ = np.linalg.lstsq(X, y, rcond=None)
    pred = X @ b
    r2 = 1.0 - np.sum((y - pred) ** 2) / np.sum((y - y.mean()) ** 2)
    return b, pred, r2


def main():
    rows = {label: load(tag) for tag, label in POPS if (D / f"{tag}_partition.json").exists()}
    labels = list(rows)
    y = np.array([rows[l]["residual"] for l in labels])
    X = np.array([[rows[l]["orbit"] * rows[l]["self"], rows[l]["brittle"] * rows[l]["self"]] for l in labels])
    b, pred, r2 = fit(X, y)
    loo = []
    for i in range(len(labels)):
        m = np.arange(len(labels)) != i
        bi, *_ = np.linalg.lstsq(X[m], y[m], rcond=None)
        loo.append(float(X[i] @ bi - y[i]))
    lines = ["# Residual-gap decomposition check (Proposition 1)", "",
             f"Populations: {len(labels)}. Fit residual = b1·orbit·self + b2·brittle·self (no intercept).", "",
             f"b1 (sender orbit distance) = {b[0]:.3f}, b2 (receiver brittleness) = {b[1]:.3f}, R² = {r2:.3f}", "",
             "| population | self | residual after best relabelling | orbit distance 1−a | brittleness (self−silence)/self | fitted | LOO error |",
             "|---|---|---|---|---|---|---|"]
    for l, pr, e in zip(labels, pred, loo):
        r = rows[l]
        lines.append(f"| {l} | {r['self']:.3f} | {r['residual']:.3f} | {r['orbit']:.2f} | {r['brittle']:.2f} | {pr:.3f} | {e:+.3f} |")
    lines += ["", f"max |LOO error| = {max(abs(e) for e in loo):.3f}; prediction (pre-registered): R² ≥ 0.8, b1, b2 > 0, max |LOO| ≤ 0.06."]
    # single-regressor comparisons
    for j, name in enumerate(["orbit only", "brittleness only"]):
        _, _, r2j = fit(X[:, [j]], y)
        lines.append(f"- {name}: R² = {r2j:.3f}")
    out = "\n".join(lines) + "\n"
    Path("results/tables/decomposition_check.md").write_text(out)
    print(out)


if __name__ == "__main__":
    main()
