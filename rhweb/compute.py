"""Where a study's experiments run, by class, and who may run them.

cpu-mac     on the platform's own CPUs, on a Mac (the executor, docs/EXECUTOR.md). Every account. The only
            class that is open today.
cpu-linux   on a CPU worker with NVIDIA's software on Linux, for what does not run on a Mac (Isaac Sim, Isaac
            Lab, Isaac Gym, Omniverse, ROS/Gazebo, CARLA, Habitat and the like). Every account, once such a
            worker exists and RH_STUDY_CLASSES names it. None exists: closed.
gpu         on a GPU host, paid by the second (rhweb/gpu.py). Three things must all be true:
              1. RH_STUDY_CLASSES names it;
              2. the account pays: the Pro plan, or credits it bought / was granted as paid
                 (billing.entitlement). Free (welcome) credits never rent a GPU: GPU holds come from paid credits;
              3. a GPU host is connected: RH_GPU_BACKEND names a dispatcher in GPU_BACKENDS (`modal`, or `fake`
                 for tests) and its keys are set.
            Checked on the server at every start (Pipeline._hold) and at every GPU job (gpu.GpuJobs.run).

RH_STUDY_CLASSES is the capability list (default `cpu-mac`). A class that is not open is never offered: the
questions and the brief are written for the open classes only (the model is told so, and the server takes
out what it offered anyway, `filter_questions`), and a study that needs a closed class holds nothing and does
not start (`Pipeline._hold`). docs/BILLING.md has the providers compared and what connecting one takes.
"""
from __future__ import annotations

import re

CLASSES = {
    "cpu-mac": "a CPU study",
    "cpu-linux": "a CPU study on an NVIDIA + Linux worker",
    "gpu": "a GPU study",
}
DEFAULT_CLASSES = ("cpu-mac",)

# name -> the provider class that rents a GPU for a study's experiments (rhweb/gpu.py fills it in)
GPU_BACKENDS: dict[str, object] = {}
PAYING = ("pro", "paid")    # billing.entitlement values that may run GPU studies

# what only a GPU gives: an option or a brief that asks for one of these is a GPU study
_GPU = re.compile(r"(?<![a-z0-9])(multi-?gpus?|gpus?|cuda|tpus?|nvidia\s+(?:rtx|tesla)|[abhv][1-3]00s?|rtx\s*\d{4})(?![a-z0-9])", re.I)
# what needs NVIDIA's software or Linux and does not run on a Mac
_LINUX = re.compile(r"(?<![a-z0-9])(isaac[\s_-]*(?:sim|lab|gym)\w*|isaacgymenvs|omniverse|omnigibson|behavior-1k|orbit\s+framework|"
                    r"legged[\s_-]gym|maniskill\d?|rlbench|coppeliasim|habitat[\s_-]?(?:sim|lab)\w*|ai\s+habitat|gazebo|ros\s?2?(?=\s|$|[,.;:)])|"
                    r"carla|airsim|jetson|tensorrt|linux[\s-]only)(?![a-z0-9])", re.I)


class ClassUnavailable(Exception):
    """A study of a class that is not open for this account: nothing is held and nothing starts."""
    def __init__(self, message: str | None = None, cls: str = "cpu-linux", names: list[str] | None = None):
        self.cls, self.names = cls, names or []
        what = ", ".join(self.names[:3])
        super().__init__(message or (
            f"This setup uses {what or 'software'}, which needs NVIDIA's software or Linux. Studies run on CPU only for now: "
            "change the setup to tools that install with pip and run on a CPU to start it."))


class GpuUnavailable(ClassUnavailable):
    def __init__(self, unpaid: bool = False):
        self.unpaid = unpaid
        super().__init__("GPU studies are for paying accounts: the Pro plan, or credits you have bought. Free credits cover "
                         "CPU studies only. Add credits or go Pro to run it, or change the setup to a CPU study."
                         if unpaid else "GPU studies are not open yet on this site. Change the setup to a CPU study to run it now.", "gpu")


def listed(settings) -> tuple[str, ...]:
    """The classes RH_STUDY_CLASSES names (the default when it names none)."""
    raw = getattr(settings, "study_classes", None) or DEFAULT_CLASSES
    got = tuple(c for c in raw if c in CLASSES)
    return got or DEFAULT_CLASSES


def gpu_ready(settings) -> bool:
    """A GPU host is connected."""
    if not GPU_BACKENDS:
        from . import gpu  # noqa: F401  (registers the providers)
    name = (getattr(settings, "gpu_backend", "") or "").strip().lower()
    cls = GPU_BACKENDS.get(name) if name else None
    return cls is not None and bool(getattr(cls, "configured", lambda _s: True)(settings))


def gpu_allowed(settings, plan: str) -> bool:
    """This account may start a GPU study: GPU studies are on the list, it pays (`plan` is billing.entitlement: pro or
    paid) and a GPU host is connected."""
    return "gpu" in listed(settings) and plan in PAYING and gpu_ready(settings)


def open_classes(settings, plan: str) -> tuple[str, ...]:
    """The classes this account may be offered and may start, in CLASSES order."""
    return tuple(c for c in CLASSES if c in listed(settings) and (c != "gpu" or gpu_allowed(settings, plan)))


