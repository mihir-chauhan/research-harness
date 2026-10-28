"""The author backend and the review seats of a site whose model work happens on an executor
(`RH_EXECUTOR=remote`; rhweb/remote.py, docs/EXECUTOR.md).

`RemoteBackend` has the interface of the backends in rhweb/agent/backends.py; each call becomes a job that
an executor takes. `RemoteSeat` has a reviewer's interface. The runner and the venue do not know the
difference, with two exceptions the runner asks about: a remote backend makes the study's folder itself
(`makes_workspace`), and it brings the platform's checks back with the folder (`checks`)."""
from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path

from . import remote
from .agent.backends import AgentError, Cancelled, RunContext, normalize_brief, normalize_questions, report_meter
from .review import ReviewError


class RemoteBackend:
    remote = True
    makes_workspace = True          # a new study's folder is made on the executor, where the experiment interpreter is
    uses_credential = False         # a run's GitHub login never leaves the site

    def __init__(self, rem: remote.Remote, settings, name: str = "claude"):
        self.rem, self.s = rem, settings
        self.name = name            # what kind of agent the executor runs, as the site is configured
        self.model = getattr(settings, "claude_model", "") if name == "claude" else "mock"
        self.detach = lambda project_id: False      # the runner says when it is the site that is stopping, not the person
        self._checks: dict[str, dict] = {}
        self._began: dict[str, float] = {}      # study -> when an executor took its current run or revision
        self._lock = threading.Lock()

    # ------------------------------------------------------------ helpers
    def _rel(self, ws: Path) -> str:
        try:
            return str(Path(ws).resolve().relative_to(Path(self.s.workspaces_dir).resolve()))
        except ValueError as e:
            raise AgentError("the study's folder is not under this site's workspaces") from e

    def _light(self, kind: str, args: dict, tree: Path | None = None, timeout_s: int = 900) -> dict:
        try:
            return self.rem.call(kind, args, key=f"{kind}:{uuid.uuid4().hex}", tree=tree, timeout_s=timeout_s)
        except remote.RemoteError as e:
            raise AgentError(str(e)) from e

    def _heavy(self, kind: str, ctx: RunContext, args: dict, tree: Path | None) -> dict:
        ws = Path(ctx.workspace)
        with self._lock:
            self._began.pop(ctx.project_id, None)

        def claimed(when: float | None) -> None:
            with self._lock:
                if when:
                    self._began[ctx.project_id] = when
                else:                           # back in line: nothing is owed for a taking that did not last
                    self._began.pop(ctx.project_id, None)
            if when:                            # a new taking counts its model usage from nothing, as its compute
                ctx.meter.clear()
                try:
                    ctx.emit("meter", json.dumps({"model_usd": 0.0, "reset": True}), None)
                except Exception:
                    pass
        try:
            out = self.rem.call(kind, {"project_id": ctx.project_id, "seed": ctx.seed, "brief": ctx.brief, "brand": ctx.brand,
                                       "env": dict(ctx.env or {}), "resume": bool(ctx.resume),
                                       "note": ctx.note, "workspace": self._rel(ws), "min_pages": int(self.s.min_pages),
                                       "swarm": bool(getattr(ctx, "swarm", False)), "swarm_parallel": int(getattr(ctx, "swarm_parallel", 3) or 3),
                                       "swarm_rounds": int(getattr(ctx, "swarm_rounds", 0) or 0),
                                       "swarm_biases": list(getattr(ctx, "swarm_biases", None) or []),
                                       "climb": bool(getattr(ctx, "climb", False)), "swarm_agents": int(getattr(ctx, "swarm_agents", 0) or 0),
                                       "swarm_max_usd": float(getattr(ctx, "swarm_max_usd", 0) or 0), **args},
                                key=f"{kind}:{ctx.project_id}", tree=tree, back=ws, emit=ctx.emit, cancel=ctx.cancel,
                                detach=lambda: bool(self.detach(ctx.project_id)), on_claim=claimed,
                                timeout_s=0)        # no time limit: a lost executor is caught by its lease, a Stop by `cancel`
        except (remote.RemoteCancelled, remote.Detached) as e:
            raise Cancelled(str(e)) from e
        except remote.RemoteError as e:
            raise AgentError(str(e)) from e
        if isinstance(out.get("checks"), dict):
            with self._lock:
                self._checks[str(ws.resolve())] = out["checks"]
        if isinstance(out.get("usage"), dict):          # what the run took, measured where it ran
            ctx.usage = out["usage"]
            if isinstance(out["usage"].get("model_usd"), (int, float)):     # its model usage, for the charge
                report_meter(ctx, float(out["usage"]["model_usd"]), final=True)
        return out.get("result") if isinstance(out.get("result"), dict) else {}

    def work_started(self, project_id: str) -> float | None:
        """When an executor took the study's current run or revision, while it goes on (None: not taken yet)."""
        with self._lock:
            return self._began.get(project_id)

    def work_began(self, project_id: str) -> float | None:
        """When an executor took the study's last run or revision; None when none ever did (nothing is owed for it)."""
        with self._lock:
            return self._began.pop(project_id, None)

    # ------------------------------------------------------------ the backend interface
    def clarify(self, seed: str, classes: tuple | None = None) -> dict:
        return normalize_questions(self._light("clarify", {"seed": seed, "classes": list(classes or ())}).get("questions") or {})

    def brief(self, seed: str, answers: dict, questions: dict | None = None, classes: tuple | None = None) -> dict:
        return normalize_brief(self._light("brief", {"seed": seed, "answers": answers, "questions": questions,
                                                     "classes": list(classes or ())}).get("brief") or {}, seed)

    def chat(self, workspace: Path | None, info: dict, history: list[dict], message: str) -> str:
        tree = Path(workspace) if workspace and Path(workspace).is_dir() else None
        return str(self._light("chat", {"info": info, "history": history, "message": message}, tree=tree, timeout_s=600).get("reply") or "")

    def run(self, ctx: RunContext) -> dict:
        ws = Path(ctx.workspace)
        return self._heavy("run", ctx, {"scaffold": getattr(ctx, "scaffold", None) or {}}, ws if ws.is_dir() else None)

    def revise(self, ctx: RunContext) -> dict:
        return self._heavy("revise", ctx, {"revision": ctx.revision, "waiver": getattr(ctx, "waiver", None)}, Path(ctx.workspace))

    def checks(self, ws: Path, waiver: dict | None = None) -> dict:
        """The platform's checks of the study in `ws`, made where the paper can be built and its runs executed again:
        what came back with the last run or revision of this folder, or a job of its own."""
        with self._lock:
            got = self._checks.pop(str(Path(ws).resolve()), None)
        if got is not None:
            return got
        try:
            out = self.rem.call("verify", {"waiver": waiver, "min_pages": int(self.s.min_pages)}, key=f"verify:{uuid.uuid4().hex}",
                                tree=Path(ws), back=Path(ws), timeout_s=3600)
        except remote.RemoteError as e:
            raise AgentError(str(e)) from e
        if not isinstance(out.get("checks"), dict):
            raise AgentError("the executor returned no check report")
        return out["checks"]


