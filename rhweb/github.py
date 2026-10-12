"""GitHub: sign-in (OAuth web flow and device flow), repository creation, and mirroring a workspace
(the repository is a mirror of the platform's copy and is never read back: rhweb/mirror.py, docs/GITHUB.md).

Tokens never go into .git/config or a process argument list: pushes pass the credential through
GIT_CONFIG_* environment variables for that one command."""
from __future__ import annotations

import base64
import logging
import os
import re
import subprocess
import threading
from pathlib import Path

import requests

log = logging.getLogger("rhweb.github")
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


# ------------------------------------------------------------------ the platform's own git commands (IN-9)
# A study's repository is written by model-made code, and these commands run outside the sandbox, some with the push
# credential. Git reads settings from four places and several of them name programs to run (hooks, core.fsmonitor,
# core.pager, core.sshCommand, alias.*, filter.*, diff.external, credential.helper, url.*.insteadOf, include.path ...).
# So: (1) the machine's and the user's settings are not read at all (GIT_CONFIG_NOSYSTEM, GIT_CONFIG_GLOBAL=/dev/null)
# and the environment is built from a short list; (2) the repository's own `.git/config` is reduced, before every
# command, to the few settings the platform itself writes (`GIT_LOCAL_KEYS`), with git's own parser, so a setting is
# never read differently here and there; (3) the single-valued settings that name a program are also overridden on the
# command line, which wins over the file; (4) the repository is named outright (`--git-dir`), so nothing is looked up
# in parent folders, and a `.git` that is a link or a file is refused. On macOS the sandbox also refuses a run any
# write to `.git/config` (rhweb/agent/backends.py), which closes the moment between (2) and the command.
GIT_ENV_INHERIT = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "TMPDIR", "TZ", "SSH_AUTH_SOCK",       # ssh: a plain git mirror over ssh
                   "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy",
                   "SSL_CERT_FILE", "SSL_CERT_DIR", "GIT_SSL_CAINFO",
                   "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")
GIT_OVERRIDES = ("core.hooksPath=/dev/null", "core.fsmonitor=false", "core.pager=cat", "core.editor=true", "core.sshCommand=ssh",
                 "core.askPass=", "core.attributesFile=/dev/null", "protocol.ext.allow=never", "commit.gpgSign=false",
                 "tag.gpgSign=false", "push.gpgSign=false", "submodule.recurse=false", "push.recurseSubmodules=no")
GIT_LOCAL_KEYS = re.compile(r"^(core\.(repositoryformatversion|filemode|bare|logallrefupdates|ignorecase|precomposeunicode|symlinks)"
                            r"|user\.(name|email)|remote\.origin\.(url|fetch)|branch\.[A-Za-z0-9._/-]+\.(remote|merge))$")
_clean: dict[str, tuple] = {}          # .git/config -> what it looked like when it was last found clean


def git_env(token: str | None, cwd: Path | None = None) -> dict:
    env = {k: os.environ[k] for k in GIT_ENV_INHERIT if k in os.environ}
    env.update({k: v for k, v in os.environ.items() if k.startswith("LC_")})
    env.update({"GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_ATTR_NOSYSTEM": "1",
                "GIT_OPTIONAL_LOCKS": "0"})
    if cwd is not None:
        env["GIT_CEILING_DIRECTORIES"] = str(Path(os.path.realpath(cwd)).parent)       # never a repository further up
    # the user's own credential helper (the keychain) is not asked: with a token the header below is the credential;
    # a plain https mirror that needs a stored login names its helper in RH_GIT_CREDENTIAL_HELPER
    keys = [("credential.helper", "")]
    if token:
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        keys.insert(0, ("http.https://github.com/.extraheader", f"AUTHORIZATION: basic {basic}"))
    elif os.environ.get("RH_GIT_CREDENTIAL_HELPER"):
        keys.append(("credential.helper", os.environ["RH_GIT_CREDENTIAL_HELPER"]))
    env["GIT_CONFIG_COUNT"] = str(len(keys))
    for i, (k, v) in enumerate(keys):
        env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"] = k, v
    return env


def _safe_value(key: str, value: str) -> bool:
    if "\n" in value or "\x00" in value:
        return False
    if key == "remote.origin.url":                  # no option, no remote helper (`ext::sh -c ...`)
        return bool(value) and not value.startswith("-") and "::" not in value
    if key == "remote.origin.fetch":
        return value == "+refs/heads/*:refs/remotes/origin/*"
    return True


