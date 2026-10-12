"""The study repository on a git host is a mirror of the platform's copy, never a source (docs/GITHUB.md).

The agent develops in the study workspace on the platform. After every stage the platform pushes that
workspace to the person's repository (GitHub, or any git remote: `RH_GIT_MIRROR`). Nothing is ever
fetched, pulled or merged from the remote: what reviewers read, what is re-executed and what is
published all come from the platform's copy.

Before each push the platform asks the remote what its branch points at (`git ls-remote`, which
transfers no objects). If that is a commit the platform did not put there, somebody changed the
repository from outside: the change is rejected, the branch is overwritten with the platform's copy,
and the study's activity log says so. A branch that was deleted is put back. Other branches are
left alone and are never read.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from . import blind
from .github import GitHubError, git

BRANCH = "main"


class MirrorError(GitHubError):
    """The mirror could not be brought in line with the platform's copy."""


def remote_heads(ws: Path, url: str, token: str | None = None) -> dict[str, str]:
    """{branch: commit} of the remote, from `git ls-remote --heads` (no objects are transferred)."""
    try:
        r = git(["ls-remote", "--heads", url], ws, token=token, check=False)
    except (subprocess.TimeoutExpired, OSError) as e:
        raise MirrorError(f"the mirror did not answer: {type(e).__name__}") from None
    if r.returncode != 0:
        raise MirrorError(f"the mirror could not be read: {blind.tail(r.stderr or r.stdout, 300)}")
    heads = {}
    for line in r.stdout.splitlines():
        sha, _, ref = line.partition("\t")
        if ref.startswith("refs/heads/") and re.fullmatch(r"[0-9a-f]{40,64}", sha.strip()):
            heads[ref[len("refs/heads/"):]] = sha.strip()
    return heads


def _ours(ws: Path, sha: str) -> bool:
    """Whether `sha` is a commit of the platform's own history (HEAD or one of its ancestors). A commit the
    workspace does not hold is not ours: nothing is fetched to find out more."""
    if git(["cat-file", "-e", f"{sha}^{{commit}}"], ws, check=False).returncode != 0:
        return False
    return git(["merge-base", "--is-ancestor", sha, "HEAD"], ws, check=False).returncode == 0


def sync(ws: Path, url: str, *, token: str | None = None, expected: str | None = None, branch: str = BRANCH) -> dict:
    """Make `branch` of the remote equal to the workspace's HEAD, whatever the remote holds.

    `expected` is the commit the platform pushed last time (None when it has no record). The remote's
    branch is foreign when it points at a commit that is neither that one nor part of the platform's
    history; it was moved back when it points at a commit older than the one the platform pushed last;
    it was removed when the platform pushed before and the branch is gone.
    -> {"sha": HEAD, "pushed": bool, "tampered": bool, "rejected": foreign commit | None,
        "moved_back": the older commit | None, "restored": bool (the branch had been deleted), "other_branches": [...]}"""
    ws = Path(ws)
    r = git(["rev-parse", "--verify", "-q", "HEAD^{commit}"], ws, check=False)
    local = r.stdout.strip() if r.returncode == 0 else ""
    if not local:
        raise MirrorError("the study has no commit to mirror")
    heads = remote_heads(ws, url, token)
    remote = heads.get(branch)
    restored = remote is None and bool(expected)
    foreign = remote is not None and remote not in (local, expected) and not _ours(ws, remote)
    moved_back = (remote is not None and not foreign and bool(expected) and remote not in (local, expected)
                  and git(["merge-base", "--is-ancestor", remote, expected], ws, check=False).returncode == 0)
    pushed = False
    if remote != local:
        # forced on purpose: the platform's copy wins over anything the remote holds
        try:
            r = git(["push", "--force", url, f"HEAD:refs/heads/{branch}"], ws, token=token, check=False)
        except (subprocess.TimeoutExpired, OSError) as e:
            raise MirrorError(f"git push did not finish: {type(e).__name__}") from None
        if r.returncode != 0:
            raise MirrorError(f"git push failed: {blind.tail(r.stderr or r.stdout, 300)}")
        pushed = True
        after = remote_heads(ws, url, token).get(branch)
        if after != local:
            raise MirrorError(f"the mirror does not hold the platform's commit after the push ({after or 'no branch'} instead of {local})")
    return {"sha": local, "pushed": pushed, "tampered": foreign or restored or moved_back, "rejected": remote if foreign else None,
            "moved_back": remote if moved_back else None, "restored": restored,
            "other_branches": sorted(h for h in heads if h != branch)}