# "no GPU needed", "instead of Isaac Lab": a name that is ruled out is not asked for; so is one followed by
# "-free", "is not needed", "not required" ("GPU-free", "Isaac Gym is not needed")
_NOT = re.compile(r"(?<![a-z])(no|not|without|instead\s+of|rather\s+than|unlike|replac\w*|avoid\w*|never)(?![a-z])", re.I)
_NOT_AFTER = re.compile(r"^\s*(?:-?\s*free\b|-?\s*less\b|(?:is|are)?\s*(?:not|never)\s+(?:needed|required|used)|(?:is|are)\s+(?:out\s+of\s+scope|excluded)|(?:isn't|aren't)\s+(?:needed|required))", re.I)


def needs(text) -> tuple[set[str], list[str]]:
    """The closed-by-default classes a piece of text asks for, and the names that say so: ({'gpu', 'cpu-linux'}, [...]).
    A name the same sentence rules out ("no GPU needed", "MuJoCo instead of Isaac Lab") does not count."""
    t = str(text or "")
    out, names = set(), []
    for cls, rx in (("gpu", _GPU), ("cpu-linux", _LINUX)):
        for m in rx.finditer(t):
            start = max(t.rfind(c, 0, m.start()) for c in ".;:,\n") + 1    # ("Not a quick study: a GPU study" asks for one)
            near = " ".join(t[start:m.start()].split()[-4:])                 # the few words just before the name
            if _NOT.search(near) or _NOT_AFTER.match(t[m.end():m.end() + 40]):
                continue
            out.add(cls)
            if m.group(0).strip() not in names:
                names.append(m.group(0).strip())
    return out, names


def filter_questions(q: dict, open_: tuple[str, ...]) -> dict:
    """The intake questions with every suggested answer that offers a closed class taken out: a GPU study or a
    Linux-only simulator is never something to tap. A question left with no option is still asked (the person
    types an answer); a question that asks only which closed class to use is dropped."""
    if not isinstance(q, dict):
        return q
    shut = {c for c in ("gpu", "cpu-linux") if c not in open_}
    if not shut:
        return q
    kept = []
    for item in q.get("questions") or []:
        opts = [o for o in item.get("options") or [] if not (needs(o)[0] & shut)]
        dropped = len(opts) < len(item.get("options") or [])
        if dropped and len(opts) <= 1 and (needs(item.get("question"))[0] & shut):
            continue                        # "a CPU or a GPU study?" with the GPU taken out is no question
        kept.append({**item, "options": opts})
    if not kept:                            # (never leave the person with nothing to answer)
        kept = [{**item, "options": [o for o in item.get("options") or [] if not (needs(o)[0] & shut)]} for item in q.get("questions") or []]
    for i, item in enumerate(kept, 1):
        item["id"] = f"q{i}"
    return {**q, "questions": kept}


def brief_class(brief: dict) -> tuple[str, list[str]]:
    """The class a brief needs, and the names that decided it. A GPU study is one whose `hardware` names a GPU
    (billing.hardware_key). A Linux-only one names such a tool in what it will run: its tasks and its plan (not what
    it rules out of scope, and not a passing mention of a GPU, which a CPU brief often makes to say it needs none)."""
    from . import billing
    b = brief or {}
    if billing.study_class(b.get("hardware")) == "gpu":
        return "gpu", [str(b.get("hardware"))]
    names: list[str] = []
    for k in ("tasks", "plan"):
        for x in (b.get(k) if isinstance(b.get(k), list) else [b.get(k) or ""]):
            got, found = needs(x)
            if "cpu-linux" in got:
                names += [n for n in found if _LINUX.fullmatch(n) and n not in names]
    return ("cpu-linux", names) if names else ("cpu-mac", [])


def check(settings, plan: str, cls: str, names: list[str] | None = None) -> None:
    """Raises ClassUnavailable (GpuUnavailable for a GPU study) when this account may not start a study of `cls`."""
    if cls in open_classes(settings, plan):
        return
    if cls == "gpu":
        raise GpuUnavailable(unpaid=plan not in PAYING and "gpu" in listed(settings) and gpu_ready(settings))
    raise ClassUnavailable(cls=cls, names=names)


def prompt_note(open_: tuple[str, ...]) -> str:
    """What the model that writes the questions and the brief is told about compute."""
    if "gpu" in open_:
        return ("the scale and compute the user accepts (a quick CPU study in minutes vs a larger GPU study)")
    linux = "cpu-linux" in open_
    return ("the scale the user accepts. Every study here runs on CPU only"
            + ": never offer a GPU, multi-GPU, TPU or cluster study, or anything that needs CUDA"
            + ("" if linux else ", NVIDIA's software or Linux (no Isaac Sim, Isaac Lab, Isaac Gym, Omniverse, ManiSkill, "
               "RLBench, Habitat, ROS/Gazebo or CARLA)") + ". Offer CPU-sized options such as a quick study in minutes or a "
            "longer one of up to 45 minutes")


def brief_note(open_: tuple[str, ...]) -> str:
    """What the model that writes the brief is told about where the study runs."""
    if "gpu" in open_ or "cpu-linux" in open_:
        return ""
    return ("It runs on CPU only: plan only packages and simulators that install with pip on every common operating "
            "system (no Linux-only builds) and run without a GPU (MuJoCo, Gymnasium, PyBullet, scikit-learn, torch on CPU and the like), and never "
            "anything that needs CUDA, NVIDIA's software or Linux (no Isaac Sim, Isaac Lab, Isaac Gym, Omniverse, ManiSkill, "
            "RLBench, Habitat, ROS/Gazebo or CARLA).")
