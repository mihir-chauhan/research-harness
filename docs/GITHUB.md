# GitHub and git: a mirror of the study, never its source

A study's code, results and paper live in the study's workspace on the platform. That copy is the
source. The person's repository (on GitHub, or on any git remote) is a backup and a place to read
the code. It is written by the platform and never read back.

| Piece | Code |
|---|---|
| Mirroring, the check for outside changes | `rhweb/mirror.py` |
| Sign-in, repository creation | `rhweb/github.py` |
| Where the platform mirrors | `rhweb/pipeline.py` (`Runner._push`), `rhweb/app.py` (publish) |
| Operator command | `rhweb mirror [project_id]` |
| Tests | `tests/test_mirror.py` |

## The model

1. **A seed starts a study.** The person signs in with GitHub and types an idea. The platform
   creates a private repository in **the person's own account** (`<login>/<study-slug>`).
2. **The agent develops on the platform.** All development happens in the study workspace
   (`<data dir>/workspaces/<login>/<slug>-<id>`), which is a git repository of its own. The agent
   has no GitHub credential and does not push.
3. **The platform mirrors.** After the scaffold, after every finished stage, after the final checks,
   after a revision and at submission, the platform pushes the workspace to the repository.
4. **Nothing comes back.** The platform never fetches, pulls, clones or merges from the repository.
   Reviewers read a copy made from the source snapshot stored at submission; re-execution runs a
   copy of the workspace; the published commit is the workspace's commit.

So a person can read, clone and fork their study's code, and cannot change what the study is.

## An outside change is rejected

Anyone with write access to the repository (its owner, above all) can push to it. That must never
change a result. Before every push the platform asks the remote which commit its `main` points at
(`git ls-remote`, which transfers no objects) and compares it with what it knows:

| The remote's `main` is | Meaning | What happens |
|---|---|---|
| the workspace's HEAD | in line | nothing to send |
| the commit the platform pushed last, or an older commit of the platform's own history | ours, behind | pushed |
| any other commit | **changed from outside** | rejected: `main` is overwritten with the workspace (forced push); the study's activity log names the rejected commit |
| an older commit than the one the platform pushed last | **moved back from outside** | set to the workspace again; logged |
| missing, though the platform pushed before | **removed from outside** | put back; logged |

After the push the platform reads the remote again and requires its `main` to be the workspace's
HEAD; otherwise the push counts as failed and is retried at the next stage.

What "the platform pushed last" is kept in the platform's database (`projects.mirror_state`), not in
the workspace: the agent can write the workspace, and must not be able to vouch for a commit.

The rejected commit is never downloaded. The platform knows its id and nothing else about it, so
nothing of an outside edit (a changed number, a different seed, an "improved" baseline) can reach
the workspace, a review copy or a paper. Other branches in the repository are left alone and are
never read.

`rhweb mirror` runs this check for every study now (or for one), prints what it found and repairs
it. Running it from cron or launchd closes the window between two stages:

```
rhweb mirror            # every study: "in line with the platform" | REPAIRED | COULD NOT BE WRITTEN
rhweb mirror <project>  # one study
```

## Source in plain git

The same rules hold for a remote that is not GitHub. Set a template in `platform.env`:

```
RH_GIT_MIRROR=/srv/git/{login}/{slug}-{id}.git          # a directory on this machine (created bare on first use)
RH_GIT_MIRROR=ssh://git@git.example.org/{login}/{slug}.git
```

`{login}`, `{slug}` and `{id}` are filled per study (reduced to letters, digits, dot, dash and
underscore). Every study is then mirrored there as well as to GitHub, or instead of it when the
person has no GitHub credential. Outside changes are detected and overwritten in the same way.
Credentials for an ssh or https remote are the host user's own (ssh key, credential helper); the
platform passes none.

## Signing in with GitHub: what is in place and what is not

In place:

- OAuth sign-in, both flows (`rhweb/github.py`): the redirect flow and the device flow.
- The person's token is stored encrypted (`users.token_enc`) and used only by the platform's own
  git and API calls. It is passed to git through the environment of that one command, never written
  to `.git/config`, never given to the agent or to a reviewer.
- Repository creation in the person's account, private by default; made public only when the person
  asks at submission and the last mirror succeeded.

Not in place yet (it needs the owner, in a browser):

1. **An OAuth app.** `RH_GITHUB_CLIENT_ID` is not set on the live site, so today the only sign-in is
   the owner's access code, and every study is mirrored to the account that is logged in with `gh`
   on the host (the owner's). Steps, about two minutes: docs/DEPLOY.md, "GitHub sign-in". With only
   the Client ID the device flow works, also behind a tunnel whose address changes.
2. **A stable address** for the one-click redirect flow (the callback URL must match the public URL).
   The device flow does not need it.
3. **Narrower permissions.** An OAuth app can only ask for `repo`, which is access to all of a
   person's repositories. A GitHub App with "Administration: write" and "Contents: write" limited to
   the repositories it creates would ask for less. It is a different sign-in and token model
   (installation tokens that expire after an hour) and is not built.
4. **Branch protection** on the mirror would refuse outside pushes at GitHub instead of undoing them
   afterwards. It needs a paid plan for private repositories, so the platform does not depend on it.

## Limits

- Between two checks the repository can hold an outside change. Nothing reads it, so no result can
  depend on it, but a visitor to the repository would see it until the next stage or the next
  `rhweb mirror`.
- The platform overwrites `main`. A person can make another branch the repository's default on GitHub, and a
  visitor then sees that branch first. Nothing reads it.
- A person can delete their repository. The study is unaffected; the next push fails and is logged
  (the platform does not recreate a repository a person deleted).
- The workspace's own `.git/config` is writable by the agent (file confinement, issue #2). The
  platform pushes to the URL it holds in its database, not to a remote named in that file, and runs
  git with hooks and fsmonitor disabled.
