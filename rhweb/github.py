"""GitHub: sign-in (OAuth web flow and device flow), repository creation, and mirroring a workspace
(the repository is a mirror of the platform's copy and is never read back: rhweb/mirror.py, docs/GITHUB.md).

Tokens never go into .git/config or a process argument list: pushes pass the credential through
GIT_CONFIG_* environment variables for that one command."""
from __future__ import annotations

import base64
import logging
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path

import requests

log = logging.getLogger("rhweb.github")
API = "https://api.github.com"
SCOPES = "repo read:user"


class GitHubError(RuntimeError):
    pass


class GitHubAuthError(GitHubError):
    """GitHub refused the token itself (revoked, expired, or without the rights the sign-in asked for): only a new
    sign-in with GitHub helps. A rate limit is not this: it passes."""


def _refused(r) -> bool:
    """Whether a GitHub answer says the token is no good: 401, or a 403 that is not a rate limit."""
    if r.status_code == 401:
        return True
    if r.status_code != 403:
        return False
    body = (r.text or "")[:2000].lower()
    return r.headers.get("x-ratelimit-remaining") != "0" and "rate limit" not in body and "abuse" not in body


def _raise(r, what: str) -> None:
    if _refused(r):
        raise GitHubAuthError(f"{what}: GitHub refused the sign-in ({r.status_code})")
    raise GitHubError(f"{what}: {r.status_code} {r.text[:200]}")


