"""Where a study's experiments run, by class.

cpu-basic   on this server's own CPUs (the queue's places, rhweb/queue.py).
gpu         on a rented GPU host, started for the run and paid by the second. None is connected:
            the main server has no GPU. Until a dispatcher is written, registered in GPU_BACKENDS and
            named in RH_GPU_BACKEND, a GPU study cannot start, whatever the account's balance.

docs/BILLING.md has the providers compared and what connecting one takes.
"""
from __future__ import annotations

# name -> dispatcher that runs a study's experiments on that provider. Empty on purpose: naming a
# provider in RH_GPU_BACKEND opens nothing until its dispatcher exists here.
GPU_BACKENDS: dict[str, object] = {}


class GpuUnavailable(Exception):
    def __init__(self):
        super().__init__("GPU studies are not open yet: this server runs CPU studies only. "
                         "Change the setup to a CPU study to run it now.")


def gpu_ready(settings) -> bool:
    name = (getattr(settings, "gpu_backend", "") or "").strip().lower()
    return bool(name) and name in GPU_BACKENDS
