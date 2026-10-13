"""A run's own GitHub login: the study owner's token, inside that one run, for that one repository.

Off by default (`RH_RUN_GITHUB=platform`): the agent has no GitHub credential, and the platform creates the
repository in the person's account and mirrors the workspace there (docs/GITHUB.md). With `RH_RUN_GITHUB=token`
the run can push to its repository itself, as the person:

- the token is the one GitHub gave the study's owner at sign-in, never another account's and never the server's
  own `gh` login (a study started from the owner's access-code session gets none);
- it is written to a folder made for this run (`<data dir>/cred/<project id>/`), which the run may read and no
  other run may: the macOS sandbox refuses the data folder to every run except its own folders. A host with no
  such guard hands out no login, and neither does a site whose review panel has a seat that runs outside that
  guard (`Runner._credential`). With a Unix user per study (PR #50, not wired to this yet) the folder would
  belong to that user;
- git gets it through a credential helper named in the run's environment (`GIT_CONFIG_*`), not through
  `.git/config`, a process argument or an environment variable holding the token; the helper answers for
  `https://github.com/<owner>/<repo>` of this study and for nothing else;
- when the agent has finished (and at the latest when the run ends, however it ends) the token is overwritten and
  the folder removed; folders a dead server left are removed at start (one server per data folder).

What this does not do: the token itself is the one GitHub issued at sign-in. With an OAuth app it does not expire
and its `repo` scope reaches every repository of the person, so a run that reads the token file holds more than
its own repository until the person signs in again or revokes it. Only the copy is short-lived. A token that is
itself short-lived and limited to one repository needs a GitHub App (docs/GITHUB.md)."""
from __future__ import annotations

import logging
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("rhweb.agent")
MODES = ("platform", "token")
FULL_NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")
SAFE_PATH = re.compile(r"^[A-Za-z0-9_./+@:,=-]+$")     # the helper's path goes through git's shell: nothing that needs quoting
HELPER = """#!/bin/sh
# git credential helper of one run: answers for this study's repository on github.com, and for nothing else
[ "$1" = get ] || exit 0
proto= host= path=
while IFS='=' read -r k v; do
  case "$k" in protocol) proto=$v ;; host) host=$v ;; path) path=$v ;; esac
done
[ "$proto" = https ] && [ "$host" = github.com ] || exit 0
case "$path" in '{repo}'|'{repo}.git') ;; *) exit 0 ;; esac
printf 'username=x-access-token\\npassword=%s\\n' "$(cat '{token}')"
"""


def mode(settings) -> str:
    m = str(getattr(settings, "run_github", "platform") or "platform").strip().lower()
    return m if m in MODES else "platform"      # an unknown value never hands out a token (load_settings refuses it)


def root(settings) -> Path:
    return Path(settings.data_dir) / "cred"


@dataclass
class RunCredential:
    dir: Path
    repo: str                                   # owner/name: the only repository the helper answers for

    def env(self) -> dict:
        """What the run's environment gets: where git finds the helper. The token is not in it."""
        # The empty helper first: it drops every helper git has from the machine's and the user's settings (the
        # keychain, a cache, `gh`). After a push that worked git tells each helper it knows to keep the login; the
        # only one it may know here is the run's own, which keeps nothing.
        keys = [("credential.helper", ""),
                ("credential.https://github.com.helper", ""),
                ("credential.https://github.com.helper", str(self.dir / "helper")),
                ("credential.https://github.com.useHttpPath", "true")]
        env = {"GIT_CONFIG_COUNT": str(len(keys)), "GIT_TERMINAL_PROMPT": "0", "RH_GITHUB_REPO": self.repo}
        for i, (k, v) in enumerate(keys):
            env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"] = k, v
        return env

    @property
    def url(self) -> str:
        return f"https://github.com/{self.repo}.git"

    def close(self) -> None:
        """The run is over: the token is overwritten, then the folder goes."""
        wipe(self.dir)


def wipe(d: Path) -> None:
    tok = d / "token"
    try:
        if tok.is_file() and not tok.is_symlink():
            n = tok.stat().st_size
            with open(tok, "r+b") as f:
                f.write(b"\0" * n)
                f.flush()
                os.fsync(f.fileno())
    except OSError:
        pass
    shutil.rmtree(d, ignore_errors=True)
    if d.exists():
        log.error("a run's credential folder could not be removed: %s", d)


def issue(settings, project_id: str, token: str | None, repo: str | None) -> RunCredential | None:
    """The credential of one run, or None: the mode is `platform`, the owner has no token, there is no repository,
    or the folder cannot be made safely here (said in the log; the run then goes on without a login, as before)."""
    if mode(settings) != "token" or not token or not repo:
        return None
    if (not FULL_NAME.fullmatch(repo) or repo.split("/")[1] in (".", "..") or not re.fullmatch(r"[A-Za-z0-9_]{1,64}", str(project_id))
            or "\n" in token or "\r" in token):
        log.warning("run %s gets no GitHub login: its repository name, id or token is not one a credential can be made for", project_id)
        return None
    d = root(settings) / project_id
    if not SAFE_PATH.fullmatch(str(d)):
        log.warning("run %s gets no GitHub login: the data folder's path has characters a credential helper cannot be named with", project_id)
        return None
    try:
        root(settings).mkdir(mode=0o700, exist_ok=True)
        os.chmod(root(settings), 0o700)
        wipe(d)                                 # a folder of this study that an earlier run left
        d.mkdir(mode=0o700)
        fd = os.open(d / "token", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(token)
        fd = os.open(d / "helper", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700)
        with os.fdopen(fd, "w") as f:
            f.write(HELPER.format(repo=repo, token=d / "token"))
    except OSError as e:
        wipe(d)
        log.warning("run %s gets no GitHub login: its credential folder could not be written (%s)", project_id, e)
        return None
    return RunCredential(d, repo)


def sweep(settings) -> int:
    """Remove every run's credential folder (at start-up: no run is going, so none is in use)."""
    n = 0
    r = root(settings)
    if r.is_dir() and not r.is_symlink():
        for d in r.iterdir():
            wipe(d) if d.is_dir() and not d.is_symlink() else d.unlink(missing_ok=True)
            n += 1
    return n