class GitHub:
    """Thin client. `token` is the signed-in user's OAuth token (or this machine's `gh` token for
    the dev sign-in)."""

    def __init__(self, token: str):
        self.token = token

    def _h(self) -> dict:
        return {"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "research-harness-platform"}

    user_timeout = 30

    def user(self) -> dict:
        r = requests.get(f"{API}/user", headers=self._h(), timeout=self.user_timeout)
        if r.status_code != 200:
            if _refused(r):
                raise GitHubAuthError(f"GitHub /user returned {r.status_code}")
            raise GitHubError(f"GitHub /user returned {r.status_code}")
        return r.json()

    def check(self) -> bool | None:
        """Whether the token still works (GET /user): True, False when GitHub refuses it (revoked or expired: sign in
        again), None when GitHub could not be asked (down, slow, rate-limited), which is not held against the person."""
        self.user_timeout = 10                  # a start waits on this: a slow GitHub counts as unreachable
        try:
            self.user()
            return True
        except GitHubAuthError:
            return False
        except (GitHubError, requests.RequestException, ValueError):
            return None
        finally:
            self.user_timeout = type(self).user_timeout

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
            _raise(r, f"could not create repository {cand!r}")
        raise GitHubError(f"could not find a free repository name for {name!r}")

    def set_private(self, full_name: str, private: bool) -> None:
        r = requests.patch(f"{API}/repos/{full_name}", headers=self._h(), timeout=30, json={"private": private})
        if r.status_code != 200:
            _raise(r, f"could not change visibility of {full_name}")

    def push(self, workspace: Path, clone_url: str, branch: str = "main") -> None:
        git_push(workspace, clone_url, self.token, branch)

    def mirror(self, workspace: Path, clone_url: str, expected: str | None = None, branch: str = "main") -> dict:
        """Make the repository's branch equal to the workspace, rejecting anything put there from outside
        (rhweb/mirror.py: the repository is a mirror, the platform's copy is the source)."""
        from . import mirror
        return mirror.sync(workspace, clone_url, token=self.token, expected=expected, branch=branch)


HOSTED_PROVIDERS = ("google", "email")         # accounts that signed in without GitHub: their repositories are the platform's


class HostedGitHub(GitHub):
    """The platform's own GitHub account (or organisation), for a person who signed in without GitHub (rhweb/google.py):
    each of their studies gets a private repository there, named after the person's login and the study
    (`<owner>/<login>-<slug>`), so the code, the results and the paper are kept and versioned as for everyone else.
    `shared` is the mark the runner looks for: this token reaches every hosted repository, so it is never handed to a
    run (rhweb/pipeline.py: `_credential`); the platform mirrors, as with RH_RUN_GITHUB=platform."""
    shared = True

    def __init__(self, token: str, owner: str, login: str, prefix: str = ""):
        super().__init__(token)
        self.owner, self.login, self.prefix = owner, login, prefix
        self._org: bool | None = None

    def is_org(self) -> bool:
        if self._org is None:
            r = requests.get(f"{API}/users/{self.owner}", headers=self._h(), timeout=30)
            if r.status_code != 200:
                raise GitHubError(f"the platform's GitHub account {self.owner!r} cannot be read ({r.status_code})")
            self._org = r.json().get("type") == "Organization"
        return self._org

    def repo_name(self, name: str) -> str:
        return f"{self.prefix}{self.login}-{name}"[:90].strip("-.")

    def create_repo(self, name: str, description: str = "", private: bool = True) -> dict:
        """Create <owner>/<login>-<name>, private (the owner may make it public when the paper is submitted, as anyone
        may); if the name is taken, <login>-<name>-2 ... Returns the repo JSON."""
        url = f"{API}/orgs/{self.owner}/repos" if self.is_org() else f"{API}/user/repos"
        base = self.repo_name(name)
        for i in range(1, 8):
            cand = base if i == 1 else f"{base}-{i}"
            r = requests.post(url, headers=self._h(), timeout=30,
                              json={"name": cand, "description": description[:340], "private": private, "auto_init": False})
            if r.status_code == 201:
                j = r.json()
                if (j.get("owner") or {}).get("login", "").lower() != self.owner.lower():      # the token is not the platform's account
                    raise GitHubError(f"the repository was made under {j.get('full_name')!r}, not under {self.owner!r}: check RH_HOSTED_GITHUB_TOKEN")
                return j
            if r.status_code == 422 and "already exists" in r.text:
                continue
            _raise(r, f"could not create repository {cand!r}")
        raise GitHubError(f"could not find a free repository name for {base!r}")

    def delete_repo(self, full_name: str) -> bool:
        """Remove a hosted repository (the person deleted their account). Only one under the platform's account and
        named after this person; False when GitHub refused (the token may have no right to delete)."""
        owner, _, name = (full_name or "").partition("/")
        if owner.lower() != self.owner.lower() or not name.lower().startswith(f"{self.prefix}{self.login}-".lower()):
            return False
        r = requests.delete(f"{API}/repos/{full_name}", headers=self._h(), timeout=30)
        return r.status_code in (204, 404)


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


class _NotPlain(GitHubError):
    pass


def _prepare(args: list[str], cwd: Path, token: str | None) -> tuple[list[str], Path, dict, list[str]]:
    """-> (command, directory, environment, the git arguments as run) for one git call of the platform's."""
    cwd = Path(cwd)
    jailed = _study_jail(args, cwd, token)
    args, cwd = _from_clean_copy(args, cwd)
    cwd, where = Path(cwd), []
    gitdir = cwd / ".git"
    if gitdir.is_symlink() or (gitdir.exists() and not gitdir.is_dir()):
        raise _NotPlain("the study's repository is not a plain one (.git is a link or a file): refused")
    if gitdir.is_dir():
        if not jailed:                      # as the study's user the config is the study's own business; the platform
            clean_config(gitdir)            # (root there) neither reads nor rewrites it
        where = ["--git-dir", str(gitdir), "--work-tree", str(cwd)]
    env = git_env(token, cwd)
    # safe.directory: in the container the platform is root and the study's files belong to the study's user.
    # http.proxy: a proxy comes from this server's environment or not at all, never from a file (an empty value also
    # switches off the environment's, so it is given only when the environment names none).
    extra = ["safe.directory=*", "http.sslVerify=true"] + ([] if any(k.lower().endswith("_proxy") for k in env) else ["http.proxy="])
    if jailed:                              # the agent's own programs may run here: nothing of the server's goes along
        from .agent import backends
        env = backends._Env(env)
        env.explicit = set(env)             # every name in it was chosen by `git_env`; the deny patterns still apply
        env = backends._claude_env(env)
    return jailed + ["git", *[x for o in (*GIT_OVERRIDES, *extra) for x in ("-c", o)], *where, *args], cwd, env, args


def git(args: list[str], cwd: Path, token: str | None = None, check: bool = True) -> subprocess.CompletedProcess:
    """One of the platform's own git commands, on a study's repository or a folder of the platform's.

    The study's repository is writable by the study agent: neither its hooks nor its settings may run anything in the
    platform's own (unsandboxed, token-carrying) git calls. See the note above `GIT_ENV_INHERIT` for the Mac. In the
    container no call here reads the agent's config as the platform at all: what stays in the study's directory runs
    as the study's user (`_study_jail`), and a call to a git host leaves from a copy the platform owns (`_from_clean_copy`)."""
    cmd, cwd, env, args = _prepare(args, cwd, token)
    r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=300)
    if check and r.returncode != 0:
        raise GitHubError(f"git {' '.join(args[:2])} failed: {(r.stderr or r.stdout).strip()[-400:]}")
    return r


