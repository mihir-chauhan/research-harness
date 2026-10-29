"""Agent backends. A backend answers three calls:

  clarify(seed)            -> {field, subfield, understanding, questions[]}
  brief(seed, answers)     -> the research brief (title, slug, hypotheses, baselines, tasks, ...)
  run(ctx)                 -> carries out the study inside ctx.workspace, emitting progress events
  revise(ctx)              -> after a review round: carries out the direction a person wrote (ctx.revision), nothing else

`claude` drives headless Claude Code (`claude -p`) with the pipeline prompt. `mock` uses no model:
it runs one fixed, real, tiny experiment through exactly the same `rh` plumbing, so the whole
platform can be tested and demonstrated offline and deterministically.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from rh import knowledge

from .. import blind, compute
from .. import review as rv
from . import fallback, jail, limits, usage
from .fallback import LimitHit

PROMPTS = Path(__file__).resolve().parent / "prompts"
Emit = Callable[[str, str, str | None], None]   # (kind, message, phase)


class AgentError(RuntimeError):
    pass


class Cancelled(AgentError):
    pass


class ModelUnavailable(AgentError):
    """No model login that can do this work is available now (rhweb/agent/fallback.py): the work waits for one."""


@dataclass
class RunContext:
    project_id: str
    seed: str
    brief: dict
    workspace: Path
    python: str
    brand: str
    emit: Emit
    cancel: threading.Event = field(default_factory=threading.Event)
    # no wall-clock limit: a run goes on until it finishes, fails, is stopped by its owner, or its machine is lost
    env: dict = field(default_factory=dict)
    resume: bool = False
    transcript: Path | None = None      # raw agent transcript; kept outside the workspace (it is never published)
    note: str = ""                      # why the previous attempt ended (failed checks, an error), for a rerun
    # a revision after a review round: {"round", "direction" (written by a person), "direction_author", "reviews",
    # "meta_review", "decision"}. Only `revise` reads it; without a direction there is no revision.
    revision: dict = field(default_factory=dict)
    # the run's own GitHub login, when the site hands one out (rhweb/agent/gitcred.py); None: the agent has none
    credential: object | None = None
    usage: dict = field(default_factory=dict)       # what the run's processes took (set by the backend when it ends)
    scaffold: dict = field(default_factory=dict)    # for a backend that makes the study's folder itself: what the scaffold needs
    waiver: dict | None = None                      # a revision: the owner's waiver for named run records, for the checks
    # the model usage of this attempt so far, {"model_usd": tokens at list price}; kept current by the backend, which
    # also sends it as "meter" lines (`report_meter`): what the run is charged for its model work (rhweb/billing.py)
    meter: dict = field(default_factory=dict)
    # the owner's directions for the research swarm (rhweb/swarm.py): a callable that returns the ones not taken yet
    steering: object | None = None
    swarm_parallel: int = 3                         # swarm rounds at once (the site's RH_SWARM_PARALLEL)
    swarm_rounds: int = 0                           # the swarm's round budget (0: the backend's default)
    swarm: bool = False                             # run the study as a swarm (rhweb/swarm.py: enabled)
    swarm_biases: list | None = None                # the starting biases a person approved for the study's field (rhweb/god.py)
    climb: bool = False                             # the study agent hillclimbs on validation (`rh climb`): exploration "focused"
    swarm_agents: int = 0                           # starting agents of the swarm (0: the backend's default)
    swarm_max_usd: float = 0.0                      # the swarm's model spend cap at list price (0: none of its own)
    swarm_halt: object | None = None                # a callable: True when the owner of the platform switched swarms off


METER_EVERY_S = 15.0        # how often a running agent's model usage is sent to the platform at most


def report_meter(ctx: RunContext, model_usd: float, final: bool = False) -> None:
    """Record the attempt's model usage so far and send it as a "meter" line (at most every METER_EVERY_S, and always
    when `final`). The line is the platform's, never shown: it keeps the credit hold in step with what the run uses."""
    from ..billing import usable_usd
    if not usable_usd(model_usd):           # not a believable figure (a forged or broken usage line): the last one stands
        logging.getLogger("rhweb.agent").warning("study %s: an unusable model-usage figure was ignored", ctx.project_id)
        model_usd = 0.0
    ctx.meter["model_usd"] = round(max(float(model_usd or 0), float(ctx.meter.get("model_usd") or 0)), 6)
    now = time.monotonic()
    if final or now - float(ctx.meter.get("_sent", 0.0)) >= METER_EVERY_S:
        ctx.meter["_sent"] = now
        try:
            ctx.emit("meter", json.dumps({"model_usd": ctx.meter["model_usd"]}), None)
        except Exception:                   # a lost line costs the next one nothing: it carries the total
            logging.getLogger("rhweb.agent").exception("could not send the run's model usage")


def session_usd(seen: dict, model: str, ev: dict | None = None) -> float:
    """What one agent session's tokens come to at list price: its final usage line when it came, else the messages'.
    `ev`: the line just read; the messages' total is kept up to date one message at a time. A usage figure that cannot
    be read counts as nothing (the caller keeps the last good total)."""
    res = seen.get("result")
    try:
        if isinstance(res, dict) and isinstance(res.get("usage"), dict):
            return fallback.estimate_usd(_top_model(res) or model, res["usage"])
        msg = (ev or {}).get("message") if (ev or {}).get("type") == "assistant" else None
        if isinstance(msg, dict) and msg.get("id") and isinstance(msg.get("usage"), dict):
            per = seen.setdefault("usd_by_message", {})
            new = fallback.estimate_usd(str(msg.get("model") or model), msg["usage"])
            seen["usd_total"] = float(seen.get("usd_total") or 0.0) + new - per.get(str(msg["id"]), 0.0)
            per[str(msg["id"])] = new
    except (TypeError, ValueError, AttributeError, OverflowError):
        return float(seen.get("usd_total") or 0.0)
    return float(seen.get("usd_total") or 0.0)


def revision_direction(ctx: RunContext) -> str:
    """The person's direction for a revision. No direction, no revision: an agent never chooses its own."""
    direction = str((ctx.revision or {}).get("direction") or "").strip()
    if not direction:
        raise AgentError("a revision needs the direction written by a person; there is none")
    return direction


def slugify(s: str, n: int = 48) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")[:n].strip("-") or "study"


def _json_from(text: str) -> dict:
    """First JSON object in a model reply (tolerates a code fence or stray prose)."""
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if m:
        text = m.group(1)
    start = text.find("{")
    if start < 0:
        raise AgentError("the model did not return JSON")
    depth, in_str, esc = 0, False, False
    for i in range(start, len(text)):
        c = text[i]
        if in_str:
            esc = (c == "\\") and not esc
            if c == '"' and not esc:
                in_str = False
            if c != "\\":
                esc = False
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[start:i + 1])
    raise AgentError("the model returned incomplete JSON")


def normalize_questions(d: dict) -> dict:
    qs = []
    for i, q in enumerate((d.get("questions") or [])[:5], 1):
        if isinstance(q, dict) and str(q.get("question", "")).strip():
            qs.append({"id": f"q{i}", "question": str(q["question"]).strip()[:400], "why": str(q.get("why", "")).strip()[:300],
                       "options": [str(o).strip()[:200] for o in (q.get("options") or [])[:4] if str(o).strip()]})
    if not qs:
        raise AgentError("no clarifying questions were produced")
    return {"field": str(d.get("field") or ""), "subfield": str(d.get("subfield") or ""),
            "understanding": str(d.get("understanding") or "")[:500], "questions": qs}


def normalize_brief(d: dict, seed: str) -> dict:
    def lst(k, n=8):
        v = d.get(k) or []
        return [str(x).strip()[:700] for x in (v if isinstance(v, list) else [v]) if str(x).strip()][:n]

    title = str(d.get("title") or seed).strip()[:160]
    try:
        minutes = max(5, min(int(d.get("est_minutes") or 30), 240))
    except (TypeError, ValueError):
        minutes = 30
    return {"title": title, "slug": slugify(d.get("slug") or title), "field": str(d.get("field") or ""),
            "subfield": str(d.get("subfield") or ""), "question": str(d.get("question") or "").strip()[:600],
            "hypotheses": lst("hypotheses"), "method": str(d.get("method") or "").strip()[:1200],
            "baselines": lst("baselines"), "tasks": lst("tasks"), "metrics": lst("metrics"), "ablations": lst("ablations"),
            "plan": lst("plan", 12), "out_of_scope": lst("out_of_scope"),
            "hardware": "cpu", "est_minutes": minutes}


HARNESS_ROOT = Path(__file__).resolve().parent.parent.parent


def harness_env(extra: dict | None = None) -> dict:
    """Environment for harness subprocesses: the experiment interpreter may be a separate virtualenv
    (scientific stack) that does not have the harness installed, so the harness is put on PYTHONPATH."""
    env = _Env({**os.environ, "MPLBACKEND": "Agg", "RH_HOST_LABEL": "worker", **(extra or {})})      # run records never name this machine
    env["PYTHONPATH"] = os.pathsep.join(x for x in (str(HARNESS_ROOT), os.environ.get("PYTHONPATH", "")) if x)
    # what the platform set on purpose, as opposed to what this process happened to inherit (`_claude_env`)
    env.explicit = {"MPLBACKEND", "RH_HOST_LABEL", "PYTHONPATH"} | set(extra.explicit if isinstance(extra, _Env) else (extra or {}))
    return env


class _Env(dict):
    """An environment that remembers which names the platform put there itself."""
    explicit: set = frozenset()


# ---- process guard
# The study agent runs model-written shell commands on this machine. On 2026-10-01 one ran `pkill -f "cat"`
# to stop its own `cat`, and SIGTERM went to every process of the user whose command line contained "cat"
# ("/System/Applications/...", other agents). So the agent is started inside a sandbox in which a signal can
# only reach a process of the same sandbox: enforced by the kernel for the agent and everything it starts.
log = logging.getLogger("rhweb.agent")
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
SIGNAL_SANDBOX = "(version 1)(allow default)(deny signal)(allow signal (target same-sandbox))"
PROTECTED: list[str] = []          # files and folders no guarded process may read or write (set by `protect`)


DATA_DIR: list[str] = []           # the platform's data folder the profile is built around (set by `protect`)


def protect(paths, data_dir=None) -> None:
    """Name the files model-written commands must not touch: the platform's keys, database and settings,
    and this machine's credentials for other services (rhweb/security.py, `protected_paths`). The kernel
    then refuses them to the agent and to everything it starts. This is not full confinement (issue #2)."""
    data_dir = data_dir or getattr(paths, "data_dir", None)
    if data_dir:
        DATA_DIR[:] = [os.path.realpath(data_dir)]
    ok = {str(p) for p in paths if _writable_in_profile(p)}
    for p in sorted({str(p) for p in paths} - ok):     # cannot be written into the profile: say so rather than leave it open in silence
        log.warning("sandbox: cannot protect a path with a quote or backslash in it: %r", p)
    PROTECTED[:] = sorted(ok)


def _writable_in_profile(p) -> bool:
    return '"' not in str(p) and "\\" not in str(p) and "\n" not in str(p)


def _data_dir() -> str:
    """The data folder: what `protect` was told, else what the environment says (a command-line run)."""
    return DATA_DIR[0] if DATA_DIR else os.path.realpath(Path(os.environ.get("RH_DATA_DIR") or HARNESS_ROOT / "data").expanduser())


# What follows is the profile (AG-3, AG-4, AG-5, AG-8). It stays `(allow default)`: the model CLIs and the experiments
# need more of the system than can be listed, and each run gets its own container in the Linux deployment. In a
# profile the LAST rule that matches decides, so the order below is: wide denials, then what a run needs out of them,
# then what nothing may write, then this run's own folders, then the files nothing may touch at all.
HOME_PRIVATE = ("Documents", "Desktop", "Downloads", "Pictures", "Movies", "Music", "Donna")     # read and write refused
HOME_PRIVATE_PREFIX = ("AJAP",)                                                                   # ~/AJAP, ~/AJAP-anything
# Refused for writing: where a process that ran once could arrange to run again, as this user, outside the sandbox.
HOME_NO_WRITE = (
    "Library/LaunchAgents", "Library/LaunchDaemons",
    ".zshrc", ".zshenv", ".zprofile", ".zlogin", ".zlogout", ".bashrc", ".bash_profile", ".bash_login", ".bash_logout", ".profile",
    ".inputrc", ".cshrc", ".tcshrc", ".config/fish", ".config/zsh", ".gitconfig", ".config/git", ".local/bin", "bin",
    # the model CLIs' standing instructions, hooks and programs (their sessions, caches and ~/.claude.json stay writable)
    ".claude/settings.json", ".claude/settings.local.json", ".claude/CLAUDE.md", ".claude/skills", ".claude/agents",
    ".claude/commands", ".claude/hooks", ".claude/plugins", ".claude/keybindings.json", ".local/share/claude",
    ".codex/config.toml", ".codex/AGENTS.md", ".codex/skills", ".codex/plugins", ".codex/prompts", ".codex/rules",
    "Library/Application Support/Claude/claude_desktop_config.json")
SYSTEM_NO_WRITE = ("/opt/homebrew", "/usr/local")
SCRATCH_PREFIXES = ("rh-rerun-", "rh-reexec-", "rh-review-")       # the platform's per-round folders in the temp folder


def _q(path) -> str:
    return '"' + str(path) + '"'


def _rx(path) -> str:
    """`path` as the start of a profile regex."""
    return re.sub(r"([.\[\](){}*+?^$|])", r"\\\1", str(path))


def _real(paths) -> list[str]:
    out = []
    for p in paths or ():
        r = os.path.realpath(Path(p).expanduser())
        if _writable_in_profile(r) and r not in out:
            out.append(r)
        elif r not in out:
            log.warning("sandbox: a path with a quote or backslash in it cannot be named in the profile: %r", r)
    return out


def _loopback_ports() -> list[str]:
    """Ports on this machine a guarded process may not connect to: the platform's own (a request from this machine
    is taken for the tunnel's, so it could choose the address the limits count against), and RH_SANDBOX_DENY_PORTS.
    RH_SANDBOX_PLATFORM_PORT=allow leaves the platform's port open; RH_SANDBOX_DENY_PORTS=* closes every local port."""
    extra = [p.strip() for p in os.environ.get("RH_SANDBOX_DENY_PORTS", "").split(",") if p.strip()]
    if "*" in extra:
        return ["*"]
    ports = [] if os.environ.get("RH_SANDBOX_PLATFORM_PORT") == "allow" else [os.environ.get("RH_PORT") or "8787"]
    return sorted({p for p in ports + extra if p.isdigit() and 0 < int(p) < 65536}, key=int)