class RemoteSeat:
    """One seat of the review panel, held by a reviewer on the executor. The seat's reply is stamped there
    (`_backend`); who holds a seat is never stored or shown either way (reviews are blind)."""
    runs_code = True
    access = "executor"

    def __init__(self, rem: remote.Remote, spec: str, slot: int, timeout_s: int = 0):
        self.rem, self.spec, self.slot, self.timeout_s = rem, spec.strip(), int(slot), int(timeout_s)
        family, _, model = self.spec.partition(":")
        self.family, self.model, self.label = family.strip().lower(), model.strip(), f"seat {slot}"

    def available(self, env: dict | None = None) -> bool:
        return True                 # it waits for an executor like every other job

    def identity(self) -> dict:
        from . import review as rv
        return rv.reviewer_identity(self)

    def _call(self, kind: str, materials, args: dict) -> dict:
        meta = {k: getattr(materials, k) for k in ("title", "abstract", "field", "integrity", "venue", "commit", "files", "skipped", "digest")}
        inputs = getattr(materials, "inputs", None)
        try:
            return self.rem.call(kind, {"seat": self.spec, "materials": meta, **args},
                                 key=f"{kind}:{materials.digest or uuid.uuid4().hex}:{args.get('round', 0)}:{self.slot}:{self.spec}",
                                 tree=Path(materials.root), extra={"inputs": Path(inputs)} if inputs else None,
                                 timeout_s=self.timeout_s + 600 if self.timeout_s > 0 else 0)     # 0: no time limit
        except remote.RemoteError as e:
            raise ReviewError(str(e)) from e

    def review(self, materials, *, round: int, previous: dict | None, rubric_prompt: str) -> dict:
        return self._call("review", materials, {"round": int(round), "previous": previous, "rubric_prompt": rubric_prompt}).get("review")

    def meta_review(self, materials, reviews: list[dict], rule_preview: dict, *, previous: dict | None = None) -> dict:
        return self._call("meta_review", materials, {"reviews": reviews, "rule_preview": rule_preview, "previous": previous,
                                                     "round": int((rule_preview or {}).get("round") or 0)}).get("meta_review")


def remote_panel(rem: remote.Remote, settings, env: dict | None = None) -> tuple[list, object | None]:
    """(panel, chair): one RemoteSeat per configured seat (RH_REVIEW_PANEL, RH_REVIEW_CHAIR). Whether the executor
    can fill a seat is found out when the seat is asked: a seat it cannot fill fails like any failed reviewer."""
    import os
    e = os.environ if env is None else env
    timeout = max(0, int(getattr(settings, "review_timeout_s", 0) or 0))       # 0: no time limit (the default)
    specs = [s.strip() for s in (e.get("RH_REVIEW_PANEL") or settings.review_panel).split(",") if s.strip()]
    panel = [RemoteSeat(rem, spec, i, timeout) for i, spec in enumerate(specs, 1)]
    chair_spec = (e.get("RH_REVIEW_CHAIR") or settings.review_chair).strip()
    return panel, (RemoteSeat(rem, chair_spec, 0, timeout) if chair_spec else None)