def study_git(args: list[str], cwd: Path, *, timeout: int = 120, text: bool = False) -> subprocess.CompletedProcess:
    """`git` on a study with the same protections as `git`, returning its output as it is (bytes unless `text`) and
    never raising on a non-zero exit (`archive`, `ls-files`, `cat-file`). A repository that is not a plain one gives a
    failed result, not a run. In the container: as the study's user with none of the server's secrets, because even
    these run programs the repository's config names (`git archive` applies its filters)."""
    try:
        cmd, cwd, env, _ = _prepare(list(args), cwd, None)
    except _NotPlain:
        return subprocess.CompletedProcess(["git", *args], 128, "" if text else b"", "not a plain repository" if text else b"not a plain repository")
    return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=text, timeout=timeout)


def git_bytes(args: list[str], cwd: Path, timeout: int = 120) -> subprocess.CompletedProcess:
    """`study_git` under its earlier name."""
    return study_git(args, cwd, timeout=timeout)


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


class OAuthToken(str):
    """An access token, with what GitHub said about its life: `expires_at` (epoch seconds) and a `refresh_token` when the
    app's tokens expire (GitHub App user tokens); both None for a classic OAuth app's token, which lives until revoked."""
    expires_at: float | None = None
    refresh_token: str | None = None


def oauth_token(j: dict) -> OAuthToken | None:
    import time
    if not isinstance(j, dict) or not j.get("access_token"):
        return None
    tok = OAuthToken(j["access_token"])
    try:
        tok.expires_at = time.time() + int(j["expires_in"]) if j.get("expires_in") else None
    except (TypeError, ValueError):
        tok.expires_at = None
    tok.refresh_token = j.get("refresh_token") or None
    return tok


def oauth_exchange(client_id: str, client_secret: str, code: str, redirect_uri: str) -> str:
    r = requests.post("https://github.com/login/oauth/access_token", headers={"Accept": "application/json"}, timeout=30,
                      data={"client_id": client_id, "client_secret": client_secret, "code": code, "redirect_uri": redirect_uri})
    tok = oauth_token(r.json()) if r.status_code == 200 else None
    if not tok:
        raise GitHubError("GitHub did not return an access token")
    return tok


def refresh(client_id: str, client_secret: str, refresh_token: str) -> OAuthToken:
    """A new access token for an expiring one. GitHubAuthError when GitHub will not give one (the refresh token is
    spent, expired or revoked): the person signs in again."""
    try:
        r = requests.post("https://github.com/login/oauth/access_token", headers={"Accept": "application/json"}, timeout=30,
                          data={"client_id": client_id, "client_secret": client_secret, "grant_type": "refresh_token",
                                "refresh_token": refresh_token})
        if r.status_code >= 500:
            raise GitHubError(f"GitHub could not renew the sign-in now ({r.status_code})")
        tok = oauth_token(r.json()) if r.status_code == 200 else None
    except (requests.RequestException, ValueError) as e:
        raise GitHubError(f"GitHub could not be asked for a new token: {e}") from None
    if not tok:
        raise GitHubAuthError("GitHub refused to renew the sign-in")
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