def sandbox_profile(allow=None, read=None) -> str:
    """The profile of a guarded process. `allow`: the folders this run may read and write (the study's workspace, a
    reviewer's scratch folder); `read`: folders it may only read (a review copy; the workspace, for the chat assistant
    and a re-run). With either given, every other study's workspace, review copy, scratch folder and transcript is
    refused. With neither (the older call) the workspaces and review copies as a whole stay open."""
    if not PROTECTED:                      # a process that never built the web app (a command-line run): the same list, from the environment
        from .. import security
        protect(security.protected_paths(Path(os.environ.get("RH_DATA_DIR") or HARNESS_ROOT / "data").expanduser()))
    per_run = allow is not None or read is not None
    allow, read = _real(allow), _real(read)
    home, data, harness = os.path.realpath(Path.home()), _data_dir(), os.path.realpath(HARNESS_ROOT)
    tmp = os.path.realpath(tempfile.gettempdir())
    R, W, RW = "file-read*", "file-write*", "file-read* file-write*"
    rules: list[str] = []

    def rule(verb: str, ops: str, *filters: str) -> None:
        if filters:
            rules.append(f"({verb} {ops} {' '.join(filters)})")

    sub = lambda paths: [f"(subpath {_q(p)})" for p in paths if _writable_in_profile(p)]
    # 1. the owner's own folders and other projects, and all of the platform's data folder
    private = [os.path.join(home, n) for n in HOME_PRIVATE]
    rule("deny", RW, *sub(private), *[f'(regex #"^{_rx(os.path.join(home, n))}")' for n in HOME_PRIVATE_PREFIX], *sub([data]))
    # 2. what a run needs out of them: the harness and the interpreters (read), the `rh` shim and the experiment
    #    environment in the data folder (read), its own folders. Their parent folders can be looked at, not listed.
    interpreters = {os.path.realpath(p) for p in (sys.prefix, sys.base_prefix)}
    for exe in (sys.executable, os.environ.get("RH_PYTHON") or ""):
        if exe:
            interpreters |= {str(Path(exe).parent.parent), os.path.realpath(Path(os.path.realpath(exe)).parent.parent)}
    wide = lambda p: p in ("/", "") or home == p or home.startswith(p.rstrip("/") + "/")        # never re-open the home folder itself
    needed = [p for p in [harness, *sorted(interpreters)] if not wide(p)]
    data_read = [os.path.join(data, "bin"), os.path.join(data, "envs")]
    rule("allow", R, *sub(needed + data_read + read + allow))
    parents: list[str] = []
    for p in needed + data_read + read + allow + [data]:
        for a in Path(p).parents:
            if str(a) != "/" and str(a) not in parents:
                parents.append(str(a))
    rule("allow", "file-read-metadata", *[f"(literal {_q(p)})" for p in parents + [data] if _writable_in_profile(p)])
    # 3. nothing a run starts may write: the harness and the interpreter the server itself imports from, the shared
    #    `rh` shim and experiment environment, everything on the server's PATH, and the places listed above
    on_path = [os.path.realpath(d) for d in os.environ.get("PATH", "").split(os.pathsep)
               if d and os.path.isdir(d) and not os.path.realpath(d).startswith((tmp + "/", "/private/tmp/", "/private/var/folders/"))]
    rule("deny", W, *sub(dict.fromkeys([harness, *sorted(p for p in interpreters if not wide(p)),
                                        *[os.path.join(home, n) for n in HOME_NO_WRITE],
                                        *[os.path.realpath(os.path.join(home, n)) for n in HOME_NO_WRITE],      # where a link leads
                                        *SYSTEM_NO_WRITE, *sorted(p for p in set(on_path) if not wide(p))])))
    # 4. the studies. Per run: its own folders only. Otherwise the workspaces and review copies as a whole.
    if per_run:
        rule("deny", RW, *[f'(regex #"^{_rx(os.path.join(tmp, n))}")' for n in SCRATCH_PREFIXES])
        rule("allow", R, *sub(read))
        rule("deny", W, *sub(read))
        rule("allow", RW, *sub(allow))
        # the platform's own git commands read this file outside the sandbox (rhweb/github.py): the run cannot rewrite it
        repos = [p for p in allow if os.path.isfile(os.path.join(p, ".git", "config"))]
        rule("deny", W, *[f"(literal {_q(os.path.join(p, n))})" for p in repos for n in (".git", ".git/config", ".git/commondir")])
    else:
        rule("allow", RW, *sub([os.path.join(data, "workspaces"), os.path.join(data, "review-copies")]))
    # 5. never, whatever was allowed above: the platform's keys and database, this machine's other logins
    rule("deny", RW, *sub(PROTECTED))
    # 6. this machine's own services
    rule("deny", "network-outbound", *[f'(remote ip "localhost:{p}")' for p in _loopback_ports()])
    return SIGNAL_SANDBOX + "".join(rules)


KILL_SHIM = ("#!/bin/sh\n"
             'echo "$(basename "$0") is not available here: other programs run on this machine. Stop only a process you started," >&2\n'
             'echo "by the PID you saved (cmd & pid=\\$!; ...; kill \\$pid). Signals outside this job are blocked." >&2\n'
             "exit 1\n")


def signal_guard(allow=None, read=None) -> list[str]:
    """Command prefix that confines the agent's processes; empty where there is none. macOS: `sandbox-exec`, which
    confines signals to the agent's own processes and its files to what `sandbox_profile` leaves it (`allow` / `read`:
    this run's own folders). Linux with the server as root, i.e. in the container: a Unix user per study
    (rhweb/agent/jail.py), which the kernel keeps from every other user's processes and files; the folders are
    handed to that user by `guard_for`."""
    if sys.platform == "darwin" and os.access(SANDBOX_EXEC, os.X_OK):
        return [SANDBOX_EXEC, "-p", sandbox_profile(allow, read)]
    if jail.enabled():
        return jail.prefix()
    return []


def _interpreter_home(python: str) -> list[str]:
    """The environment an experiment interpreter lives in (`<env>/bin/python` -> `<env>`), for a run to read and not
    write; nothing for a bare name, and never the home folder or a folder above it."""
    if not os.path.isabs(str(python)):
        return []
    env, home = os.path.realpath(Path(python).parent.parent), os.path.realpath(Path.home())
    return [] if env == "/" or home == env or home.startswith(env.rstrip("/") + "/") else [env]


def run_guard(allow=None, read=None) -> list[str]:
    """`signal_guard` for one run's folders; empty where there is no guard (a test may switch `signal_guard` off).
    The jail's prefix comes back as it is: its folders are named by `guard_for`."""
    guard = signal_guard()
    if not guard or jail.is_prefix(guard) or (allow is None and read is None):
        return guard
    return [SANDBOX_EXEC, "-p", sandbox_profile(allow, read)]


_REFUSED: str | None = None      # why this server runs no model-written command itself (None: it does)
_executor = threading.local()    # .working: this thread does an executor's job (rhweb/executor.py), which is exactly that work


def refuse_local(reason: str | None) -> None:
    """A site whose model work is done by an executor (RH_EXECUTOR=remote, rhweb/remote.py) runs none of it itself:
    `guard_for` then refuses every command that is model-written or drives a model, whoever asks. None: as before."""
    global _REFUSED
    _REFUSED = reason


def guard_for(own=None, *, read=None, codex_auth: bool = False) -> list[str]:
    """The guard for a command that works in the directories `own` and reads the directories `read`.

    macOS: the sandbox profile of this run, `own` to read and write and `read` to read only; with neither given
    (None) the older profile, which leaves the workspaces as a whole open. The container: the jail hands `own` to the
    study's user, the user that already owns the first of them. `read` is not named there: what a user may read is a
    matter of who owns the files."""
    if _REFUSED and not getattr(_executor, "working", False):
        raise AgentError(f"{_REFUSED}: this server does not run model-written commands")
    guard = run_guard(own, read)
    if not guard and jail.required() and not jail.unguarded_ok():
        # the container with its jail off (RH_JAIL=0, or the self-check failed): the command would run as root
        raise AgentError("this host has no process guard for model-written commands: it cannot run them as a study's own user "
                         "(the jail is off, docs/AGENTS_CLOUD.md): refused")
    return jail.with_own(guard, own or (), codex_auth=codex_auth)


def guarded(cmd: list[str], own=None, *, read=None, codex_auth: bool = False) -> list[str]:
    """`cmd` behind the guard (`guard_for`). Without a guard the run is refused unless the operator opted in
    (RH_ALLOW_UNGUARDED=1, e.g. inside a container that is itself the boundary)."""
    guard = guard_for(own, read=read, codex_auth=codex_auth)
    if not guard and os.environ.get("RH_ALLOW_UNGUARDED") != "1":
        raise AgentError("this host has no process guard for model-written commands (sandbox-exec, or the "
                         "per-study users of the container: docs/AGENTS_CLOUD.md); run inside a container and set RH_ALLOW_UNGUARDED=1")
    return guard + cmd


def prompt_on_stdin() -> bool:
    """In the container every user can list every process with its arguments, so a prompt (a person's idea,
    their direction for a revision) is never an argument there: the model CLI reads it from its input."""
    return jail.enabled()


def ensure_rh_shim(bin_dir: Path, python: str) -> Path:
    """`rh` on PATH for the agent, bound to the experiment interpreter and this harness checkout; plus
    `pkill` / `killall` stand-ins that refuse with an explanation (the kernel guard is the enforcement).

    The folder is first on every agent's PATH and is shared by the studies (AG-8), so it holds these three files and
    nothing else: anything another name left there is removed, and each file is written anew beside it and moved into
    place (a link planted under one of the names is replaced, not followed). The platform calls this before the
    agent starts, outside the sandbox; inside it the folder cannot be written (`sandbox_profile`)."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    shim = bin_dir / "rh"
    body = f'#!/bin/sh\nPYTHONPATH="{HARNESS_ROOT}${{PYTHONPATH:+:$PYTHONPATH}}" exec "{python}" -m rh.cli "$@"\n'
    wanted = {shim: body, bin_dir / "pkill": KILL_SHIM, bin_dir / "killall": KILL_SHIM}
    # only in the platform's own folder (<data>/bin): a folder somebody else passed in is theirs, and is left as it is
    ours = os.path.realpath(bin_dir) == os.path.join(_data_dir(), "bin")
    for other in (bin_dir.iterdir() if ours else ()):
        if other in wanted or other.name.startswith(".rh-shim-") or (other.is_dir() and not other.is_symlink()):
            continue
        log.warning("removing %s from the agents' PATH folder: the platform did not put it there", other.name)
        try:
            other.unlink()
        except OSError as e:
            raise AgentError(f"the agents' PATH folder holds a file the platform did not put there and cannot remove: {other.name}") from e
    for path, text in wanted.items():
        try:
            same = not path.is_symlink() and path.is_file() and path.read_text() == text and os.access(path, os.X_OK)
        except (OSError, UnicodeDecodeError):
            same = False
        if not same:
            tmp = bin_dir / f".rh-shim-{os.getpid()}-{threading.get_ident()}-{path.name}"
            tmp.write_text(text)
            tmp.chmod(0o755)
            os.replace(tmp, path)
    return shim


def rh(python: str, workspace: Path, *args: str, env: dict | None = None, check: bool = True, timeout: int = 900) -> subprocess.CompletedProcess:
    """Run an `rh` subcommand against a workspace."""
    e = _claude_env(harness_env({**(env or {}), "RH_PROJECT": str(workspace)}))      # it reads agent-written files: none of the server's secrets go along
    # in the container it also runs as the study's own user, like everything else that touches the study's files
    r = subprocess.run(jail_for(workspace) + [python, "-P", "-s", "-m", "rh.cli", *args], cwd=workspace, env=e, capture_output=True, text=True,
                       timeout=timeout)
    if check and r.returncode != 0:
        raise AgentError(f"rh {' '.join(args[:3])} failed: {blind.tail(r.stdout + r.stderr, 600)}")
    return r


# =============================================================================== mock
MOCK_TRAIN = r'''"""Gradient descent variants on an ill-conditioned least-squares problem (numpy only).

