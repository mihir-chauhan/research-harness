"""Where a study's experiments run, by class, and who may run them.

cpu-basic   on this server's own CPUs (the queue's places, rhweb/queue.py). The Basic plan: every account.
gpu         on a rented GPU host, started for the run and paid by the second. Two things must both be true,
            and today neither is:
              1. the account is on the Pro plan (rhweb/billing.py: PLANS). Pro is "coming soon": it cannot be
                 bought, and buying credits does not give it. No account has it.
              2. a GPU host is connected: a dispatcher is written, registered in GPU_BACKENDS and named in
                 RH_GPU_BACKEND. The main server has no GPU.
            Until then a GPU study cannot start, whatever the account's balance.

docs/BILLING.md has the providers compared and what connecting one takes.
"""
from __future__ import annotations

# name -> dispatcher that runs a study's experiments on that provider. Empty on purpose: naming a
# provider in RH_GPU_BACKEND opens nothing until its dispatcher exists here.
GPU_BACKENDS: dict[str, object] = {}


class GpuUnavailable(Exception):
    def __init__(self):
        super().__init__("GPU studies are not open yet: they come with the Pro plan, which is coming soon. "
                         "Buying credits does not unlock them. Change the setup to a CPU study to run it now.")


def gpu_ready(settings) -> bool:
    """A GPU host is connected."""
    name = (getattr(settings, "gpu_backend", "") or "").strip().lower()
    return bool(name) and name in GPU_BACKENDS


def gpu_allowed(settings, plan: str) -> bool:
    """This account may start a GPU study: it is on the Pro plan and a GPU host is connected."""
    return plan == "pro" and gpu_ready(settings)
