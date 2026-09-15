# Residual-gap decomposition check (Proposition 1)

Populations: 7. Fit residual = b1·orbit·self + b2·brittle·self (no intercept).

b1 (sender orbit distance) = 0.559, b2 (receiver brittleness) = 0.114, R² = 0.184

| population | self | residual after best relabelling | orbit distance 1−a | brittleness (self−silence)/self | fitted | LOO error |
|---|---|---|---|---|---|---|
| K=2 | 0.672 | 0.301 | 0.49 | 0.70 | 0.236 | -0.086 |
| K=4 (champion) | 0.811 | 0.274 | 0.26 | 0.85 | 0.197 | -0.108 |
| K=8 | 0.892 | 0.074 | 0.20 | 0.87 | 0.187 | +0.239 |
| fixed goal, K=4 | 0.917 | 0.146 | 0.38 | 0.38 | 0.233 | +0.152 |
| dropout 0.25 | 0.812 | 0.271 | 0.36 | 0.78 | 0.234 | -0.046 |
| dropout 0.5 | 0.677 | 0.211 | 0.31 | 0.67 | 0.168 | -0.048 |
| other-play 0.5 | 0.647 | 0.149 | 0.40 | 0.44 | 0.176 | +0.034 |

max |LOO error| = 0.239; prediction (pre-registered): R² ≥ 0.8, b1, b2 > 0, max |LOO| ≤ 0.06.
- orbit only: R² = 0.046
- brittleness only: R² = -0.593