usage: run.py --system gd|momentum|adam --task cond10|cond1000 --seed S --out metrics.json [--beta 0.9] [--config cfg.json]
Writes {"final_loss": float, "steps_to_tol": float}. The config (momentum only) may set beta, lr_scale (the step
in units of 1/L), nesterov (look-ahead gradient) and restart (reset the velocity when the loss rises).
"""
import argparse, json
import numpy as np

ap = argparse.ArgumentParser()
ap.add_argument("--system", required=True); ap.add_argument("--task", required=True)
ap.add_argument("--seed", type=int, required=True); ap.add_argument("--out", required=True)
ap.add_argument("--beta", type=float, default=0.9); ap.add_argument("--steps", type=int, default=400)
ap.add_argument("--config", default="")
a = ap.parse_args()
cfg = json.load(open(a.config)) if a.config else {}
beta = float(cfg.get("beta", a.beta))
lr_scale = float(cfg.get("lr_scale", 1.0))
nesterov, restart = bool(cfg.get("nesterov", 0)), bool(cfg.get("restart", 0))

rng = np.random.default_rng(a.seed)
d, n = 20, 200
cond = {"cond10": 10.0, "cond1000": 1000.0}[a.task]
scales = np.geomspace(1.0, np.sqrt(cond), d)            # column scales set the condition number
X = rng.normal(size=(n, d)) * scales
w_true = rng.normal(size=d)
y = X @ w_true + 0.01 * rng.normal(size=n)
H = X.T @ X / n
L = float(np.linalg.eigvalsh(H).max())                  # smoothness constant

def loss(w):
    r = X @ w - y
    return float(r @ r) / (2 * n)

w_star = np.linalg.lstsq(X, y, rcond=None)[0]
f_star = loss(w_star)
w = np.zeros(d); v = np.zeros(d); m = np.zeros(d); s = np.zeros(d)
tol, hit = 1e-3, None
for t in range(1, a.steps + 1):
    g = X.T @ (X @ w - y) / n
    if a.system == "gd":
        w = w - (1.0 / L) * g
    elif a.system == "momentum":                        # heavy ball (Nesterov's look-ahead and restarts when the config asks)
        if nesterov:
            g = X.T @ (X @ (w + beta * v) - y) / n
        before = loss(w)
        v = beta * v - (lr_scale / L) * g
        w = w + v
        if restart and loss(w) > before:
            v = np.zeros(d)
    elif a.system == "adam":
        m = 0.9 * m + 0.1 * g; s = 0.999 * s + 0.001 * g * g
        w = w - 0.05 * (m / (1 - 0.9 ** t)) / (np.sqrt(s / (1 - 0.999 ** t)) + 1e-8)
    else:
        raise SystemExit(f"unknown system {a.system}")
    if hit is None and loss(w) - f_star < tol:
        hit = t
fl = loss(w) - f_star
json.dump({"final_loss": fl if np.isfinite(fl) else 1e12, "steps_to_tol": float(hit if hit is not None else a.steps)}, open(a.out, "w"))
'''

SWARM_FIG = r'''import json, sys
from pathlib import Path
import matplotlib.pyplot as plt
ws = Path(sys.argv[1])
st = json.loads((ws / "results" / "swarm.json").read_text())
rows = [json.loads(l) for l in (ws / "results" / "runs.jsonl").read_text().splitlines() if l.strip()]
score = {}
for r in rows:                      # every point is a registry row: the figure shows recorded values only
    if r.get("group") == "swarm" and r.get("metrics") and (r.get("config") or {}).get("swarm_node"):
        score.setdefault(r["config"]["swarm_node"], []).append(r["metrics"][st["metric"]])
fig, ax = plt.subplots(figsize=(5, 3.2))
agents = sorted({n["agent"] for n in st["nodes"] if n.get("agent")}, key=lambda a: int(a[1:]))
for i, a in enumerate(agents):
    pts = [(n["round"], sum(score[n["id"]]) / len(score[n["id"]]), n.get("kept")) for n in st["nodes"]
           if n.get("agent") == a and n["id"] in score]
    if not pts:
        continue
    c = plt.cm.tab10(i % 10)
    ax.scatter([p[0] for p in pts if p[2]], [p[1] for p in pts if p[2]], color=c, label=a, s=28)
    ax.scatter([p[0] for p in pts if not p[2]], [p[1] for p in pts if not p[2]], facecolors="none", edgecolors=c, s=28)
if "n0" in score:
    ax.axhline(sum(score["n0"]) / len(score["n0"]), color="0.5", lw=0.8, ls="--", label="before")
ax.set_xlabel("round"); ax.set_ylabel(st["metric"] + " (validation)")
ax.legend(fontsize=6, ncol=3); fig.tight_layout()
for ext in ("pdf", "png"):
    out = ws / ("results/figures/swarm_progress." + ext if ext == "pdf" else "results/media/swarm_progress.png")
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=160)
'''


def ProjectPathsLite(ws):                   # noqa: N802 (the engine's paths for a study folder)
    from rh.paths import ProjectPaths
    return ProjectPaths(Path(ws))


MOCK_REFS = ["1412.6980", "1609.04747", "10.1016/0041-5553(64)90137-5"]
MOCK_BIB = r"""@article{kingma2014adam,
  title={{Adam: A Method for Stochastic Optimization}},
  author={Diederik P. Kingma and Jimmy Ba},
  journal={arXiv preprint arXiv:1412.6980},
  year={2014},
  eprint={1412.6980},
  archivePrefix={arXiv},
  url={https://arxiv.org/abs/1412.6980}
}
@article{ruder2016overview,
  title={{An overview of gradient descent optimization algorithms}},
  author={Sebastian Ruder},
  journal={arXiv preprint arXiv:1609.04747},
  year={2016},
  eprint={1609.04747},
  archivePrefix={arXiv},
  url={https://arxiv.org/abs/1609.04747}
}
@article{polyak1964some,
  title={{Some methods of speeding up the convergence of iteration methods}},
  author={B. T. Polyak},
  journal={USSR Computational Mathematics and Mathematical Physics},
  year={1964},
  doi={10.1016/0041-5553(64)90137-5},
  url={https://doi.org/10.1016/0041-5553(64)90137-5}
}
"""


class MockBackend:
    """No model. Fixed questions, a fixed brief shape, and one small real experiment."""
    name = "mock"
    model = "none (deterministic demo pipeline)"

    def clarify(self, seed: str, classes: tuple | None = None) -> dict:
        ranked = knowledge.route(seed)
        fid, sid = (ranked[0][1], ranked[0][2] or "") if ranked else ("", "")
        return normalize_questions({"field": fid, "subfield": sid,
            "understanding": f"Study: {seed.strip()[:200]}",
            "questions": [
                {"question": "What should the study measure?", "why": "Sets the primary metric.",
                 "options": ["Final accuracy or loss", "Sample efficiency (steps to a target)", "Robustness across conditions"]},
                {"question": "How large should the first study be?", "why": "Sets the compute budget.",
                 "options": ["Quick CPU study (minutes)", "Single-GPU study (hours)" if "gpu" in (classes or ())
                             else "Longer CPU study (up to 45 minutes)"]},
                {"question": "Which baseline matters most to you?", "why": "Decides what the method is compared against.",
                 "options": ["The standard baseline for the field", "The most recent published method", "A simple heuristic"]},
            ]})

    def chat(self, workspace: Path | None, info: dict, history: list[dict], message: str) -> str:
        """No model: says what it can read off the study's record."""
        n = 0
        runs = (workspace / "results" / "runs.jsonl") if workspace else None
        if runs and runs.exists():
            n = sum(1 for l in runs.read_text().splitlines() if l.strip())
        return (f"(Demo assistant, no language model.) This study is {info.get('status', 'unknown')}; its registry holds {n} logged "
                f"runs. With a model backend I would read the study's files and answer: {message[:200]}")

    def brief(self, seed: str, answers: dict, questions: dict | None = None, classes: tuple | None = None) -> dict:
        q = questions or {}
        return normalize_brief({
            "title": "A Pipeline Demonstration: Heavy-Ball Momentum on Ill-Conditioned Least Squares",
            "slug": "demo-" + slugify(seed, 32),
            "field": q.get("field") or "ml-theory-optimization", "subfield": q.get("subfield") or "",
            "question": "Does heavy-ball momentum reach a fixed tolerance in fewer steps than plain gradient descent and Adam as conditioning worsens?",
            "hypotheses": ["H1: momentum needs fewer steps than gradient descent at condition number 1000.",
                           "H2: the gap between momentum and gradient descent is smaller at condition number 10."],
            "method": "Demo backend (no language model): a fixed numpy experiment comparing gradient descent, heavy-ball "
                      "momentum and Adam on synthetic least squares. It exercises the pipeline; it is not a response to the seed.",
            "baselines": ["Gradient descent (reimplemented)", "Adam (reimplemented)"],
            "tasks": ["Least squares, condition number 10", "Least squares, condition number 1000"],
            "metrics": ["steps_to_tol (lower is better)", "final_loss (lower is better)"],
            "ablations": ["Momentum coefficient sweep (0.5, 0.8, 0.9, 0.95)"],
            "plan": ["Implement the three optimisers", "Run 3 seeds per system and task", "Sweep the momentum coefficient", "Tables, figures, paper"],
            "out_of_scope": ["Anything specific to the seed: the demo backend runs one fixed experiment"],
            "est_minutes": 30}, seed)

    def run(self, ctx: RunContext) -> dict:
        ws, py, emit = ctx.workspace, ctx.python, ctx.emit
        report_meter(ctx, 0.0, final=True)      # no model: the run is charged for its compute alone

        def step(phase: str, status: str, note: str = ""):
            if ctx.cancel.is_set():
                raise Cancelled("cancelled")
            args = ["phase", phase, status] + (["--note", note] if note else [])
            rh(py, ws, *args)
            emit("phase", f"{phase}: {status}" + (f" ({note})" if note else ""), phase)

        import yaml
        step("novelty", "in_progress")
        ry = yaml.safe_load((ws / "research.yaml").read_text())
        ry.update({"problem": ctx.brief.get("question", ""), "gap": "Demonstration run: no gap is claimed.",
                   "contribution": "None. This run demonstrates the platform pipeline with a textbook comparison.",
                   "hypotheses": [{"id": f"H{i + 1}", "statement": h, "test": "group main, metric steps_to_tol"}
                                  for i, h in enumerate(ctx.brief.get("hypotheses", []))],
                   "tasks": ["cond10", "cond1000"], "seeds": [0, 1, 2], "baselines": ["GD", "Adam"],
                   "metrics": {"steps_to_tol": {"higher_is_better": False}, "final_loss": {"higher_is_better": False}},
                   "ablations": []})
        ry["method"].update({"name": "Momentum", "summary": "Heavy-ball momentum with step 1/L.", "components": ["momentum"],
                             "entrypoint": "method/run.py --system momentum --task {task} --seed {seed} --out $RH_METRICS_FILE"})
        (ws / "research.yaml").write_text(yaml.safe_dump(ry, sort_keys=False))
        (ws / "literature" / "landscape.md").write_text(
            "# Landscape\n\nDemo run. Heavy-ball momentum is due to Polyak (1964); Adam to Kingma and Ba (2014); "
            "Ruder (2016) surveys gradient descent variants. No literature search was performed by the demo backend.\n")
        (ws / "proposal.md").write_text(f"# Proposal\n\nSeed: {ctx.seed}\n\n" + "\n".join(f"- {h}" for h in ctx.brief.get("hypotheses", [])) + "\n")
        (ws / "paper" / "refs.bib").write_text(MOCK_BIB)
        step("novelty", "done", "demo: fixed references")

        step("setup", "in_progress")
        (ws / "method" / "run.py").write_text(MOCK_TRAIN)
        (ws / "method" / "DESIGN.md").write_text("# Design\n\nThree optimisers on synthetic least squares, step size 1/L for GD and momentum, Adam with lr 0.05.\n"
                                                 "Momentum's knobs (beta, step in units of 1/L, Nesterov look-ahead, restart) are in "
                                                 "experiments/configs/momentum.json.\n")
        (ws / "experiments" / "configs").mkdir(parents=True, exist_ok=True)
        (ws / "experiments" / "configs" / "momentum.json").write_text(
            json.dumps({"beta": 0.9, "lr_scale": 1.0, "nesterov": 0, "restart": 0}, indent=2, sort_keys=True) + "\n")
        # the split: test seeds for the main runs, validation seeds for any tuning. Locked by the swarm (rh/swarm.py).
        (ws / "experiments" / "split.json").write_text(json.dumps({"test_seeds": [0, 1, 2], "val_seeds": [100, 101]}) + "\n")
        raw = ws / "results" / "raw"
        raw.mkdir(parents=True, exist_ok=True)
        step("setup", "done")
        momentum_cfg = ("--config", "experiments/configs/momentum.json")

        def run(kind, name, system, group, task, seed, extra=(), config=None):
            if ctx.cancel.is_set():
                raise Cancelled("cancelled")
            out = raw / f"{group}_{system}_{task}_s{seed}{'_' + str(config) if config else ''}.json".replace(" ", "")
            args = ["run", "--kind", kind, "--name", name, "--group", group, "--task", task, "--seed", str(seed),
                    "--metrics-file", str(out)]
            if config:
                args += ["--config", json.dumps(config)]
            rh(py, ws, *args, "--", py, "method/run.py", "--system", system, "--task", task, "--seed", str(seed), "--out", str(out), *extra)

        step("baselines", "in_progress")
        (ws / "experiments" / "PROTOCOL.md").write_text("# Protocol\n\nTasks cond10, cond1000; seeds 0-2; 400 steps; tolerance 1e-3 on the excess loss.\n")
        for task in ("cond10", "cond1000"):
            for seed in (0, 1, 2):
                run("baseline", "GD", "gd", "main", task, seed)
                run("baseline", "Adam", "adam", "main", task, seed)
        emit("log", "baselines: 12 runs logged", "baselines")
        step("baselines", "done")
        step("experiments", "in_progress")
        swarmed = False
        if ctx.swarm:
            swarmed = self._swarm(ctx, py, ws)
        if swarmed:                             # the method as it was before the swarm, on the same test seeds: the swarm's gain
            for task in ("cond10", "cond1000"):
                for seed in (0, 1, 2):
                    run("baseline", "Momentum (before the swarm)", "momentum", "main", task, seed, ("--beta", "0.9"))
        for task in ("cond10", "cond1000"):
            for seed in (0, 1, 2):
                run("method", "Momentum", "momentum", "main", task, seed, momentum_cfg)
        emit("log", "experiments: 6 runs logged", "experiments")
        step("experiments", "done")
        step("ablations", "in_progress")
        for beta in (0.5, 0.8, 0.9, 0.95):
            for seed in (0, 1, 2):
                run("ablation", "Momentum", "momentum", "sweep_beta", "cond1000", seed, ("--beta", str(beta)), {"beta": beta})
        step("ablations", "done", "momentum coefficient sweep")

        step("results", "in_progress")
        rh(py, ws, "table", "--group", "main", "--prec", "3")
        rh(py, ws, "fig", "bars", "--group", "main", "--metric", "steps_to_tol")
        rh(py, ws, "fig", "sweep", "--group", "sweep_beta", "--metric", "steps_to_tol", "--param", "beta", "--name", "sweep_beta")
        rh(py, ws, "compare", "--metric", "steps_to_tol", check=False)
        (ws / "results" / "RESULTS.md").write_text("# Results\n\nSee tables/main.md. Hypothesis verdicts are read from the generated table; "
                                                    "the demo backend does not interpret them.\n")
        rh(py, ws, "verdict", check=False)
        self._media(ws, py, swarmed)
        step("results", "done")
        step("improve", "done", "quick study: no improve loop")

        step("paper", "in_progress")
        S = ws / "paper" / "sections"
        tex = lambda s: re.sub(r"([&%$#_{}])", r"\\\1", s)
        (S / "title.tex").write_text(tex(ctx.brief["title"]) + "\n")
        (S / "abstract.tex").write_text(
            "This document was produced by the platform's demonstration backend, which uses no language model. It runs one fixed "
            "experiment, a comparison of gradient descent, heavy-ball momentum~\\cite{polyak1964some} and Adam~\\cite{kingma2014adam} "
            "on synthetic ill-conditioned least squares, to exercise the full pipeline: repository, runs, tables, figures, citation "
            "checks and this paper. It makes no research claim and does not address the seed it was started from.\n")
        (S / "keywords.tex").write_text("pipeline demonstration, gradient descent, momentum\n")
        (S / "introduction.tex").write_text(
            "First-order optimisers are the standard tools for fitting models~\\cite{ruder2016overview}. This demonstration compares "
            "three of them on a problem whose conditioning is controlled, so that every stage of the platform has real inputs.\n")
        (S / "related.tex").write_text(
            "Heavy-ball momentum was introduced by Polyak~\\cite{polyak1964some}. Adam~\\cite{kingma2014adam} adapts per-coordinate "
            "step sizes. Ruder~\\cite{ruder2016overview} surveys these methods.\n")
        (S / "method.tex").write_text(
            "We minimise $f(w)=\\frac{1}{2n}\\|Xw-y\\|^2$. Gradient descent and momentum use step $1/L$, with $L$ the largest "
            "eigenvalue of $X^\\top X/n$; momentum adds a velocity term with coefficient $\\beta$. Adam uses its default moments.\n")
        (S / "setup.tex").write_text(
            "Synthetic data with $n=200$ and $d=20$; column scales set the condition number to 10 or 1000. Each system runs 400 steps "
            "on three seeds. We report the excess loss after the last step and the number of steps to reach a fixed tolerance. "
            "All baselines are reimplemented in numpy.\n")
        # the setup facts the text states are declared, so the number gate can tell them from results
        for const, value, why in (("n_samples", "200", "rows of the synthetic design matrix"),
                                  ("cond_hard", "1000", "condition number of the harder task"),
                                  ("steps", "400", "gradient steps every run takes")):
            rh(py, ws, "const", "add", const, value, "--why", why)
        (S / "results.tex").write_text(
            "Table~\\ref{tab:main} and Fig.~\\ref{fig:main} report all systems on both tasks.\n"
            "The steps-to-tolerance metric is the step at which a run first reached the tolerance, or the step budget when it never "
            "did, so a value equal to the budget means the tolerance was not reached. On the harder task its mean is "
            "\\rhval{main/momentum/cond1000/steps_to_tol/mean:1} for momentum, \\rhval{main/gd/cond1000/steps_to_tol/mean:1} for "
            "gradient descent and \\rhval{main/adam/cond1000/steps_to_tol/mean:1} for Adam (recorded values, not typed).\n"
            "\\begin{table}[t]\\centering\\caption{Steps to tolerance and final excess loss (mean $\\pm$ std over seeds).}\\label{tab:main}\n"
            "\\resizebox{\\columnwidth}{!}{\\input{generated/main.tex}}\\end{table}\n"
            "\\begin{figure}[t]\\centering\\includegraphics[width=\\columnwidth]{bars_main_steps_to_tol.pdf}\n"
            "\\caption{Steps to tolerance per task.}\\label{fig:main}\\end{figure}\n")
        (S / "ablations.tex").write_text(
            "Fig.~\\ref{fig:sweep} shows the effect of the momentum coefficient on the harder task.\n"
            "\\begin{figure}[t]\\centering\\includegraphics[width=\\columnwidth]{sweep_beta.pdf}\n"
            "\\caption{Momentum coefficient sweep.}\\label{fig:sweep}\\end{figure}\n")
        if swarmed:
            (S / "ablations.tex").write_text((S / "ablations.tex").read_text() +
                "\\subsection{Exploration}\nBefore the main runs, a swarm of agents with different starting biases tuned the "
                "momentum configuration on validation seeds only (the test seeds were locked). Each change was scored by the "
                "platform and kept only when it improved the agent's own line. Fig.~\\ref{fig:swarm} shows every scored change; "
                "the main table compares the tuned configuration with the configuration before the swarm on the test seeds.\n"
                "\\begin{figure}[t]\\centering\\includegraphics[width=\\columnwidth]{swarm_progress.pdf}\n"
                "\\caption{Validation score of every change the swarm tried, by agent; filled markers were kept.}\\label{fig:swarm}\\end{figure}\n")
        (S / "limitations.tex").write_text(
            "This is a pipeline demonstration on a toy problem with three seeds. It supports no conclusion beyond the table above.\n")
        (S / "conclusion.tex").write_text("The pipeline ran end to end: runs were logged, tables and figures generated, and references verified.\n")
        b = rh(py, ws, "paper", "build", check=False, timeout=600)
        if b.returncode != 0:
            raise AgentError("paper build failed: " + blind.tail(b.stdout + b.stderr, 800))
        emit("log", "paper: PDF built", "paper")
        step("paper", "done", "paper/main.pdf")
        return {"status": "done", "summary": "Demo pipeline run: fixed optimiser comparison, tables, figures and paper generated."}


    def _swarm(self, ctx: RunContext, py: str, ws: Path) -> bool:
        """The research swarm on the momentum configuration (rh/swarm.py, rhweb/swarm.py): biased agents without a model,
        the real verifier on the validation seeds, then the champion is frozen into the study. False when it could not start."""
        from .. import swarm as swarm_view
        rounds = int(getattr(ctx, "swarm_rounds", 0) or 0) or 14
        n = max(1, min(5, int(getattr(ctx, "swarm_agents", 0) or 5)))
        biases = list(dict.fromkeys([*(ctx.swarm_biases or []), "mechanism", "theory", "contrarian", "borrow", "scale"]))[:n]
        r = rh(py, ws, "swarm", "init", "--metric", "steps_to_tol", "--task", "cond1000", "--seeds", "100,101",
               "--lock", "experiments/split.json", "--name", "Momentum", "--agents", str(n),
               "--biases", ",".join(biases), "--rounds", str(rounds),
               "--parallel", str(int(getattr(ctx, "swarm_parallel", 3) or 3)), "--follow", "2",
               "--", py, "method/run.py", "--system", "momentum", "--task", "cond1000", "--seed", "{seed}",
               "--config", "experiments/configs/momentum.json", "--out", "{out}", check=False)
        if r.returncode != 0:
            ctx.emit("log", "swarm: could not start: " + blind.tail(r.stdout + r.stderr, 300), "experiments")
            return False
        ctx.emit("log", f"swarm: {n} agents with different biases tune the method on the validation seeds", "experiments")
        broke = None
        try:
            swarm_view.Orchestrator(ws, swarm_view.MockAgents(), ctx.emit, ctx.cancel, call=lambda *a: rh(py, ws, *a, check=False),
                                    steering=ctx.steering, parallel=int(getattr(ctx, "swarm_parallel", 3) or 3), max_rounds=rounds,
                                    halt=getattr(ctx, "swarm_halt", None)).run()
        except Cancelled:
            raise
        except Exception as e:                  # the swarm broke: the study does not (the same rule as the model backend)
            if ctx.cancel.is_set():
                raise Cancelled("cancelled") from None
            broke = f"{type(e).__name__}: {str(e)[:200]}"
        rh(py, ws, "swarm", "abandon", check=False)
        f = rh(py, ws, "swarm", "freeze", check=False)
        if f.returncode != 0:
            why = broke or "it could not be frozen: " + blind.tail(f.stdout + f.stderr, 200)
            rh(py, ws, "swarm", "discard", why, check=False)
            ctx.emit("log", f"swarm: put aside ({why[:200]}); the study goes on without it", "experiments")
            return False
        from rh import swarm as engine
        st = engine.load(ProjectPathsLite(ws))
        for line in swarm_view.lines_for(st):
            ctx.emit("swarm", json.dumps(line, default=str), None)
        ctx.emit("log", f"swarm: frozen at {st['frozen']['champion']} (validation {st['frozen']['score']:.4g})", "experiments")
        return True

    def _media(self, ws: Path, py: str, swarmed: bool) -> None:
        """What a reader can look at besides the PDF (results/media/manifest.json): a recorded replay of the optimisers on a
        two-dimensional slice, a diagram of the argument, and the swarm's progress figure."""
        media = ws / "results" / "media"
        media.mkdir(parents=True, exist_ok=True)
        import numpy as np
        import math
        kappa = 30.0                            # a two-dimensional slice with its own condition number, so the replay is readable
        A, L = np.diag([1.0, kappa]), kappa
        def path(beta, lr, steps=70):
            w, v, out = np.array([-1.6, 0.9]), np.zeros(2), []
            for _ in range(steps):
                v = beta * v - lr * (A @ w)
                w = w + v
                out.append([round(float(w[0]), 4), round(float(w[1]), 4)])
            return out
        sk = math.sqrt(kappa)
        series = {"Gradient descent": path(0.0, 1 / L), "Momentum (beta 0.9)": path(0.9, 1 / L),
                  "Momentum, Polyak's optimal setting": path(((sk - 1) / (sk + 1)) ** 2, 4.0 / (math.sqrt(L) + 1.0) ** 2)}
        (media / "trajectories.json").write_text(json.dumps({
            "kind": "trajectory", "xlabel": "w1 (flat direction)", "ylabel": "w2 (stiff direction)", "bounds": [-1.8, 0.4, -1.0, 1.0],
            "contours": {"type": "quadratic", "a": 1.0, "b": kappa}, "series": [{"name": k, "points": v} for k, v in series.items()]}))
        (media / "argument.json").write_text(json.dumps({"kind": "diagram", "nodes": [
            {"id": "q", "label": "Ill-conditioned quadratic (condition number kappa)", "kind": "start"},
            {"id": "g", "label": "Gradient step: progress along the flat direction ~ 1/kappa per step"},
            {"id": "m", "label": "Heavy ball adds velocity: beta v - (lr) grad"},
            {"id": "t", "label": "Polyak: beta = ((sqrt(kappa)-1)/(sqrt(kappa)+1))^2, lr = 4/(sqrt(L)+sqrt(mu))^2"},
            {"id": "r", "label": "Rate ~ 1 - 1/sqrt(kappa): far fewer steps to tolerance", "kind": "end"},
            {"id": "x", "label": "Too large a step or restarts at the wrong time: oscillation, budget hit", "kind": "warn"}],
            "edges": [{"from": "q", "to": "g"}, {"from": "g", "to": "m", "label": "add memory"}, {"from": "m", "to": "t", "label": "tune"},
                      {"from": "t", "to": "r"}, {"from": "m", "to": "x", "label": "mistuned"}]}))
        items = [{"file": "trajectories.json", "kind": "trajectory", "title": "Replay: the optimisers on a two-dimensional slice",
                  "caption": "Each frame is one step, on a two-dimensional quadratic with condition number 30; the stiff direction is vertical."},
                 {"file": "argument.json", "kind": "diagram", "title": "Why momentum helps, and where it breaks",
                  "caption": "The argument of the paper as a flow."}]
        if swarmed:
            r = subprocess.run([py, "-c", SWARM_FIG, str(ws)], cwd=ws, capture_output=True, text=True, timeout=120,
                               env={**harness_env(), "MPLBACKEND": "Agg"})
            if r.returncode == 0:
                items.append({"file": "swarm_progress.png", "kind": "image", "title": "The swarm's search",
                              "caption": "Validation score of every change the swarm tried, by agent."})
        (media / "manifest.json").write_text(json.dumps({"items": items}, indent=2) + "\n")

    def revise(self, ctx: RunContext) -> dict:
        """No model, so the direction cannot be interpreted. What the demo does is small and real: one further
        logged run, one sentence in the paper that points at it, a rebuilt PDF, and a response letter that
        quotes the direction and says exactly that."""
        direction = revision_direction(ctx)
        report_meter(ctx, 0.0, final=True)
        n = int(ctx.revision.get("round") or 1)
        ws, py = ctx.workspace, ctx.python
        if ctx.cancel.is_set():
            raise Cancelled("cancelled")
        ctx.emit("log", "revision: the demo backend logs one further run and reports it", None)
        group = f"revision_r{n}"
        runs = ws / "results" / "runs.jsonl"
        seed = 3 + sum(1 for line in runs.read_text().splitlines() if f'"{group}"' in line) if runs.exists() else 3
        raw = ws / "results" / "raw"
        raw.mkdir(parents=True, exist_ok=True)
        out = raw / f"{group}_momentum_cond1000_s{seed}.json"
        rh(py, ws, "run", "--kind", "ablation", "--name", "Momentum", "--group", group, "--task", "cond1000", "--seed", str(seed),
           "--metrics-file", str(out), "--", py, "method/run.py", "--system", "momentum", "--task", "cond1000", "--seed", str(seed),
           "--out", str(out))
        note = ws / "paper" / "sections" / "limitations.tex"
        marker = f"revision\\_r{n}"
        if marker not in note.read_text():
            with note.open("a") as f:
                f.write(f"After review round {n}, one further run of momentum on the harder task was logged in the run registry "
                        f"(group {marker}): its steps-to-tolerance value is \\rhval{{{group}/momentum/cond1000/steps_to_tol/mean:1}} "
                        f"(a recorded value, not typed; the step budget when the tolerance is not reached). The table above is unchanged.\n")
        if ctx.cancel.is_set():
            raise Cancelled("cancelled")
        b = rh(py, ws, "paper", "build", check=False, timeout=600)
        if b.returncode != 0:
            raise AgentError("paper build failed: " + blind.tail(b.stdout + b.stderr, 800))
        (ws / "reviews").mkdir(exist_ok=True)
        quoted = "\n".join("> " + line for line in direction.splitlines())
        (ws / "reviews" / f"response_round{n}.md").write_text(
            f"# Response to the reviews of round {n}\n\n## What the direction asked for, and what was done\n\n{quoted}\n\n"
            f"- Done: the demo backend uses no language model and cannot interpret a direction. It logged one further run "
            f"(`rh run`, group `{group}`, system Momentum, task cond1000, seed {seed}) and added one sentence to the limitations "
            f"section that reports it.\n- New numbers: one, printed from the registry with "
            f"`\\rhval{{{group}/momentum/cond1000/steps_to_tol/mean:1}}`; the run's metrics are in results/runs.jsonl.\n\n"
            f"## Changes to the paper's claims\n\nnone\n\n## Not addressed\n\nEverything in the reviews: the demo backend does "
            f"not act on review text.\n")
        ctx.emit("log", "revision: PDF rebuilt, response letter written", None)
        return {"status": "done", "summary": "Demo revision: one further logged run, one sentence, response letter."}


# =============================================================================== the swarm's sessions
SWARM_SETUP = """

## This study runs as a swarm
Several agents will improve the method at the same time, each from a different bias, each change scored by the
platform on a validation split. Your part now is the groundwork they share: do **novelty** and **setup** (and
**baselines** if they are quick), then start the swarm and stop:
1. Make a validation split distinct from the test split (other seeds or a held-out part of the data) and write it into a
   file, e.g. `experiments/split.json`, together with the test split. The method must accept the split it runs on.
2. Put every knob of the method that the swarm may change under `method/` or `experiments/configs/`, and keep the
   EVALUATION apart from it: a script outside those folders (e.g. `experiments/evaluate.py`) loads the data, calls the
   method, computes the metric and writes `{{out}}`. The swarm's command runs that script, and you lock it together with
   the split (`--lock experiments/evaluate.py experiments/split.json ...`): the agents change the method, never how it is
   measured. The platform scores every round in a fresh copy of this commit with only the agent's files in scope.
3. Commit (`rh git commit -m "setup: method, configs and the splits"`), then start the swarm:
   `rh swarm init --metric <primary metric> --task <the task to score> --seeds <validation seeds> --lock <the files that
   define the test split> --agents 4 --biases {biases} --rounds {rounds} --parallel {parallel} -- <the command that runs
   the method on ONE validation seed, with {{seed}} and {{out}} in it>`
   It scores the current method as node n0; it must print the swarm table, not an error.
4. Do not run the main experiments or write the paper yet. End with
   `PIPELINE_RESULT: {{"status": "swarm_ready", "summary": "<what the swarm will improve>"}}`
"""

SWARM_AFTER = """

## The swarm has finished
The swarm improved the method on the validation split and was frozen: the champion's code is now in this study
(`rh swarm status`, `results/SWARM.md`, `results/swarm.json`; its rounds are rows of group `swarm` in the registry).
Continue from the first unfinished phase: the baselines (if not done) and the main experiments on the TEST split with
the champion, ablations, results, paper. Write the paper like a researcher who ran many experiments and reports the
few that matter: the champion on the test split, how it was found (the lineage in SWARM.md), the design space the
elites cover, and what did not work. A figure of the swarm's search made from the registry rows of group `swarm` is
welcome. Keep the main text to at most 8 pages. `rh check` holds the swarm to its freeze.
"""

SWARM_DISCARDED = """

## The swarm was put aside
The platform could not finish this study's swarm and put it aside (`results/swarm_discarded.json` keeps its record; its
rows of group `swarm` in the registry are validation rounds, not results). Continue from the first unfinished phase as a
single-agent study on the code in this folder: the baselines, the main experiments on the TEST split, results, paper.
Do not start a new swarm. You may say in the paper that a search was attempted and set aside; report no number from it.
"""


def swarm_view_ledger(ws: Path) -> dict:
    """What earlier attempts of this study's swarm spent (rhweb/swarm.py: LEDGER)."""
    from .. import swarm as swarm_view
    return swarm_view.read_ledger(ProjectPathsLite(ws))


def _asked(halt) -> bool:
    """The kill switch, read safely: one that cannot be read counts as switched off."""
    try:
        return bool(halt())
    except Exception:
        return True


_CLIMB = re.compile(r"<!--climb-->(.*?)<!--/climb-->", re.S)


def study_prompt(climb: bool = False) -> str:
    """The study agent's prompt. The validation hillclimb (`rh climb`, more rounds of model work and compute) is in it
    only when the owner chose that exploration level (rhweb/swarm.py: LEVELS); by default the study runs as before."""
    text = (PROMPTS / "quick_study.md").read_text()
    return _CLIMB.sub(lambda m: m.group(1) if climb else "", text)


class _MeterPool:
    """Model usage and compute of a swarm's parallel sessions, added up: each round reports its own running total, the
    study reports the sum on top of what came before (report_meter keeps the larger figure, so a sum is needed)."""

    def __init__(self, ctx: RunContext):
        self.ctx, self.base = ctx, float(ctx.meter.get("model_usd") or 0.0)
        self.rounds: dict[str, float] = {}
        self.usage: dict = {}
        self.prior = 0.0                        # what earlier attempts' swarm sessions used (the spend cap counts it)
        self.lock = threading.Lock()

    def emitter(self, node: str):
        def emit(kind: str, message: str, phase: str | None = None) -> None:
            if kind == "meter":
                try:
                    usd = float(json.loads(message)["model_usd"])
                except (ValueError, KeyError, TypeError):
                    return
                with self.lock:
                    self.rounds[node] = max(usd, self.rounds.get(node, 0.0))
                    total = self.base + sum(self.rounds.values())
                report_meter(self.ctx, total)
            elif kind == "error":
                self.ctx.emit("log", f"Swarm {node}: {str(message)[:300]}", phase)
            # what a round's agent says and runs is its own: the study's activity log shows the swarm's results instead
        return emit

    def done(self, node: str, sub: RunContext) -> None:
        self.add(sub.usage or {})

    def add(self, used: dict) -> None:
        with self.lock:
            self.usage = _add_usage(self.usage, used)

    def swarm_usd(self) -> float:
        """What the swarm's own sessions used so far, at list price (the spend cap reads it)."""
        with self.lock:
            return sum(self.rounds.values())

    def final(self) -> None:
        with self.lock:
            total = self.base + sum(self.rounds.values())
        report_meter(self.ctx, total, final=True)


def _add_usage(a: dict, b: dict) -> dict:
    out = dict(a or {})
    for k in ("cpu_seconds", "oom_kills"):
        if isinstance((b or {}).get(k), (int, float)):
            out[k] = (out.get(k) or 0) + b[k]
    if isinstance((b or {}).get("peak_memory_mb"), (int, float)):
        out["peak_memory_mb"] = max(out.get("peak_memory_mb") or 0, b["peak_memory_mb"])
    return out


# =============================================================================== claude
class ClaudeBackend:
    """Headless Claude Code. `--safe-mode` keeps this machine's personal CLAUDE.md, skills, hooks and
    MCP servers out of the research agent; permission prompts are auto-denied, so the allow-list
    below is the whole capability set."""
    name = "claude"
    uses_credential = True                      # its agent runs git: a run's own GitHub login is of use to it (rhweb/agent/gitcred.py)
    RUN_TOOLS = "Bash,Read,Write,Edit,Glob,Grep,WebSearch,WebFetch"

    def __init__(self, bin_path: str = "claude", model: str = "opus", fast_model: str = "sonnet", brand: str = "the platform"):
        self.bin, self.model_name, self.fast_model, self.brand = bin_path, model, fast_model, brand
        self.model = f"Claude ({model}) via Claude Code"
        self.settings = None                    # set by make_backend: the per-run limits (rhweb/agent/limits.py)

    # ---- short structured calls
    def _short(self, claude_call, openai_prompt: str | None = None):
        """One short call on the tier in use (rhweb/agent/fallback.py): on a usage limit, a lost login or a refused key
        the host moves to the next tier and the call is made again there at once, so the person waiting sees no gap.
        `claude_call(auth)` makes it with the Claude CLI; on the OpenAI tier `openai_prompt` goes to the chat API."""
        sw = fallback.SWITCH
        for _ in range(len(fallback.TIERS) + 1):
            auth = sw.mode()
            if auth == fallback.WAITING:
                break
            started = time.time()
            try:
                if auth == fallback.OPENAI:
                    if openai_prompt is None:
                        break
                    return fallback.openai_chat(openai_prompt)
                out = claude_call(auth)
                sw.ok(auth, started)
                return out
            except LimitHit as hit:             # the next tier, or the one the host is on now (a late refusal moves nothing)
                sw.limit_hit(auth, hit.kind, hit.detail, hit.resets_at)
            except RuntimeError as e:
                if isinstance(e, (AgentError, ModelUnavailable)):
                    raise
                raise AgentError(str(e)) from None
        raise ModelUnavailable("no model is available right now (the subscription's usage limit is reached and no fallback key "
                               "can take the call); the work waits")

    def _claude_json(self, r_code: int, stdout: str, stderr: str, auth: str, what: str = "claude") -> dict:
        return claude_reply(r_code, stdout, stderr, auth, what, self.fast_model)

    def _ask(self, prompt: str, timeout: int = 240) -> dict:
        def call(auth: str) -> dict:
            cmd = [self.bin, *_prompt_args(prompt), "--model", self.fast_model, "--output-format", "json", "--safe-mode",
                   "--permission-prompts", "none", "--disallowedTools", "Bash,Write,Edit,WebFetch,WebSearch,Agent", "--no-session-persistence"]
            try:
                # no study's folder at all (macOS: a profile with none; the container: a user of its own, with no directory)
                r = subprocess.run(guarded(cmd, []), capture_output=True, text=True, timeout=timeout, cwd="/tmp",
                                   env=_claude_env(model=True, auth=auth), **_prompt_input(prompt))
            except subprocess.TimeoutExpired as e:
                raise AgentError("the model took too long to answer") from e
            out = self._claude_json(r.returncode, r.stdout, r.stderr, auth)
            if out.get("is_error"):
                raise AgentError(str(out.get("result"))[:300])
            return _json_from(str(out.get("result") or ""))
        got = self._short(call, prompt)
        return got if isinstance(got, dict) else _json_from(str(got))

    def clarify(self, seed: str, classes: tuple | None = None) -> dict:
        """The questions, for the study classes that are open (rhweb/compute.py; the default: a CPU study on a Mac)."""
        classes = tuple(classes or compute.DEFAULT_CLASSES)
        prompt = (PROMPTS / "clarify.md").read_text().format(brand=self.brand, seed=seed.strip()[:4000], compute=compute.prompt_note(classes),
                                                             registry=knowledge.context_for(seed, cpu_only="gpu" not in classes)[:9000])
        return normalize_questions(self._ask(prompt))

    def chat(self, workspace: Path | None, info: dict, history: list[dict], message: str, timeout: int = 240) -> str:
        """Answer the owner's question about a study. Read-only: the model gets Read/Glob/Grep in the study's
        directory, no shell and no way to write, and runs behind the signal guard like every model call."""
        prompt = (PROMPTS / "chat.md").read_text()
        past = "\n".join(f"{'Owner' if m['role'] == 'user' else 'Assistant'}: {m['text'][:1500]}" for m in history[-12:]) or "(nothing yet)"
        for k, v in {"brand": self.brand, "status": str(info.get("status", "")), "title": str(info.get("title") or "(untitled)"),
                     "seed": str(info.get("seed", ""))[:2000], "history": past, "message": message[:2000]}.items():
            prompt = prompt.replace("{{" + k + "}}", v)
        cmd = [self.bin, *_prompt_args(prompt), "--model", self.fast_model, "--output-format", "json", "--safe-mode", "--permission-prompts", "none",
               "--allowedTools", "Read,Glob,Grep", "--disallowedTools", "Bash,Write,Edit,WebFetch,WebSearch,Agent", "--no-session-persistence"]
        cwd = str(workspace) if workspace and Path(workspace).is_dir() else "/tmp"
        study = [cwd] if cwd != "/tmp" else []

        def call(auth: str) -> str:
            # macOS: this study's folder, to read; no other study's, and nothing to write. The container: the study's own
            # user, the only one that can read its files (the model has no tool that writes: see the command above)
            proc = subprocess.Popen(guarded(cmd, study if jail.enabled() else [], read=study),
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=cwd, env=_claude_env(model=True, auth=auth),
                                    stdin=subprocess.PIPE if prompt_on_stdin() else subprocess.DEVNULL, start_new_session=True)
            try:
                out, err = proc.communicate(prompt if prompt_on_stdin() else None, timeout=timeout)
            except subprocess.TimeoutExpired as e:
                stop_tree(proc.pid)
                proc.communicate()
                raise AgentError("the assistant took too long to answer") from e
            try:
                reply = self._claude_json(proc.returncode, out, err, auth, "the assistant")
            except AgentError as e:
                if proc.returncode != 0:
                    raise AgentError(f"the assistant could not answer: {blind.tail(err or out, 300)}") from None
                raise AgentError("the assistant returned an unreadable answer") from e
            if reply.get("is_error"):
                raise AgentError(str(reply.get("result"))[:300])
            return str(reply.get("result") or "").strip()[:6000]
        # the OpenAI tier has no file access: it answers from the conversation alone
        return str(self._short(call, prompt + "\n\n(You cannot open the study's files in this answer: say so if the question needs them.)")).strip()[:6000]

    def brief(self, seed: str, answers: dict, questions: dict | None = None, classes: tuple | None = None) -> dict:
        classes = tuple(classes or compute.DEFAULT_CLASSES)
        qa = []
        for q in (questions or {}).get("questions", []):
            qa.append(f"Q: {q['question']}\nA: {str(answers.get(q['id'], '(no answer)'))[:600]}")
        if answers.get("notes"):
            qa.append(f"Extra notes from the researcher: {str(answers['notes'])[:1500]}")
        prompt = (PROMPTS / "brief.md").read_text().format(brand=self.brand, seed=seed.strip()[:4000], answers="\n\n".join(qa) or "(none)",
                                                           registry=knowledge.context_for(seed, cpu_only="gpu" not in classes)[:9000],
                                                           max_total_minutes=45, compute=compute.brief_note(classes))
        return normalize_brief(self._ask(prompt, timeout=300), seed)

    # ---- the research run
    def run_command(self, prompt: str, own=None, *, read=None) -> list[str]:
        """The agent process, always behind the guard (see `guarded`). `own`: the study's directory; `read`: what it
        may read besides (macOS: see `sandbox_profile`)."""
        return guarded([self.bin, *_prompt_args(prompt), "--model", self.model_name, "--output-format", "stream-json", "--verbose", "--safe-mode",
                        "--permission-mode", "acceptEdits", "--permission-prompts", "none", "--allowedTools", self.RUN_TOOLS,
                        "--disallowedTools", "Agent", "--no-session-persistence"], own, read=read)

    def run(self, ctx: RunContext) -> dict:
        if getattr(ctx, "swarm", False):
            return self._swarm_study(ctx)
        return self._on_a_tier(ctx, self._run_prompt)

    # ---- the study as a swarm (rh/swarm.py, rhweb/swarm.py)
    def _swarm_study(self, ctx: RunContext) -> dict:
        """Three stages. A: one agent does the literature and the setup and starts the swarm (`rh swarm init`). B: the
        swarm's rounds, each a short session of its own in its agent's worktree, a few at once, every change scored by
        the platform. C: one agent, on the frozen champion, runs the main experiments on the test split and writes the
        paper from the swarm's record. A resume picks up at the stage the study had reached.

        The swarm is an extra on top of the study, never a way for it to fail: a swarm that cannot be set up, breaks
        part way or cannot be frozen is put aside (`rh swarm discard`, its record kept) and the study goes on as a
        single-agent study. The platform's limits hold whatever the stage agent wrote into results/swarm.json: the
        round budget, the spend cap and the kill switch (rhweb/swarm.py: Orchestrator)."""
        from rh import swarm as engine

        from .. import swarm as swarm_view
        pp = ProjectPathsLite(ctx.workspace)
        if (pp.results / "swarm_discarded.json").exists():      # put aside on an earlier attempt: the single-agent study
            return self._on_a_tier(ctx, self._run_prompt)
        try:
            st = engine.load(pp)
        except SystemExit:
            st = None
            self._swarm_rh(ctx, "swarm", "discard", "the swarm's state file could not be read")
            return self._single_after_swarm(ctx, "its state file could not be read")
        used: dict = {}
        halt = getattr(ctx, "swarm_halt", None)
        if not (st and st.get("frozen")):
            if not st:
                if halt is not None and _asked(halt):      # switched off before it began: the study runs as one agent
                    ctx.emit("log", "Swarms are switched off on this site just now; the study runs with a single agent", None)
                    return self._on_a_tier(ctx, self._run_prompt)
                n = max(1, int(getattr(ctx, "swarm_agents", 0) or 4))
                pool_keys = [b for b in (ctx.swarm_biases or []) if b] + [b["key"] for b in engine.BIASES]
                biases = list(dict.fromkeys(pool_keys))[:n]
                # Setup runs model commands (including the initial verifier), so it needs the same
                # live switch as rounds. Its local cancellation must not cancel the fallback study.
                import dataclasses
                setup_stop, setup_done = threading.Event(), threading.Event()
                setup_halted = threading.Event()
                setup = dataclasses.replace(ctx, cancel=setup_stop, usage={})

                def watch_setup():
                    while not setup_done.is_set():
                        if ctx.cancel.is_set():
                            setup_stop.set()
                            return
                        if halt is not None and _asked(halt):
                            setup_halted.set()
                            setup_stop.set()
                            return
                        setup_done.wait(0.2)

                watcher = threading.Thread(target=watch_setup, daemon=True, name="swarm-setup")
                watcher.start()
                setup_failed = None
                try:
                    self._on_a_tier(setup, lambda c: self._run_prompt(c) + SWARM_SETUP.format(
                        rounds=int(ctx.swarm_rounds or 12), parallel=int(ctx.swarm_parallel or 3), biases=",".join(biases)))
                except Cancelled:
                    if ctx.cancel.is_set() or not setup_halted.is_set():
                        raise
                except (ModelUnavailable, LimitHit):
                    raise                       # pause/retry semantics belong to the study runner
                except AgentError as exc:
                    setup_failed = f"setup failed: {str(exc)[:200]}"
                finally:
                    setup_done.set()
                    watcher.join()
                    ctx.usage = _add_usage(dict(setup.usage or {}), dict(ctx.usage or {}))
                if ctx.cancel.is_set():
                    raise Cancelled("cancelled")
                if setup_failed:
                    self._swarm_rh(ctx, "swarm", "discard", setup_failed)
                    return self._single_after_swarm(ctx, setup_failed)
                if setup_halted.is_set() or (halt is not None and _asked(halt)):
                    self._swarm_rh(ctx, "swarm", "discard", "swarms were switched off during setup")
                    return self._single_after_swarm(ctx, "swarms were switched off during setup")
                used = dict(ctx.usage or {})
                try:
                    st = engine.load(pp)
                except SystemExit:
                    st = None
                if not st:                      # the agent could not set one up: the study goes on with one agent, as before
                    self._swarm_rh(ctx, "swarm", "discard", "the swarm could not be set up")
                    return self._single_after_swarm(ctx, "the swarm could not be set up")
            pool = _MeterPool(ctx)
            pool.prior = float(swarm_view_ledger(ctx.workspace).get("usd", 0.0) or 0.0)    # earlier attempts' swarm spend
            broke = None
            try:
                try:
                    swarm_view.Orchestrator(ctx.workspace, lambda job: self._swarm_round(ctx, job, pool), ctx.emit, ctx.cancel,
                                            call=lambda *a: self._swarm_rh(ctx, *a, pool=pool, halt=halt), steering=ctx.steering,
                                            parallel=int(ctx.swarm_parallel or 3), max_rounds=int(ctx.swarm_rounds or 12), halt=halt,
                                            spent=pool.swarm_usd, max_usd=float(getattr(ctx, "swarm_max_usd", 0) or 0)).run()
                except (Cancelled, ModelUnavailable, LimitHit):
                    raise
                except Exception as e:          # the swarm broke: the study does not
                    if ctx.cancel.is_set():
                        raise Cancelled("cancelled") from None
                    logging.getLogger("rhweb.agent").exception("study %s: the swarm broke", ctx.project_id)
                    broke = f"{type(e).__name__}: {str(e)[:200]}"
                self._swarm_rh(ctx, "swarm", "abandon", pool=pool)
                r = self._swarm_rh(ctx, "swarm", "freeze", pool=pool)
            finally:                            # whatever ends the swarm, every session and verifier run it made is charged
                pool.final()
                ctx.usage = _add_usage(dict(used), pool.usage)      # stage A (`used`, a copy of ctx.usage then) once, plus the swarm
                used = {}
            if r.returncode != 0:               # nothing scored, a moved test split, a broken state: put aside, go on alone
                why = broke or ("it could not be frozen: " + blind.tail(r.stdout + r.stderr, 200))
                self._swarm_rh(ctx, "swarm", "discard", why)
                return self._single_after_swarm(ctx, why)
            if broke:
                ctx.emit("log", f"The swarm stopped early ({broke}); the study goes on with the best result it had", None)
            st = engine.load(pp)
            for line in swarm_view.lines_for(st):
                ctx.emit("swarm", json.dumps(line, default=str), None)
            used = dict(ctx.usage or {})
        ctx.resume, ctx.note = True, ""
        out = self._on_a_tier(ctx, lambda c: self._run_prompt(c) + SWARM_AFTER)
        ctx.usage = _add_usage(dict(ctx.usage or {}), used)       # every session of the study is charged
        return out

    def _single_after_swarm(self, ctx: RunContext, why: str) -> dict:
        """The study after its swarm was put aside: one agent, from where the study is, told what happened."""
        ctx.emit("log", f"The swarm was put aside ({why[:200]}); the study continues with a single agent", None)
        used = dict(ctx.usage or {})
        ctx.resume, ctx.note = True, ""
        out = self._on_a_tier(ctx, lambda c: self._run_prompt(c) + SWARM_DISCARDED)
        ctx.usage = _add_usage(dict(ctx.usage or {}), used)
        return out

    def _swarm_rh(self, ctx: RunContext, *args: str, pool: "_MeterPool | None" = None, halt=None) -> subprocess.CompletedProcess:
        """`rh swarm ...` for the platform, with the study's own Python and the `rh` shim on the path. The engine is the
        platform's code; what it runs that a model wrote (the verifier on an agent's files) it runs in a fresh scoring
        tree behind the guard named in RH_SWARM_VERIFY_GUARD, which lets that command write only there. Its CPU is metered
        and charged with the study (`pool`)."""
        from rh import swarm as engine
        shim_dir = ctx.workspace.parent.parent.parent / "bin"
        ensure_rh_shim(shim_dir, ctx.python)
        threads = str(max(1, int(getattr(self.settings, "run_threads", 2) or 2)))
        extra = {}
        if not jail.enabled():          # macOS: a sandbox of its own around each verifier run (no nesting: the engine runs bare)
            try:                        # a link a stage agent put at .swarm or .swarm/_score is removed, never granted
                root = engine.safe_scoring_root(ProjectPathsLite(ctx.workspace))
            except (SystemExit, OSError) as e:
                return subprocess.CompletedProcess(list(args), 2, "", f"the scoring folder is not sound: {e}")
            # the study's dataset, read only, and only a real folder of the study: a link named data/ (an agent can make one)
            # must never widen what a verifier may read
            d = ctx.workspace / "data"
            data = [d] if (d.is_dir() and not d.is_symlink() and d.resolve().parent == ctx.workspace.resolve()) else []
            extra["RH_SWARM_VERIFY_GUARD"] = json.dumps(guard_for([root], read=[shim_dir, *_interpreter_home(ctx.python), *data]))
        env = _claude_env(harness_env({**ctx.env, **extra, "RH_PROJECT": str(ctx.workspace), "OMP_NUM_THREADS": threads,
                                       "MKL_NUM_THREADS": threads, "PATH": f"{shim_dir}:{Path(ctx.python).parent}:{os.environ.get('PATH', '')}"}))
        cmd = jail_for(ctx.workspace) + [ctx.python, "-P", "-s", "-m", "rh.cli", *args]
        proc = subprocess.Popen(cmd, cwd=ctx.workspace, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                start_new_session=True)
        meter = usage.Meter(proc.pid, ctx.workspace)
        limit = 3600.0
        stoppable = args[:2] == ("swarm", "finish")
        if stoppable:      # every validation seed may take its whole run time limit
            st = engine.load(ProjectPathsLite(ctx.workspace)) or {}
            try:
                per = float(st.get("run_timeout_s") or engine.RUN_TIMEOUT_S)
                seeds = len(st.get("seeds") or [0])
            except (TypeError, ValueError):
                per, seeds = float(engine.RUN_TIMEOUT_S), 3
            limit = min(4 * 3600.0, max(1, seeds) * max(1.0, per) + 600)
        started, out, err, code = time.time(), "", "", None
        try:                            # a Stop, credits running out, a lost lease or the kill switch end a scoring run at once
            while code is None:
                try:
                    out, err = proc.communicate(timeout=1.0)
                    code = proc.returncode
                except subprocess.TimeoutExpired:
                    # only a verifier run is cut short; the engine's own bookkeeping (plan, abandon, freeze) finishes
                    halted = stoppable and (ctx.cancel.is_set() or (halt is not None and _asked(halt)))
                    if halted or time.time() - started > limit:
                        stop_tree(proc.pid)
                        out, err = proc.communicate()
                        why = "stopped" if halted else "timed out"
                        code, err = (124 if why == "timed out" else 130), (err or "") + " " + why
        finally:
            used = meter.stop()
            if pool is not None and used:
                pool.add(used)
        return subprocess.CompletedProcess(cmd, code, out or "", err or "")

    def _swarm_round(self, ctx: RunContext, job: dict, pool: "_MeterPool") -> dict:
        import dataclasses

        from rh import swarm as engine
        st = engine.load(ProjectPathsLite(ctx.workspace))
        a, best = engine.agent(st, job["agent"]), engine.best_node(st)
        a = {**a, "bias": job.get("bias") or engine.bias_for(ProjectPathsLite(ctx.workspace), a)}     # with the owner's words
        fmt = lambda x: "n/a" if x is None else f"{x:.6g}"      # noqa: E731
        mine = [n for n in st["nodes"] if n.get("agent") == a["id"] and n.get("state") == "done"][-6:]
        pp = ProjectPathsLite(ctx.workspace)
        history = "\n".join(f"- {n['id']}: {fmt(n.get('score'))} {'kept' if n.get('kept') else 'reverted'}: {engine.change_text(pp, n)[:200]}"
                            for n in mine) or "- (none yet: this is your first round)"
        top = sorted((n for n in st["nodes"] if n.get("kept") and n.get("score") is not None and n["round"] > 0),
                     key=lambda n: n["score"], reverse=st["higher_is_better"])[:5]
        leaders = "\n".join(f"- {n['id']} ({n['agent']}, {n.get('bias')}): {fmt(n['score'])}: {n.get('change', '')[:200]}" for n in top) or "- (none yet)"
        prompt = (PROMPTS / "swarm_round.md").read_text().format(
            agent=a["id"], brand=ctx.brand, bias_label=a["bias"].get("label", a["bias"]["key"]), bias_prompt=a["bias"].get("prompt", ""),
            metric=st["metric"], direction="higher" if st["higher_is_better"] else "lower", task=st["task"], seeds=st["seeds"],
            command=" ".join(st["command"]), head_score=fmt(a.get("head_score")), best_score=fmt(best["score"] if best else None),
            best_node=best["id"] if best else "-", history=history, leaders=leaders, scope=", ".join(st["scope"]))
        stop = threading.Event()             # the round's own switch: the study's Stop, or the round's time limit
        limit = float(os.environ.get("RH_SWARM_ROUND_MINUTES") or 20) * 60
        started = time.time()

        halt = getattr(ctx, "swarm_halt", None)
        cap = float(getattr(ctx, "swarm_max_usd", 0) or 0)
        def over_cap() -> bool:                 # the spend cap stops the sessions going too, not only new rounds
            return bool(cap) and pool.prior + pool.swarm_usd() >= cap

        def watch():
            while not stop.is_set():
                if ctx.cancel.is_set() or time.time() - started > limit or (halt is not None and _asked(halt)) or over_cap():
                    stop.set()
                    return
                time.sleep(1)
        threading.Thread(target=watch, daemon=True, name=f"round-{job['node']}").start()
        sub = dataclasses.replace(ctx, project_id=f"{ctx.project_id}-{job['node']}", meter={}, usage={}, resume=False, note="",
                                  credential=None, emit=pool.emitter(job["node"]), cancel=stop,
                                  transcript=(ctx.transcript or ctx.workspace.parent / f".{ctx.workspace.name}.agent.jsonl").with_name(
                                      f"{ctx.project_id}.{job['node']}.agent.jsonl"))
        try:
            out = self._on_a_tier(sub, lambda c: prompt, round_dir=Path(job["worktree"]))
        except Cancelled:
            if ctx.cancel.is_set():
                raise
            out = {"summary": "the round ran out of time", "text": ""}     # the verifier scores what the agent left
        finally:
            stop.set()
            pool.done(job["node"], sub)
        m = re.search(r"SWARM_CHANGE:\s*(\{.*\})", str(out.get("text") or ""))
        got = {}
        if m:
            try:
                got = json.loads(m.group(1))
            except ValueError:
                got = {}
        return {"change": blind.scrub_prose(str(got.get("change") or out.get("summary") or "a change without a description"))[:400],
                "family": str(got.get("family") or "")[:24] or None}

    def revise(self, ctx: RunContext) -> dict:
        """The revision after a review round: the same guarded agent in the same workspace, with the reviews and
        the direction a person wrote, told to carry out that direction and nothing else (prompts/rebuttal_author.md).
        `build_author_prompt` refuses an empty direction, so there is no revision the agent directs itself."""
        return self._on_a_tier(ctx, self._revise_prompt)

    def _on_a_tier(self, ctx: RunContext, make_prompt, round_dir: Path | None = None) -> dict:
        """A study or revision on the tier in use. When the subscription's limit cuts it off, it continues at once on
        the Anthropic key from its last finished stage (a resume in the same folder); with no Claude tier left it raises
        ModelUnavailable and the work waits."""
        sw = fallback.SWITCH
        for _ in range(len(fallback.CLAUDE_TIERS) + 1):
            auth, started = sw.claude_mode(), time.time()
            try:
                out = self._agent(ctx, make_prompt(ctx), auth, round_dir=round_dir)
                sw.ok(auth, started)
                return out
            except LimitHit as hit:
                sw.limit_hit(auth, hit.kind, hit.detail, hit.resets_at)
                if ctx.cancel.is_set():
                    raise Cancelled("cancelled") from None
                logging.getLogger("rhweb.agent").warning("study %s: %s on %s; continuing on the next tier", ctx.project_id, hit.kind, auth)
                ctx.resume, ctx.note = True, ""
        raise ModelUnavailable("no Claude login is available right now; the study waits")

    def _run_prompt(self, ctx: RunContext) -> str:
        prompt = study_prompt(bool(getattr(ctx, "climb", False))).format(brand=ctx.brand, python=ctx.python, max_run_minutes=10,
                                                                          max_total_minutes=45)
        if ctx.resume:
            prompt += ("\n\nThis run was interrupted earlier. Read `rh status`, `git log --oneline | head -20` and the files already "
                       "here, then continue from the first unfinished phase. Do not redo finished work.")
            if ctx.note:
                prompt += ("\n\nThe previous attempt ended with this result from the platform, which you must resolve before "
                           f"finishing:\n{ctx.note[:1500]}")
        return prompt

    def _revise_prompt(self, ctx: RunContext) -> str:
        rev = ctx.revision or {}
        prompt = rv.build_author_prompt(revision_direction(ctx), rev.get("reviews") or [], rev.get("meta_review"), rev.get("decision"),
                                        round=int(rev.get("round") or 1), venue=ctx.brand, python=ctx.python)
        if ctx.resume:
            prompt += ("\n\nThis revision was interrupted earlier. Read `git log --oneline | head -20`, `git status` and the response "
                       "letter if it exists, then continue with the items of the direction that are not done. Do not redo finished work.")
        return prompt

    def _agent(self, ctx: RunContext, prompt: str, auth: str = fallback.SUBSCRIPTION, round_dir: Path | None = None) -> dict:
        """Run the headless agent on `prompt` in the workspace, behind the signal guard, until it ends or is
        cancelled (there is no time limit). `auth`: the tier it runs on (rhweb/agent/fallback.py); LimitHit when that tier
        refused it part way."""
        shim_dir = ctx.workspace.parent.parent.parent / "bin"
        ensure_rh_shim(shim_dir, ctx.python)
        # its own workspace to write; the shim folder to read; no other study's workspace, review copy or transcript
        cred = ctx.credential
        if cred is not None:
            prompt += ("\n\nThis run is signed in to GitHub as the study's owner, for this study's repository only "
                       f"({cred.repo}): `git push {cred.url} HEAD:main` works here. Push only this study's own commits, and only there. "
                       "The platform also mirrors the workspace after every stage, and its copy is the one that counts.")
        threads = str(max(1, int(getattr(self.settings, "run_threads", 2) or 2)))        # what a numeric library may use in one run
        # a swarm round (rh/swarm.py) works in its agent's worktree only; the rest of the study it may read
        own = [round_dir] if round_dir is not None else [ctx.workspace]
        cmd = self.run_command(prompt, own,
                               read=[shim_dir, *_interpreter_home(ctx.python), *([cred.dir] if cred is not None else []),
                                     *([ctx.workspace] if round_dir is not None else [])])
        env = _claude_env(harness_env({**ctx.env, **(cred.env() if cred is not None else {}), "RH_PROJECT": str(ctx.workspace), "OMP_NUM_THREADS": threads, "MKL_NUM_THREADS": threads,
                                       "OPENBLAS_NUM_THREADS": threads, "VECLIB_MAXIMUM_THREADS": threads,
                                       "PATH": f"{shim_dir}:{Path(ctx.python).parent}:{os.environ.get('PATH', '')}"}), model=True, auth=auth)
        # The transcript holds every tool result and host path the agent saw. It stays out of the
        # workspace so it can never be committed, pushed or packed into the public source snapshot.
        log = ctx.transcript or ctx.workspace.parent / f".{ctx.workspace.name}.agent.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        pidfile = log.with_suffix(".pid")
        reap_previous(pidfile)                  # a server that died hard leaves its agent running: never two in one workspace
        # the run's whole process tree under kernel limits, where the machine offers them (rhweb/agent/limits.py). The
        # control group goes around everything else: its first process joins the group and then becomes the guard (in the
        # container the jail's launcher, which is root), so the launcher, the study's user and all it starts are inside.
        try:
            cage = limits.open_cage(self.settings, ctx.project_id) if self.settings is not None else None
        except limits.LimitsUnavailable as e:
            raise AgentError(str(e))
        try:
            proc = subprocess.Popen(cage.wrap(cmd) if cage else cmd, cwd=round_dir or ctx.workspace, env=env, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, bufsize=1,
                                    stdin=subprocess.PIPE if prompt_on_stdin() else None, start_new_session=True)
        except BaseException:
            if cage:
                cage.close()
            raise
        final_text, seen_phase = "", {}
        seen = {"auth": auth, "limit": None, "usage": {}, "result": None}      # what `_handle` saw of the tier and its cost
        before = float(ctx.meter.get("model_usd") or 0)    # earlier sessions of this attempt (a tier switch resumes it)
        meter = usage.Meter(proc.pid, ctx.workspace)        # what the run's processes take, sampled (rhweb/agent/usage.py)
        try:
            pidfile.write_text(f"{proc.pid} {_started_at(proc.pid)}\n")
            if proc.stdin is not None:          # the container: the prompt is the process's input, not an argument others could list
                threading.Thread(target=_feed, args=(proc, prompt), daemon=True).start()
            killer = threading.Thread(target=_watchdog, args=(proc, ctx), daemon=True)
            killer.start()
            with log.open("a") as lf:
                for line in proc.stdout:  # type: ignore[union-attr]
                    lf.write(line)
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    final_text = self._handle(ev, ctx, final_text, seen)
                    _phase_events(ctx, seen_phase)
                    if ev.get("type") in ("assistant", "result"):
                        report_meter(ctx, before + session_usd(seen, self.model_name, ev))
        except BaseException:
            stop_tree(proc.pid)                 # whatever went wrong on our side, the agent does not run on unwatched
            raise
        finally:
            proc.wait()
            _count_run(seen, self.model_name)
            try:                                # the charge's last figure; never the reason the clean-up stops half way
                report_meter(ctx, before + session_usd(seen, self.model_name), final=True)
            except Exception:
                logging.getLogger("rhweb.agent").exception("could not record the run's model usage")
            sampled = meter.stop()
            stop_group(proc.pid)                # background jobs the agent left running must not write during the checks
            used = cage.close() if cage else {}     # and whatever left the process group is killed with the control group
            used = {**sampled, **used}          # the kernel's own count, where there is one, over the samples
            ctx.usage = {**used, "model_usd": float(ctx.meter.get("model_usd") or 0.0)}     # what the run is charged for (rhweb/billing.py)
            if used:
                try:
                    ctx.emit("log", "Resources this run used: " + ", ".join(
                        x for x in (f"{used['cpu_seconds'] / 60:.1f} CPU-minutes" if "cpu_seconds" in used else "",
                                    f"peak memory {used['peak_memory_mb']} MB" if "peak_memory_mb" in used else "",
                                    f"the memory limit stopped {used['oom_kills']} process(es)" if used.get("oom_kills") else "") if x))
                except Exception:               # a note in the log; never the reason a run's clean-up stops half way
                    logging.getLogger("rhweb.agent").exception("could not record the run's resource use")
            try:                                # only this run's own record: a newer server may have written its agent's
                if pidfile.read_text().split()[0] == str(proc.pid):
                    pidfile.unlink()
            except (OSError, IndexError):
                pass
        if ctx.cancel.is_set():
            raise Cancelled("cancelled")
        _phase_events(ctx, seen_phase)
        res = seen.get("result")
        if seen["limit"] and not (isinstance(res, dict) and not res.get("is_error") and proc.returncode == 0):
            raise LimitHit(*seen["limit"])      # the tier refused the agent part way: the caller moves on and resumes
        m = re.search(r"PIPELINE_RESULT:\s*(\{.*\})", final_text)
        result = {"status": "done", "summary": ""}
        if m:
            try:
                result = json.loads(m.group(1))
            except ValueError:
                pass
        if proc.returncode != 0 and not m:
            raise AgentError(f"the run stopped with code {proc.returncode}")
        if result.get("status") == "blocked" and round_dir is None:
            raise AgentError("the run reported it was blocked: " + blind.scrub_prose(str(result.get("summary", "")))[:500])
        if round_dir is not None:
            result["text"] = final_text[-3000:]     # a swarm round's last words carry its SWARM_CHANGE line
        return result

    @staticmethod
    def _handle(ev: dict, ctx: RunContext, final_text: str, seen: dict | None = None) -> str:
        t = ev.get("type")
        seen = seen if seen is not None else {"auth": fallback.SUBSCRIPTION, "limit": None, "usage": {}, "result": None}
        if t == "rate_limit_event":             # the plan's meter (subscription only); `rejected`: its limit is reached
            info = ev.get("rate_limit_info") or {}
            if seen["auth"] == fallback.SUBSCRIPTION and fallback.SWITCH.enabled():
                fallback.SWITCH.meter(info)
                if fallback.refused(info) and not seen["limit"]:
                    seen["limit"] = ("limit", "rate limit event: rejected", info.get("resetsAt"))
            return final_text
        if t == "assistant":
            msg = ev.get("message") or {}
            if isinstance(msg.get("usage"), dict) and msg.get("id"):
                seen["usage"][str(msg["id"])] = (str(msg.get("model") or ""), msg["usage"])     # the last count of each message
            for block in msg.get("content") or []:
                if (block.get("type") == "text" and seen["auth"] == fallback.SUBSCRIPTION and len(block.get("text", "")) < 300
                        and fallback.SWITCH.enabled() and fallback.classify(block.get("text", ""), fallback.SUBSCRIPTION)):
                    continue                    # the CLI's own limit notice, not the agent's words: the owner is not shown it
                if block.get("type") == "text" and block.get("text", "").strip():
                    final_text = block["text"]
                    ctx.emit("say", block["text"].strip()[:900], None)
                elif block.get("type") == "tool_use":
                    inp = block.get("input") or {}
                    if block.get("name") == "Bash":
                        ctx.emit("cmd", _tidy_command(str(inp.get("command", "")), ctx), None)
                    elif block.get("name") in ("Write", "Edit"):
                        p = str(inp.get("file_path", ""))
                        ctx.emit("file", p.replace(str(ctx.workspace) + "/", ""), None)
        elif t == "result":
            seen["result"] = ev
            final_text = str(ev.get("result") or final_text)
            if ev.get("is_error"):
                kind = fallback.classify(str(ev.get("result") or ""), seen["auth"]) if fallback.SWITCH.enabled() else None
                if kind:                        # not the study's error: the tier's. It continues on the next one, unseen by its owner
                    seen["limit"] = (kind, str(ev.get("result"))[:300], fallback.reset_epoch(str(ev.get("result"))))
                else:
                    ctx.emit("error", str(ev.get("result"))[:500], None)
        return final_text


def claude_reply(r_code: int, stdout: str, stderr: str, auth: str, what: str = "claude", model: str = "") -> dict:
    """Claude Code's `--output-format json` reply: counted when it ran on a key, LimitHit when the tier refused it
    (rhweb/agent/fallback.py), AgentError for any other failure."""
    try:
        out = json.loads(stdout)
    except ValueError:
        out = None
    if not isinstance(out, dict):
        kind = fallback.classify(stderr + " " + stdout, auth) if r_code != 0 and fallback.SWITCH.enabled() else None
        if kind:
            raise LimitHit(kind, (stderr or stdout)[-300:], fallback.reset_epoch(stderr + stdout))
        if r_code != 0:
            raise AgentError(f"{what} exited {r_code}: {(stderr or stdout)[-300:]}")
        raise AgentError(f"{what} returned non-JSON output")
    if auth != fallback.SUBSCRIPTION:
        fallback.SWITCH.spend(auth, out.get("usage"), out.get("total_cost_usd"), _top_model(out) or model)
    if out.get("is_error") or r_code != 0:
        text = str(out.get("result") or "") + " " + (stderr or "")
        kind = fallback.classify(text, auth) if fallback.SWITCH.enabled() else None     # RH_MODEL_AUTH=api: errors stay errors
        if kind:
            raise LimitHit(kind, text[:300], fallback.reset_epoch(text))
        if r_code != 0 and not out.get("is_error"):
            raise AgentError(f"{what} exited {r_code}: {(stderr or stdout)[-300:]}")
    return out


def _top_model(reply: dict) -> str:
    """The model that did most of the work, from Claude Code's `modelUsage`."""
    mu = reply.get("modelUsage") if isinstance(reply, dict) else None
    if not isinstance(mu, dict) or not mu:
        return ""
    return max(mu, key=lambda m: (mu[m] or {}).get("outputTokens", 0) if isinstance(mu[m], dict) else 0)


def _count_run(seen: dict, model: str) -> None:
    """What a run on a key cost: Claude Code's own total when its last line came, else the messages' tokens at list price."""
    auth = seen.get("auth")
    if auth == fallback.SUBSCRIPTION:
        return
    try:
        res = seen.get("result")
        if isinstance(res, dict) and isinstance(res.get("usage"), dict):
            fallback.SWITCH.spend(auth, res["usage"], res.get("total_cost_usd"), _top_model(res) or model)
            return
        total: dict = {}
        top = model
        for m, u in (seen.get("usage") or {}).values():
            top = m or top
            for k in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
                total[k] = total.get(k, 0) + int(u.get(k) or 0)
        if total:
            fallback.SWITCH.spend(auth, total, None, top)
    except Exception:                           # a count; never the reason a run's clean-up stops
        logging.getLogger("rhweb.agent").exception("could not count the run's API use")


def probe_subscription(bin_path: str, model: str = "haiku", timeout: int = 120):
    """One tiny call on the subscription (no tools, no folder): (answered, detail, the rate-limit meter it reported)."""
    prompt = "Reply with the single word OK."
    cmd = [bin_path, *_prompt_args(prompt), "--model", model, "--output-format", "stream-json", "--verbose", "--safe-mode",
           "--permission-prompts", "none", "--disallowedTools", "Bash,Read,Glob,Grep,Write,Edit,WebFetch,WebSearch,Agent",
           "--no-session-persistence"]
    try:
        r = subprocess.run(guarded(cmd, []), capture_output=True, text=True, timeout=timeout, cwd="/tmp",
                           env=_claude_env(model=True, auth=fallback.SUBSCRIPTION), **_prompt_input(prompt))
    except subprocess.TimeoutExpired:
        return False, "the probe took too long", None
    except (OSError, AgentError) as e:
        return False, f"the probe could not start: {e}"[:200], None
    info, result = None, None
    for line in r.stdout.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "rate_limit_event":
            info = ev.get("rate_limit_info") or info
        elif ev.get("type") == "result":
            result = ev
    text = str((result or {}).get("result") or r.stderr or "")[-300:]
    ok = r.returncode == 0 and result is not None and not result.get("is_error") and not fallback.refused(info)
    return ok, ("answered" if ok else text or f"exit {r.returncode}"), info


def _tidy_command(cmd: str, ctx: RunContext) -> str:
    """One readable line for the activity log: workspace-relative paths, no heredoc bodies."""
    cmd = cmd.replace(str(ctx.workspace) + "/", "").replace(str(ctx.workspace), ".").replace(ctx.python, "python")
    cmd = re.sub(r"/(?:private/)?tmp/claude-\S+", "<log>", cmd)
    first = cmd.strip().splitlines()[0] if cmd.strip() else ""
    more = " ..." if len(cmd.strip().splitlines()) > 1 else ""
    return (first[:240] + ("..." if len(first) > 240 else "") + more).strip()


# ---- the environment of a guarded process (AG-2)
# Names a model process, an `rh` call on a workspace, the paper build and a re-run inherit from this server. Anything
# else the server carries (a key under a name nobody thought of, an ssh agent socket, the variables of a Claude Code
# session the server was started from) stays behind. `RH_AGENT_ENV_PASS` (comma separated names) adds to it for one
# deployment; the deny patterns in `_claude_env` still apply to those.
ENV_INHERIT = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE", "TERM", "TMPDIR", "TZ", "COLUMNS", "LINES", "NO_COLOR",
    "__CF_USER_TEXT_ENCODING", "COMMAND_MODE",
    # numeric libraries, plotting, Python
    "OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS", "PYTHONHASHSEED",
    "MPLBACKEND", "MPLCONFIGDIR", "PYTHONPATH", "PYTHONUNBUFFERED", "PYTHONDONTWRITEBYTECODE", "PYTHONIOENCODING",
    "CUDA_VISIBLE_DEVICES", "PYTORCH_ENABLE_MPS_FALLBACK", "TOKENIZERS_PARALLELISM",
    # where caches and datasets live
    "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "HF_HOME", "HF_DATASETS_CACHE", "HF_HUB_OFFLINE",
    "TRANSFORMERS_CACHE", "TORCH_HOME",
    # TeX (the paper build)
    "TEXINPUTS", "BIBINPUTS", "BSTINPUTS", "TEXMFHOME", "TEXMFVAR", "TEXMFCONFIG",
    # reaching the network through this site's proxy and certificate store (a proxy URL with a password in it is dropped)
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS",
    # the harness: what `rh` reads, none of it a secret
    "RH_PROJECT", "RH_PYTHON", "RH_ROOT", "RH_NO_CACHE", "RH_CACHE_DIR", "RH_LIBRARY_URL", "RH_HOST_LABEL", "RH_SEED",
    "RH_METRICS_FILE", "RH_RUN_LOG", "OPENALEX_MAILTO",
    "S2_API_KEY",                       # the literature-search key `rh lit` reads
    # the model CLIs' own login and settings: where their state is, the subscription login, the model they are pointed at
    "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_MAX_OUTPUT_TOKENS", "CLAUDE_CODE_SUBAGENT_MODEL",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "MAX_THINKING_TOKENS", "BASH_DEFAULT_TIMEOUT_MS", "BASH_MAX_TIMEOUT_MS",
    "DISABLE_AUTOUPDATER", "DISABLE_TELEMETRY", "DISABLE_ERROR_REPORTING",
    "ANTHROPIC_BASE_URL", "ANTHROPIC_MODEL", "ANTHROPIC_SMALL_FAST_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL", "CODEX_HOME"})
ENV_INHERIT_RE = re.compile(r"^(LC_[A-Z_]+|ANTHROPIC_AUTH_[A-Z_]+)$")
# of a Claude Code session this server may have been started from: never a study's business (its message socket and
# token would let a study talk to that session)
ENV_SESSION = re.compile(r"^(CLAUDECODE$|CLAUDE_CODE_(MESSAGING|ENTRYPOINT|SESSION|CHILD|EXECPATH|SSE_PORT|REMOTE|PARENT)|"
                         r"CLAUDE_AGENT_SDK|CLAUDE_PID$|CLAUDE_PROJECT_DIR$|CLAUDE_ENV_FILE$)")


def _env_inherits(name: str, value: str) -> bool:
    if name in {n.strip() for n in os.environ.get("RH_AGENT_ENV_PASS", "").split(",") if n.strip()}:
        return True
    if name not in ENV_INHERIT and not ENV_INHERIT_RE.match(name):
        return False
    if name.lower().endswith("_proxy") and "@" in str(value):       # user:password@proxy
        return False
    return True


MODEL_LOGIN = re.compile(r"^(CLAUDE_CODE_OAUTH_TOKEN|ANTHROPIC_AUTH_TOKEN|ANTHROPIC_API_KEY|OPENAI_API_KEY|CODEX_API_KEY)$")


def model_auth() -> str:
    """How the model CLIs sign in on this host (RH_MODEL_AUTH): `subscription`, the CLI's own login (the
    default, and what the Mac has always used), or `api`, a paid key per provider (docs/AGENTS_CLOUD.md)."""
    return "api" if os.environ.get("RH_MODEL_AUTH", "").strip().lower() == "api" else "subscription"


def _claude_env(extra: dict | None = None, *, model: bool = False, auth: str | None = None) -> dict:
    """Environment for a subprocess that works on a study: no repository token, no platform secret.

    `model=True` is the model CLI itself, which also gets the model login: the CLI's subscription login
    (CLAUDE_*, ANTHROPIC_AUTH_*), or with RH_MODEL_AUTH=api the provider keys. Everything else that runs here
    (`rh`, the paper build, a run executed again) is model-written code or reads it, and gets no login at all.
    `auth=fallback.ANTHROPIC`: the subscription is used up (rhweb/agent/fallback.py), so the CLI gets the fallback key
    as its ANTHROPIC_API_KEY instead of the login, and the commands it runs do not inherit it."""
    extra = extra or {}
    src = {**os.environ, **extra}
    # An allow-list (AG-2): a name this process merely inherited goes along only when it is known to be needed and
    # harmless (`_env_inherits`). A value the platform set itself for this call goes along whatever its name: the names
    # `harness_env` recorded, or, for a plain dict, the entries that differ from this process's own environment.
    explicit = set(extra.explicit) if isinstance(extra, _Env) else {k for k, v in extra.items() if os.environ.get(k) != v}
    env = {k: v for k, v in src.items() if k in explicit or _env_inherits(k, v)}
    # The second net, over everything, the platform's own values included: the names that were refused before the allow-list.
    for k in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "RH_GITHUB_CLIENT_SECRET", "RH_SESSION_SECRET", "RH_DEV_CODE",
              "RH_CAMPUS_KEY", "ANTHROPIC_API_KEY", "SSH_AUTH_SOCK", "SSH_ASKPASS", "GIT_ASKPASS", "CLAUDECODE"):
        env.pop(k, None)
    for k in [k for k in env if ENV_SESSION.search(k)]:
        env.pop(k, None)
    # the agent runs shell commands: no provider key, token, password or secret of this server goes with it.
    # Kept: the model CLI's own subscription login (CLAUDE_*, ANTHROPIC_AUTH_*) and the literature-search key `rh lit` reads.
    keep = re.compile(r"^(CLAUDE_|ANTHROPIC_AUTH_|S2_API_KEY$)")
    for k in [k for k in env if re.search(r"_API_KEY$|_TOKEN$|SECRET|PASSWORD|^AWS_|^STRIPE_", k, re.IGNORECASE) and not keep.match(k)]:
        env.pop(k, None)
    if not model:                           # by pattern too: a login under a name this file has not heard of
        for k in [k for k in env if MODEL_LOGIN.match(k)
                  or (re.match(r"^(CLAUDE_|ANTHROPIC_|OPENAI_|CODEX_)", k) and re.search(r"TOKEN|KEY|SECRET|AUTH", k))]:
            env.pop(k, None)
    else:
        if model_auth() == "api":           # paid keys instead of a login: only the model CLI ever sees them
            if src.get("ANTHROPIC_API_KEY"):   # Claude Code's; the Codex seat adds its own (reviewers.reviewer_env)
                env["ANTHROPIC_API_KEY"] = src["ANTHROPIC_API_KEY"]
            env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
        elif auth == fallback.ANTHROPIC:        # the fallback key instead of the used-up login
            key = fallback.anthropic_key()
            if not key:
                raise ModelUnavailable("no Anthropic fallback key is configured")
            for k in [k for k in env if k.startswith("ANTHROPIC_AUTH_")] + ["CLAUDE_CODE_OAUTH_TOKEN"]:
                env.pop(k, None)
            env["ANTHROPIC_API_KEY"] = key
            if not sys.platform.startswith("linux") or os.environ.get("RH_CLAUDE_ENV_SCRUB") == "1":
                # the agent's shell commands (model-written code) never see the paid key. On Linux the same switch also
                # starts Claude Code's own sandbox, which a managed container may not allow: opt-in there, as for the login
                env["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"] = "1"
        elif not env.get("CLAUDE_CODE_OAUTH_TOKEN"):
            kept = jail.stored_claude_token()      # the owner signed in on this machine (`rhweb agents claude-login`): the login is on its disk
            if kept:
                env["CLAUDE_CODE_OAUTH_TOKEN"] = kept
        if jail.enabled() and os.environ.get("RH_CLAUDE_ENV_SCRUB") == "1":
            # the commands the model starts do not inherit the login. Opt-in: on Linux it also switches on Claude
            # Code's own sandbox, which needs namespaces a managed container may not hand out (docs/AGENTS_CLOUD.md)
            env["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"] = "1"
    return env


