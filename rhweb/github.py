"""GitHub: sign-in (OAuth web flow and device flow), repository creation, and mirroring a workspace
(the repository is a mirror of the platform's copy and is never read back: rhweb/mirror.py, docs/GITHUB.md).

Tokens never go into .git/config or a process argument list: pushes pass the credential through
GIT_CONFIG_* environment variables for that one command."""
from __future__ import annotations

import base64
import os
import shutil
import subprocess
import threading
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


MAX_BUNDLE_BYTES = 2 * 1024 ** 3
REMOTE_CALLS = {"push", "ls-remote"}        # the calls that talk to a git host, and the only ones that carry a token


def _study_of(cwd: Path) -> bool:
    """Whether `cwd` is a study's directory on a host where studies are Unix users (rhweb/agent/jail.py)."""
    from .agent import jail
    if not jail.required():
        return False
    try:
        rel = Path(os.path.realpath(cwd)).relative_to(Path(os.path.realpath(jail.data_dir() / "workspaces")))
    except ValueError:
        return False
    return len(rel.parts) >= 2              # workspaces/<account>/<study>: never the folders above the studies


def _study_jail(args: list[str], cwd: Path, token: str | None) -> list[str]:
    """In the container every git call in a study's directory runs as the study's own user, so a filter, a
    signing program, a diff driver or anything else the agent wrote into the repository's config runs where
    the agent itself runs, not as the platform. Calls to a git host never go there (`_from_clean_copy`).
    If the jail is off on such a host the call is refused: the alternative is running that config as root."""
    if not args or args[0] in REMOTE_CALLS or not _study_of(cwd):
        return []
    if token:                               # only calls to a git host carry one, and those leave the study's directory
        raise GitHubError(f"git {args[0]} in a study's directory must not carry a token")
    from .agent import jail
    if not jail.enabled():
        if jail.unguarded_ok():
            return []
        raise GitHubError("this host cannot run a study's git commands as the study's user (the jail is off): refused")
    return jail.with_own(jail.prefix(), [cwd])


def study_git(args: list[str], cwd: Path, *, timeout: int = 120, text: bool = False) -> subprocess.CompletedProcess:
    """A read-only git call on a study's repository whose output the platform wants as it is (`archive`,
    `ls-files`, `cat-file`). On the Mac: git with the hooks and the file monitor off, as before. In the container:
    as the study's user with none of the server's secrets, because even these run programs the repository's
    config names (`git archive` applies its filters)."""
    jailed = _study_jail(args, cwd, None)
    env = None
    if jailed:
        from .agent import backends
        env = backends._claude_env(git_env(None))
    return subprocess.run(jailed + ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", *args], cwd=cwd, env=env,
                          capture_output=True, text=text, timeout=timeout)


def _from_clean_copy(args: list[str], cwd: Path) -> tuple[list[str], Path]:
    """In the container, a call to a git host is made from a repository the platform owns and the agent never
    wrote to: its config is empty, so nothing in the study's `.git/config` (a rewritten URL, a proxy, an ssh
    command) is read by a process that is root and may carry a token. The study's user packs its HEAD into a
    bundle; the platform reads the bundle, which is data, into its own bare repository and pushes from there.
    -> the arguments and directory to use (unchanged everywhere else)."""
    if not args or args[0] not in REMOTE_CALLS or not _study_of(cwd):
        return args, cwd
    from .agent import jail
    if not jail.enabled():
        if jail.unguarded_ok():
            return args, cwd
        raise GitHubError("this host cannot keep a study's git config away from the platform's push (the jail is off): refused")
    import hashlib
    ws = Path(os.path.realpath(cwd))
    clean = jail.data_dir() / "push" / (hashlib.sha256(str(ws).encode()).hexdigest()[:24] + ".git")
    if not (clean / "HEAD").exists():
        clean.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(clean.parent, 0o700)
        _plain_git(["init", "-q", "--bare", str(clean)], clean.parent)
    if args[0] == "push":
        out = ws / ".rh-push.bundle"
        r = git(["bundle", "create", out.name, "HEAD"], ws, check=False)        # as the study's user
        if r.returncode != 0:
            raise GitHubError(f"the study's commits could not be packed: {(r.stderr or r.stdout).strip()[-300:]}")
        try:
            fd = os.open(out, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                import stat as _stat
                if not _stat.S_ISREG(os.fstat(fd).st_mode):
                    raise GitHubError("the study's bundle is not a file")
                if os.fstat(fd).st_size > MAX_BUNDLE_BYTES:
                    raise GitHubError("the study's history is too large to push")
                staged = clean / f"incoming.{os.getpid()}.{threading.get_ident()}.bundle"
                with os.fdopen(os.dup(fd), "rb") as src, open(staged, "wb") as dst:
                    if not src.read(20).startswith(b"# v"):         # "# v2 git bundle" / "# v3 git bundle"
                        raise GitHubError("the study's bundle is not a git bundle")
                    src.seek(0)
                    shutil.copyfileobj(src, dst)
            finally:
                os.close(fd)
        except OSError as e:
            raise GitHubError(f"the study's bundle could not be read: {e}") from None
        finally:
            try:
                os.unlink(out)
            except OSError:
                pass
        r = _plain_git(["fetch", "-q", "--force", str(staged), "HEAD:refs/heads/study"], clean)
        staged.unlink(missing_ok=True)
        if r.returncode != 0:
            raise GitHubError(f"the study's commits could not be taken over: {(r.stderr or r.stdout).strip()[-300:]}")
        args = [("refs/heads/study:" + a[len("HEAD:"):]) if a.startswith("HEAD:") else a for a in args]
    return args, clean


def _plain_git(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    """git in a directory only the platform writes; no token."""
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=cwd, env=git_env(None), capture_output=True, text=True, timeout=300)


def git(args: list[str], cwd: Path, token: str | None = None, check: bool = True) -> subprocess.CompletedProcess:
    # The repository is writable by the study agent: its hooks must never run in the platform's own
    # (unsandboxed, token-carrying) git calls, and its config must not send a token through a proxy of its choosing.
    # On the Mac other config keys that name programs, such as filters, are part of the file confinement tracked
    # in issue #2. In the container no call here reads the agent's config as the platform: `_study_jail`, `_from_clean_copy`.
    # safe.directory: in the container the platform is root and the study's files belong to the study's user.
    jailed = _study_jail(args, cwd, token)
    args, cwd = _from_clean_copy(args, cwd)
    env = git_env(token)
    if jailed:                              # the agent's own programs may run here: nothing of the server's goes along
        from .agent import backends
        env = backends._claude_env(env)
    r = subprocess.run(jailed + ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
                                 "-c", "safe.directory=*", "-c", "http.proxy=", "-c", "http.sslVerify=true", *args],
                       cwd=cwd, env=env, capture_output=True, text=True, timeout=300)
    if check and r.returncode != 0:
        raise GitHubError(f"git {' '.join(args[:2])} failed: {(r.stderr or r.stdout).strip()[-400:]}")
    return r


def git_push(workspace: Path, clone_url: str, token: str, branch: str = "main") -> None:
    cur = git(["remote", "get-url", "origin"], workspace, check=False).stdout.strip()
    if not cur:
        git(["remote", "add", "origin", clone_url], workspace)
    elif cur != clone_url:
        git(["remote", "set-url", "origin", clone_url], workspace)
    if _study_of(workspace):                # the container pushes from its own copy, which has no remote called origin
        git(["push", clone_url, f"HEAD:refs/heads/{branch}"], workspace, token=token)
    else:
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