def clean_config(gitdir: Path) -> list[str]:
    """Reduce a study repository's own settings to the ones the platform writes. Returns the names removed."""
    cfg, env = gitdir / "config", git_env(None)
    if (gitdir / "commondir").exists() or (gitdir / "commondir").is_symlink():
        raise GitHubError("the study's repository takes its settings from another folder (.git/commondir): refused")
    try:
        st = os.lstat(cfg)
        seen = (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_mode)
    except OSError:
        st, seen = None, None
    if seen is not None and _clean.get(str(cfg)) == seen:
        return []
    entries: list[tuple[str, str]] = []
    plain = st is not None and (st.st_mode & 0o170000) == 0o100000 and st.st_nlink == 1        # a file, not a link to one
    if plain:
        r = subprocess.run(["git", "config", "--file", str(cfg), "--no-includes", "--null", "--list"], cwd="/", env=env,
                           capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            raise GitHubError(f"the study's repository settings cannot be read: {(r.stderr or r.stdout).strip()[-200:]}")
        for item in r.stdout.split("\x00"):
            if item:
                key, _, value = item.partition("\n")
                entries.append((key, value))
    kept = [(k, v) for k, v in entries if GIT_LOCAL_KEYS.match(k) and _safe_value(k, v)]
    dropped = sorted({k for k, v in entries if (k, v) not in kept})
    if dropped or not plain:
        tmp = gitdir / f"config.rh-{os.getpid()}-{threading.get_ident()}"
        tmp.unlink(missing_ok=True)
        have = {k for k, _ in kept}
        for k, v in [(k, v) for k, v in (("core.repositoryformatversion", "0"), ("core.bare", "false")) if k not in have] + kept:
            w = subprocess.run(["git", "config", "--file", str(tmp), "--add", k, v], cwd="/", env=env, capture_output=True, text=True, timeout=60)
            if w.returncode != 0:
                tmp.unlink(missing_ok=True)
                raise GitHubError(f"the study's repository settings cannot be rewritten: {w.stderr.strip()[-200:]}")
        os.replace(tmp, cfg)
        log.warning("git: removed settings the platform did not write from %s: %s", cfg, ", ".join(dropped)[:400] or "(not a plain file)")
    st = os.lstat(cfg)
    _clean[str(cfg)] = (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_mode)
    return dropped


def git(args: list[str], cwd: Path, token: str | None = None, check: bool = True) -> subprocess.CompletedProcess:
    # The repository is writable by the study agent: neither its hooks nor its settings may run anything in the
    # platform's own (unsandboxed, token-carrying) git calls. See the note above `GIT_ENV_INHERIT`.
    cwd, where = Path(cwd), []
    gitdir = cwd / ".git"
    if gitdir.is_symlink() or (gitdir.exists() and not gitdir.is_dir()):
        raise GitHubError("the study's repository is not a plain one (.git is a link or a file): refused")
    if gitdir.is_dir():
        clean_config(gitdir)
        where = ["--git-dir", str(gitdir), "--work-tree", str(cwd)]
    cmd = ["git", *[x for o in GIT_OVERRIDES for x in ("-c", o)], *where, *args]
    r = subprocess.run(cmd, cwd=cwd, env=git_env(token, cwd), capture_output=True, text=True, timeout=300)
    if check and r.returncode != 0:
        raise GitHubError(f"git {' '.join(args[:2])} failed: {(r.stderr or r.stdout).strip()[-400:]}")
    return r


def git_bytes(args: list[str], cwd: Path, timeout: int = 120) -> subprocess.CompletedProcess:
    """`git` on a study with the same protections as `git`, returning bytes and never raising on a non-zero exit
    (archives, object reads). A repository that is not a plain one gives a failed result, not a run."""
    cwd, where = Path(cwd), []
    gitdir = cwd / ".git"
    if gitdir.is_symlink() or (gitdir.exists() and not gitdir.is_dir()):
        return subprocess.CompletedProcess(["git", *args], 128, b"", b"not a plain repository")
    if gitdir.is_dir():
        clean_config(gitdir)
        where = ["--git-dir", str(gitdir), "--work-tree", str(cwd)]
    cmd = ["git", *[x for o in GIT_OVERRIDES for x in ("-c", o)], *where, *args]
    return subprocess.run(cmd, cwd=cwd, env=git_env(None, cwd), capture_output=True, timeout=timeout)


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