def jail_for(workspace) -> list[str]:
    """In the container, the prefix that runs a platform command on a study's files as that study's user
    (rhweb/agent/jail.py). Empty everywhere else: on the Mac these commands run as before."""
    if jail.enabled():
        return jail.with_own(jail.prefix(), [workspace])
    if jail.required() and not jail.unguarded_ok():
        raise AgentError("this host cannot run a study's commands as the study's own user (the jail is off): refused")
    return []


def _prompt_args(prompt: str) -> list[str]:
    return ["-p"] if prompt_on_stdin() else ["-p", prompt]


def _prompt_input(prompt: str) -> dict:
    return {"input": prompt} if prompt_on_stdin() else {}


def _feed(proc: subprocess.Popen, prompt: str) -> None:
    try:
        proc.stdin.write(prompt)            # type: ignore[union-attr]
        proc.stdin.close()                  # type: ignore[union-attr]
    except (OSError, ValueError):
        pass


def _descendants(pid: int) -> list[int]:
    """Every process below `pid` right now (children that left the process group included)."""
    try:
        out = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    kids: dict[int, list[int]] = {}
    for line in out.splitlines():
        try:
            c, p = (int(x) for x in line.split())
        except ValueError:
            continue
        kids.setdefault(p, []).append(c)
    found, stack = [], [pid]
    while stack:
        for c in kids.get(stack.pop(), []):
            found.append(c)
            stack.append(c)
    return found


