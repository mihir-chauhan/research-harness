"""GitHub: sign-in (OAuth web flow and device flow), repository creation, and mirroring a workspace
(the repository is a mirror of the platform's copy and is never read back: rhweb/mirror.py, docs/GITHUB.md).

Tokens never go into .git/config or a process argument list: pushes pass the credential through
GIT_CONFIG_* environment variables for that one command."""
from __future__ import annotations

import base64
import os
import subprocess
from pathlib import Path

import requests

API = "https://api.github.com"
SCOPES = "repo read:user"


class GitHubError(RuntimeError):
    pass


class GitHub:
    """Thin client. `token` is the signed-in user's OAuth token (or this machine's `gh` token for
    the dev sign-in)."""

    def __init__(self, token: str):
        self.token = token

    def _h(self) -> dict:
        return {"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "research-harness-platform"}

    def user(self) -> dict:
        r = requests.get(f"{API}/user", headers=self._h(), timeout=30)
        if r.status_code != 200:
            raise GitHubError(f"GitHub /user returned {r.status_code}")
        return r.json()

    def repo(self, full_name: str) -> dict | None:
        r = requests.get(f"{API}/repos/{full_name}", headers=self._h(), timeout=30)
        return r.json() if r.status_code == 200 else None

    def create_repo(self, name: str, description: str = "", private: bool = True) -> dict:
        """Create <user>/<name>; if the name is taken, try name-2, name-3 ... Returns the repo JSON."""
        for i in range(1, 8):
            cand = name if i == 1 else f"{name}-{i}"
            r = requests.post(f"{API}/user/repos", headers=self._h(), timeout=30,
                              json={"name": cand, "description": description[:340], "private": private, "auto_init": False})
            if r.status_code == 201:
                return r.json()
            if r.status_code == 422 and "already exists" in r.text:
                continue
            raise GitHubError(f"could not create repository {cand!r}: {r.status_code} {r.text[:200]}")
        raise GitHubError(f"could not find a free repository name for {name!r}")

    def set_private(self, full_name: str, private: bool) -> None:
        r = requests.patch(f"{API}/repos/{full_name}", headers=self._h(), timeout=30, json={"private": private})
        if r.status_code != 200:
            raise GitHubError(f"could not change visibility of {full_name}: {r.status_code} {r.text[:200]}")

    def push(self, workspace: Path, clone_url: str, branch: str = "main") -> None:
        git_push(workspace, clone_url, self.token, branch)

    def mirror(self, workspace: Path, clone_url: str, expected: str | None = None, branch: str = "main") -> dict:
        """Make the repository's branch equal to the workspace, rejecting anything put there from outside
        (rhweb/mirror.py: the repository is a mirror, the platform's copy is the source)."""
        from . import mirror
        return mirror.sync(workspace, clone_url, token=self.token, expected=expected, branch=branch)


def git_env(token: str | None) -> dict:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    if token:
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        env.update({"GIT_CONFIG_COUNT": "2",
                    "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader", "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}",
                    "GIT_CONFIG_KEY_1": "credential.helper", "GIT_CONFIG_VALUE_1": ""})
    return env


IN_STUDY_JAIL = {"add", "rm", "diff", "commit"}      # they read the files and may start programs the repository's config names


def _study_jail(args: list[str], cwd: Path, token: str | None) -> list[str]:
    """In the container (rhweb/agent/jail.py): the git calls that work through the study's files run as the
    study's own user, so a filter, a signing program or a diff driver the agent wrote into the repository's
    config runs where the agent itself runs, not as the platform. Calls that carry a token never go there."""
    if token or not args or args[0] not in IN_STUDY_JAIL:
        return []
    from .agent import jail
    if not jail.enabled():
        return []
    try:
        Path(os.path.realpath(cwd)).relative_to(Path(os.path.realpath(jail.data_dir() / "workspaces")))
    except ValueError:
        return []
    return jail.with_own(jail.prefix(), [cwd])


def git(args: list[str], cwd: Path, token: str | None = None, check: bool = True) -> subprocess.CompletedProcess:
    # The repository is writable by the study agent: its hooks must never run in the platform's own
    # (unsandboxed, token-carrying) git calls, and its config must not send a token through a proxy of its choosing.
    # (Other config keys that name programs, such as filters, are part of the file confinement tracked in issue #2;
    # in the container the calls that would run them are made as the study's user: `_study_jail`.)
    # safe.directory: in the container the platform is root and the study's files belong to the study's user.
    r = subprocess.run(_study_jail(args, cwd, token) + ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
                                                         "-c", "safe.directory=*", "-c", "http.proxy=", "-c", "http.sslVerify=true", *args],
                       cwd=cwd, env=git_env(token), capture_output=True, text=True, timeout=300)
    if check and r.returncode != 0:
        raise GitHubError(f"git {' '.join(args[:2])} failed: {(r.stderr or r.stdout).strip()[-400:]}")
    return r


def git_push(workspace: Path, clone_url: str, token: str, branch: str = "main") -> None:
    cur = git(["remote", "get-url", "origin"], workspace, check=False).stdout.strip()
    if not cur:
        git(["remote", "add", "origin", clone_url], workspace)
    elif cur != clone_url:
        git(["remote", "set-url", "origin", clone_url], workspace)
    git(["push", "-u", "origin", f"HEAD:{branch}"], workspace, token=token)


def gh_cli_token() -> str | None:
    """Token of the account logged in with the GitHub CLI on this machine (dev sign-in only)."""
    tok = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if tok:
        return tok
    try:
        out = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


# ------------------------------------------------------------------ OAuth
def oauth_authorize_url(client_id: str, redirect_uri: str, state: str, scopes: str = SCOPES) -> str:
    q = requests.compat.urlencode({"client_id": client_id, "redirect_uri": redirect_uri, "scope": scopes, "state": state})
    return f"https://github.com/login/oauth/authorize?{q}"


def oauth_exchange(client_id: str, client_secret: str, code: str, redirect_uri: str) -> str:
    r = requests.post("https://github.com/login/oauth/access_token", headers={"Accept": "application/json"}, timeout=30,
                      data={"client_id": client_id, "client_secret": client_secret, "code": code, "redirect_uri": redirect_uri})
    tok = r.json().get("access_token") if r.status_code == 200 else None
    if not tok:
        raise GitHubError("GitHub did not return an access token")
    return tok


def device_start(client_id: str, scopes: str = SCOPES) -> dict:
    r = requests.post("https://github.com/login/device/code", headers={"Accept": "application/json"}, timeout=30,
                      data={"client_id": client_id, "scope": scopes})
    j = r.json() if r.status_code == 200 else {}
    if "device_code" not in j:
        raise GitHubError(j.get("error_description") or "GitHub device flow is not enabled for this OAuth app")
    return j


def device_poll(client_id: str, device_code: str) -> dict:
    """{'access_token': ...} when authorised, else {'error': authorization_pending | slow_down | ...}."""
    r = requests.post("https://github.com/login/oauth/access_token", headers={"Accept": "application/json"}, timeout=30,
                      data={"client_id": client_id, "device_code": device_code,
                            "grant_type": "urn:ietf:params:oauth:grant-type:device_code"})
    return r.json() if r.status_code == 200 else {"error": f"http_{r.status_code}"}
