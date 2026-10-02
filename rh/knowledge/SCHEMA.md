# Knowledge registry schema

One YAML file per field in `rh/knowledge/fields/<field-id>.yaml`. The registry is what the
research agent consults before proposing a study: which datasets, benchmarks, simulators and
baselines researchers at ICLR / ICML / NeurIPS / ICRA / CoRL / CVPR / ACL etc. actually use.

Rules
- Only real, verifiable things. Every dataset, benchmark, simulator and baseline entry carries
  at least one reference that resolves: `paper` (`arxiv:<id>` or `doi:<doi>`) and/or `url`.
- No invented numbers. `sota_note` may only describe *what* is commonly reported, never a score.
- Prefer what is standard and current over what is exhaustive. 4-10 entries per list.
- `scale` says what it takes to run it: `cpu` (minutes on a laptop CPU), `gpu` (a single GPU),
  `cluster` (many GPUs / large data).
- Each subfield has `quick_study`: 2-4 concrete, CPU-feasible proxy setups that keep the scientific
  question intact at small scale, so a first study can run in minutes.

```yaml
field: robotics                     # kebab-case id, equals the file name
title: Robotics and embodied AI
summary: >
  Two or three sentences on what the field studies and how results are usually evaluated.
venues:
  - {name: ICRA, full: IEEE International Conference on Robotics and Automation, template: ieee-icra}
keywords: [robot, manipulation, locomotion]     # used to route a research seed to this field
subfields:
  - id: manipulation
    name: Robot manipulation and imitation learning
    keywords: [grasping, imitation learning, visuomotor policy]
    simulators:
      - {name: MuJoCo, url: "https://mujoco.org", license: Apache-2.0, scale: cpu, notes: "..."}
    benchmarks:
      - {name: LIBERO, paper: "arxiv:2306.03310", url: "https://libero-project.github.io",
         metrics: [success_rate], scale: gpu, notes: "..."}
    datasets:
      - {name: Open X-Embodiment, paper: "arxiv:2310.08864", url: "https://robotics-transformer-x.github.io",
         size: "1M+ trajectories", license: "various", scale: cluster, notes: "..."}
    baselines:
      - {name: Diffusion Policy, paper: "arxiv:2303.04137", code: "https://github.com/real-stanford/diffusion_policy",
         year: 2023, notes: "..."}
    metrics:
      - {name: success_rate, higher_is_better: true, notes: "fraction of episodes reaching the goal"}
    protocol_notes:
      - "Report mean and std over >= 3 seeds; ..."
    quick_study:
      - {name: "...", setup: "...", packages: [numpy, gymnasium], minutes: 5}
```