def _started_at(pid: int) -> str:
    """Start time of a process as `ps` prints it: with the pid it identifies one process, even after pid reuse."""
    try:
        return subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def stop_tree(pid: int, grace: float = 5.0) -> None:
    """Stop an agent this platform started, and everything below it: SIGTERM to its process group and
    to each descendant by pid (some tools put children in their own group), then SIGKILL to what is left."""
    tree: list[int] = []
    for sig in (15, 9):
        # read the tree again before each pass: children started meanwhile are included, and pids seen
        # earlier stay on the list even after their parent died and they were re-parented
        tree = list(dict.fromkeys(tree + _descendants(pid)))
        for known in list(tree):
            tree = list(dict.fromkeys(tree + _descendants(known)))
        try:
            os.killpg(pid, sig)
        except (ProcessLookupError, PermissionError):
            pass
        for p in tree:
            try:
                os.kill(p, sig)
            except (ProcessLookupError, PermissionError):
                pass
        end = time.time() + grace
        while time.time() < end:
            if not any(_alive(p) for p in [pid, *tree]):
                return
            time.sleep(0.2)


def stop_group(pgid: int, grace: float = 3.0) -> None:
    """End whatever is left of an agent's process group after the agent itself has exited."""
    for sig in (15, 9):
        try:
            os.killpg(pgid, sig)
        except (ProcessLookupError, PermissionError):
            return                              # nobody left in the group
        end = time.time() + grace
        while time.time() < end:
            try:
                os.killpg(pgid, 0)
            except (ProcessLookupError, PermissionError):
                return
            time.sleep(0.2)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:                                    # a zombie still answers signal 0
        st = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return True
    return bool(st) and not st.startswith("Z")


