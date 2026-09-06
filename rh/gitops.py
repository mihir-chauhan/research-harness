"""Git integration. The harness commits and pushes its own work under the git identity already
configured for the logged-in user. It never sets an identity, never adds trailers, and refuses any
commit message that mentions an AI assistant or a co-author.

  rh git init [--remote URL | --create NAME [--public]]   ensure repo, hook, remote
  rh git commit -m MSG [--push] [paths...]                 guarded commit (+ push)
  rh git guard MSG                                         exit 1 if the message is not allowed
  rh git status                                            short status + remote + identity
"""
from __future__ import annotations
import os
import re
import subprocess
from pathlib import Path

import requests

FORBIDDEN = [r"claude", r"anthropic", r"co-authored-by", r"generated with", r"\bai[- ]generated\b",
             r"copilot", r"chatgpt", r"openai", r"assistant\b.*(wrote|generated)", r"🤖"]
HOOK = """#!/usr/bin/env bash
# Installed by research-harness (`rh git init`). Rejects commit messages that mention an AI
# assistant or add co-author trailers. Edit rh/gitops.py FORBIDDEN to change the list.
msg=$(grep -v '^#' "$1" | tr 'A-Z' 'a-z')
for pat in claude anthropic co-authored-by "generated with" copilot chatgpt openai; do
  if printf '%s' "$msg" | grep -qi -- "$pat"; then
    echo "commit-msg hook: message contains forbidden text: '$pat'" >&2; exit 1
  fi
done
exit 0
"""


def _git(args: list[str], cwd: Path, check=True, capture=True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, check=check, capture_output=capture, text=True)


def guard(msg: str) -> list[str]:
    low = msg.lower()
    return [p for p in FORBIDDEN if re.search(p, low)]


def identity(cwd: Path) -> tuple[str, str]:
    name = _git(["config", "user.name"], cwd, check=False).stdout.strip()
    email = _git(["config", "user.email"], cwd, check=False).stdout.strip()
    if not name or not email:
        raise SystemExit("git identity not configured for this user. Run:\n"
                         "  git config --global user.name  '<Your Name>'\n"
                         "  git config --global user.email '<you@example.com>'\n"
                         "The harness never sets an identity itself.")
    return name, email


def _github_token() -> str | None:
    tok = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if tok:
        return tok
    cred = Path.home() / ".git-credentials"
    if cred.exists():
        for line in cred.read_text().splitlines():
            m = re.match(r"https://([^:]+):([^@]+)@github\.com", line.strip())
            if m:
                return requests.utils.unquote(m.group(2))
    return None


def _github_user(token: str) -> str:
    r = requests.get("https://api.github.com/user", headers={"Authorization": f"Bearer {token}",
                                                             "Accept": "application/vnd.github+json"}, timeout=30)
    r.raise_for_status()
    return r.json()["login"]


def create_github_repo(name: str, private: bool = True, description: str = "") -> str:
    tok = _github_token()
    if not tok:
        raise SystemExit("no GitHub credential found (GITHUB_TOKEN / GH_TOKEN env, or a github.com entry in "
                         "~/.git-credentials). Create the repo manually and pass --remote <url>.")
    user = _github_user(tok)
    r = requests.post("https://api.github.com/user/repos", timeout=30,
                      headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"},
                      json={"name": name, "private": private, "description": description, "auto_init": False})
    if r.status_code == 422 and "already exists" in r.text:
        return f"https://github.com/{user}/{name}.git"
    r.raise_for_status()
    return r.json()["clone_url"]


def init(cwd: Path, remote: str | None = None, create: str | None = None, private: bool = True) -> dict:
    if not (cwd / ".git").exists():
        _git(["init", "-q"], cwd)
    hooks = cwd / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    hook = hooks / "commit-msg"
    hook.write_text(HOOK)
    hook.chmod(0o755)
    name, email = identity(cwd)
    current = _git(["remote", "get-url", "origin"], cwd, check=False).stdout.strip()
    if create and not current:
        remote = create_github_repo(create, private=private, description="research harness project")
    if remote and not current:
        _git(["remote", "add", "origin", remote], cwd)
        current = remote
    elif remote and current and remote != current:
        _git(["remote", "set-url", "origin", remote], cwd)
        current = remote
    branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd, check=False).stdout.strip() or "main"
    return {"identity": f"{name} <{email}>", "remote": current or None, "branch": branch, "hook": str(hook)}


def commit(cwd: Path, msg: str, paths: list[str] | None = None, push: bool = False) -> dict:
    bad = guard(msg)
    if bad:
        raise SystemExit(f"refusing commit: message matches forbidden pattern(s) {bad}")
    identity(cwd)
    _git(["add", "-A", *(paths or ["."])], cwd)
    staged = _git(["diff", "--cached", "--name-only"], cwd).stdout.strip()
    if not staged:
        return {"committed": False, "reason": "nothing to commit", "pushed": False}
    # no trailers, no --author override: the configured user is the author and committer
    _git(["commit", "-q", "-m", msg], cwd)
    sha = _git(["rev-parse", "--short", "HEAD"], cwd).stdout.strip()
    out = {"committed": True, "sha": sha, "files": len(staged.splitlines()), "pushed": False}
    if push:
        out.update(push_current(cwd))
    return out


def push_current(cwd: Path) -> dict:
    remote = _git(["remote", "get-url", "origin"], cwd, check=False).stdout.strip()
    if not remote:
        return {"pushed": False, "push_error": "no remote 'origin' (run `rh git init --remote URL` or `--create NAME`)"}
    branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd).stdout.strip()
    r = _git(["push", "-u", "origin", branch], cwd, check=False)
    if r.returncode != 0:
        return {"pushed": False, "push_error": (r.stderr or r.stdout).strip()[-800:]}
    return {"pushed": True, "remote": remote, "branch": branch}


def status(cwd: Path) -> str:
    name, email = identity(cwd)
    remote = _git(["remote", "get-url", "origin"], cwd, check=False).stdout.strip() or "(none)"
    branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd, check=False).stdout.strip()
    short = _git(["status", "--short"], cwd, check=False).stdout
    ahead = _git(["rev-list", "--count", "@{u}..HEAD"], cwd, check=False).stdout.strip() or "?"
    return (f"identity: {name} <{email}>\nremote:   {remote}\nbranch:   {branch} (unpushed commits: {ahead})\n"
            f"changes:  {len(short.splitlines())} paths\n{short[:2000]}")