# ------------------------------------------------------------------ plain git remotes
def plain_url(settings, login: str, slug: str, pid: str) -> str | None:
    """The study's mirror on a plain git remote, from the template RH_GIT_MIRROR (`{login}`, `{slug}`, `{id}`), or None.
    The names are reduced to letters, digits, dot, dash and underscore before they are filled in."""
    template = str(getattr(settings, "git_mirror", "") or "").strip()
    if not template:
        return None
    clean = lambda v: re.sub(r"[^A-Za-z0-9._-]+", "-", str(v or "")).strip(".-") or "x"
    return template.replace("{login}", clean(login)).replace("{slug}", clean(slug)).replace("{id}", clean(pid))


def is_local(url: str) -> bool:
    return "://" not in url and not re.match(r"^[\w.-]+@[\w.-]+:", url)


def ensure_local(url: str) -> None:
    """A mirror that is a directory on this machine is created (bare) the first time it is used."""
    p = Path(url).expanduser()
    if not p.exists():
        p.mkdir(parents=True)
        git(["init", "-q", "--bare", "--initial-branch", BRANCH, str(p)], p)


# ------------------------------------------------------------------ a project's mirrors
def describe(result: dict, where: str) -> str | None:
    """The line for the study's activity log when the mirror had been changed from outside, else None."""
    if result.get("rejected"):
        return (f"The repository {where} was changed outside the platform (commit {result['rejected'][:10]} on {BRANCH} is not "
                f"the platform's). The platform's copy is the source: the change was rejected and the repository was overwritten.")
    if result.get("moved_back"):
        return (f"The branch {BRANCH} of the repository {where} had been moved back to an older commit ({result['moved_back'][:10]}) "
                f"outside the platform. It was set to the platform's copy again.")
    if result.get("restored"):
        return f"The branch {BRANCH} of the repository {where} had been removed. It was put back from the platform's copy."
    return None


def mirror_project(db, settings, pid: str, ws: Path, gh, clone_url: str | None) -> bool:
    """Bring every mirror of a study in line with its workspace: the person's GitHub repository (`gh`, `clone_url`)
    and the plain git remote, when one is configured. A change made from outside is rejected and logged. Returns
    False when a mirror could not be written (the next call tries again); it never raises for a remote's failure."""
    p = db.project(pid) or {}
    state = dict(p.get("mirror_state") or {})
    targets: list[tuple[str, str, object]] = []
    if gh and clone_url:
        targets.append((clone_url, re.sub(r"\.git$", "", clone_url), gh))
    plain = plain_url(settings, _login(db, p), p.get("slug") or "", pid)
    if plain:
        targets.append((plain, "on the git remote", None))
    ok = True
    for url, where, client in targets:
        try:
            if client is not None:
                result = client.mirror(ws, url, expected=state.get(url))
            else:
                if is_local(url):
                    ensure_local(url)
                result = sync(ws, os.path.expanduser(url) if is_local(url) else url, expected=state.get(url))
        except (GitHubError, subprocess.TimeoutExpired, OSError) as e:      # a mirror that cannot be reached never fails the study
            ok = False
            db.event(pid, "log", f"push failed (will retry): {str(e)[:200]}")
            continue
        note = describe(result, where)
        if note:
            db.event(pid, "log", note, "repo")
        if result.get("sha") and state.get(url) != result["sha"]:
            state[url] = result["sha"]
            db.update_project(pid, mirror_state=state)
    return ok


def _login(db, project: dict) -> str:
    u = db.one("SELECT login FROM users WHERE id=?", (project.get("user_id"),)) if project.get("user_id") else None
    return (u or {}).get("login") or "user"