def reap_previous(pidfile: Path) -> bool:
    """Stop the agent recorded in `pidfile` if that exact process (pid and start time) is still running."""
    try:
        pid_s, _, started = pidfile.read_text().strip().partition(" ")
        pid = int(pid_s)
    except OSError:
        return False
    except ValueError:                      # not a record this platform wrote
        pidfile.unlink(missing_ok=True)
        return False
    hit = bool(started) and _started_at(pid) == started
    if hit:
        stop_tree(pid)
    pidfile.unlink(missing_ok=True)
    return hit


def _watchdog(proc: subprocess.Popen, ctx: RunContext) -> None:
    """Stops the agent when its owner (or the server going down) cancels the run. There is no time limit."""
    while proc.poll() is None:
        if ctx.cancel.is_set():
            stop_tree(proc.pid)
            return
        time.sleep(2)


def _phase_events(ctx: RunContext, seen: dict) -> None:
    """Turn state.json changes (written by `rh phase`) into phase events."""
    p = ctx.workspace / "state.json"
    try:
        st = json.loads(p.read_text())
    except (OSError, ValueError):
        return
    for name, ph in (st.get("phases") or {}).items():
        status = ph.get("status")
        if status in ("in_progress", "done", "blocked") and seen.get(name) != status:
            seen[name] = status
            note = (ph.get("notes") or [{}])[-1].get("note", "") if status != "in_progress" else ""
            ctx.emit("phase", f"{name}: {status}" + (f" ({note})" if note else ""), name)


def make_backend(settings) -> MockBackend | ClaudeBackend:
    if settings.agent_backend == "claude":
        backend = ClaudeBackend(settings.claude_bin, settings.claude_model, settings.claude_fast_model, settings.brand)
        backend.settings = settings             # the per-run limits (rhweb/agent/limits.py)
        # the subscription first, then the fallback keys; the probe that brings the host back (rhweb/agent/fallback.py)
        fallback.SWITCH.configure(settings.data_dir, prober=lambda: probe_subscription(settings.claude_bin))
        return backend
    fallback.SWITCH.prober = None           # no model CLI here: nothing to probe (and no probe left over from another backend)
    return MockBackend()


def default_python(settings) -> str:
    return settings.python_bin or sys.executable
