"""Where the model CLIs run on this host and whether they can: the guard, and the two logins.

On the Mac the guard is `sandbox-exec` and the logins are the user's own. In the container
(docs/AGENTS_CLOUD.md) the guard is a Unix user per study (rhweb/agent/jail.py), proven against the kernel
when the server starts, and the logins are what the owner put there:

  Claude   subscription: CLAUDE_CODE_OAUTH_TOKEN (from `claude setup-token`); api: ANTHROPIC_API_KEY
  Codex    subscription: <data>/agent-auth/codex/auth.json (from `rhweb agents codex-login`); api: CODEX_API_KEY

`rhweb agents` prints all of it. Nothing here ever prints a token.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys

from . import security
from .agent import backends, jail

log = logging.getLogger("rhweb.agents")
_checked: dict = {}


def guard_name() -> str:
    g = backends.signal_guard()
    if jail.is_prefix(g):
        return "jail"
    if g:
        return "sandbox-exec"
    return "none (RH_ALLOW_UNGUARDED=1)" if os.environ.get("RH_ALLOW_UNGUARDED") == "1" else "none"


def check_host(settings) -> dict | None:
    """In the container, with a model backend: run the jail's self-check once. If it fails, the jail is switched
    off and so is the opt-out, which leaves `guarded` refusing every model-written command: the site stays up
    and says why studies cannot run, instead of running them without a boundary."""
    if settings.agent_backend == "mock" or not jail.enabled():
        return None
    if "result" not in _checked:
        res = jail.selfcheck(security.protected_paths(settings.data_dir))
        _checked["result"] = res
        if res["ok"]:
            log.info("jail: the per-study users hold on this host (%d checks)", len(res["checks"]))
        else:
            failed = [k for k, ok in res["checks"].items() if not ok] + res["notes"]
            log.error("jail: NOT safe on this host, studies are refused: %s", "; ".join(failed)[:800])
            os.environ["RH_JAIL"] = "0"
            os.environ.pop("RH_ALLOW_UNGUARDED", None)
    return _checked["result"]


def _run(cmd: list[str], env: dict, timeout: int = 30) -> tuple[int, str]:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        return 127, f"{type(e).__name__}: {e}"
    return r.returncode, (r.stdout + r.stderr).strip()


def claude_login(settings) -> dict:
    """{"mode", "installed", "signed_in", "detail"} for the Anthropic seat and the study agent."""
    mode, binary = backends.model_auth(), shutil.which(settings.claude_bin)
    out = {"mode": mode, "installed": bool(binary), "signed_in": False, "detail": ""}
    if not binary:
        out["detail"] = f"`{settings.claude_bin}` is not on PATH"
    elif mode == "api":
        out["signed_in"] = bool(os.environ.get("ANTHROPIC_API_KEY"))
        out["detail"] = "ANTHROPIC_API_KEY is set" if out["signed_in"] else "ANTHROPIC_API_KEY is not set"
    elif os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
        out["signed_in"], out["detail"] = True, "CLAUDE_CODE_OAUTH_TOKEN is set (not tried against the service here)"
    else:
        rc, text = _run([binary, "auth", "status"], backends._claude_env(model=True))
        out["signed_in"] = rc == 0 and '"loggedIn": false' not in text and "not logged in" not in text.lower()
        out["detail"] = "the CLI's own login" if out["signed_in"] else "not signed in: set CLAUDE_CODE_OAUTH_TOKEN (run `claude setup-token` anywhere)"
    return out


def codex_login() -> dict:
    mode, binary = backends.model_auth(), shutil.which(os.environ.get("RH_CODEX_BIN") or "codex")
    out = {"mode": mode, "installed": bool(binary), "signed_in": False, "detail": ""}
    if not binary:
        out["detail"] = "`codex` is not on PATH"
    elif mode == "api":
        out["signed_in"] = bool(os.environ.get("CODEX_API_KEY"))
        out["detail"] = "CODEX_API_KEY is set" if out["signed_in"] else "CODEX_API_KEY is not set"
    elif jail.enabled():
        f = jail.codex_auth_file()
        out["signed_in"] = f.is_file() and f.stat().st_size > 2
        out["detail"] = f"login kept at {f}" if out["signed_in"] else "not signed in: run `rhweb agents codex-login` in the container's shell"
    else:
        rc, text = _run([binary, "login", "status"], dict(os.environ))
        out["signed_in"] = rc == 0
        out["detail"] = text.splitlines()[0][:120] if text else ""
    return out


def codex_device_login() -> int:
    """Sign Codex in from a shell with no browser: codex prints an address and a code, the owner opens the
    address on any device. The login lands in the platform's own folder, which no study's user can read."""
    binary = shutil.which(os.environ.get("RH_CODEX_BIN") or "codex")
    if not binary:
        print("`codex` is not on PATH")
        return 1
    home = jail.codex_auth_file().parent
    home.mkdir(parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    os.chmod(home.parent, 0o700)
    rc = subprocess.call([binary, "login", "--device-auth"], env={**os.environ, "CODEX_HOME": str(home)})
    f = jail.codex_auth_file()
    if rc == 0 and f.is_file():
        os.chmod(f, 0o600)
        print(f"Codex is signed in. The login is at {f}.")
    return rc


def status(settings) -> dict:
    res = check_host(settings)
    return {"guard": guard_name(), "jail_check": res, "claude": claude_login(settings), "codex": codex_login(),
            "platform": sys.platform, "root": hasattr(os, "geteuid") and os.geteuid() == 0}
