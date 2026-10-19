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
   (`<data dir>/workspaces/<login>/<slug>-<id>`), which is a git repository of its own. By default
   the agent has no GitHub credential and does not push (see "A run signed in as its owner" for the
   other setting).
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
  to `.git/config`, never given to a reviewer, and given to the agent only with `RH_RUN_GITHUB=token`
  (below).
- Repository creation in the person's account, private by default; made public only when the person
  asks at submission and the last mirror succeeded.
- A sign-in that no longer works is found before a study is made or started, not when its repository
  cannot be created. Creating a study (`/start`, `POST /api/projects`) and starting a run
  (`POST /api/projects/<id>/start`) first ask GitHub (`GET /user`). A 401, or a 403 that is not a rate
  limit, drops the token and ends the account's sessions; the person is sent to
  `/login?error=github_expired` and comes back to where they were (a seed typed on the home page is kept
  and starts after the sign-in). A GitHub that cannot be reached does not block the start. Tokens that
  expire (`expires_in` with a `refresh_token`, GitHub App user tokens) keep `users.token_expires` and an
  encrypted `users.refresh_enc`; an expired one is renewed, and a refused renewal counts as a refused
  token. A token refused once the run has begun (the repository step checks again) ends that run with
  "sign in with GitHub again", nothing charged, and the study page offers the sign-in. Google and email
  accounts never meet this check; when the platform's own account is refused, the run says it is on
  the site's side.

## A run signed in as its owner (`RH_RUN_GITHUB=token`)

Off by default. With it on, each run (study or revision) gets its owner's GitHub login for the time
it runs (`rhweb/agent/gitcred.py`, tests in `tests/test_gitcred.py`):

| What | How |
|---|---|
| Whose login | The token GitHub gave that study's owner at sign-in. Never another account's, never the server's own `gh` login: a study started from the owner's access-code session gets none |
| Where it is | `<data dir>/cred/<project id>/`: the token (mode 0600) and a credential helper, made when the agent starts |
| How git finds it | The run's environment names the helper (`GIT_CONFIG_*`, `credential.https://github.com.helper`, `useHttpPath`). The token is not in the environment, in `.git/config` or in any argument |
| What it answers for | `https://github.com/<owner>/<repo>` of this study. Any other repository, host or protocol gets nothing from the helper |
| Other runs | Cannot read it: the macOS sandbox opens the folder to this run only. No login is handed out, and the activity log says why, on a host without that guard (Linux today; giving the folder to the study's Unix user is planned with PR #50 and not written) and on a site whose review panel has a seat outside that guard (the `openai:` seat runs in codex's own sandbox, which does not refuse the data folder: take it off `RH_REVIEW_PANEL` and `RH_REVIEW_CHAIR` to use this setting) |
| Other helpers | The run's git is told to forget every other credential helper (keychain, cache, `gh`), so a push that worked does not store the token anywhere else |
| When it goes | When the agent has finished (a study) or the revision run ends, however that happens: the token is overwritten and the folder removed. Folders a dead server left are removed at start-up, which assumes one server per data folder |
| The repository | Still created by the platform, in the owner's account, before the agent starts. The agent pushes commits; it does not create or delete repositories |
| The mirror | Unchanged. The platform's copy stays the source: a push by the agent of the study's own commits is "in line" or "behind", anything else on `main` is overwritten at the next stage. A commit the agent pushed and then amended or rebased away is no longer part of the history, so the log reports it as changed from outside |
| How the agent pushes | `git push https://github.com/<owner>/<repo>.git HEAD:main` (the prompt says so). The workspace has no `origin` remote and the run cannot add one |

What it does not do, and why it is off by default:

- **The token is not short-lived and not limited to one repository.** An OAuth app's token does not
  expire and `repo` is the narrowest scope that can create and push a private repository; it reaches
  every repository of the person. The helper only answers for one repository, but the run can read
  the token file, and a study agent reads web pages and papers. A run that is talked into sending
  the token somewhere has handed over the person's GitHub account, not one repository, until the
  person revokes it. Only the copy in the run's folder is short-lived.
- **Fixing that needs a GitHub App** (item 3 below): a token minted per run, limited to that one
  repository with "Contents: write", which GitHub itself expires after an hour. The folder, the
  helper and the wipe stay as they are; only where the token comes from changes
  (`gitcred.issue`). It needs the owner to register the app in a browser.
- The agent's transcript (`<data dir>/logs/`, never published) would hold the token if the agent
  printed it. Exclude `cred/` from backups of the data folder.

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

## Accounts without GitHub (Google sign-in)

GitHub stays the first way in. The second is **Continue with Google** (`rhweb/google.py`, OpenID Connect web flow
with state, nonce and PKCE; scopes `openid email profile` only). It sits behind the same access-code door as GitHub.

- **The account is the Google `sub`**, kept in `users.ext_id` with `users.provider = 'google'`; never the email
  address. Its login here is the address's name plus `--g` (`ada--g`, then `ada--g2`): GitHub never gives a login
  with `--`, so a Google account and a GitHub account cannot share a row, and a GitHub sign-in that ever met a
  Google row is refused (409).
- **Repositories live on the platform's GitHub account** (`RH_HOSTED_GITHUB_OWNER`, a user or an organisation;
  today `stemma-pub`) as `<owner>/<prefix><login>-<slug>`, private, created and mirrored exactly like a GitHub
  user's. The token (`RH_HOSTED_GITHUB_TOKEN`, scopes `repo` and `delete_repo`) reaches every hosted repository, so
  it is **never handed to a run** (`HostedGitHub.shared`, checked in `Runner._credential`); the platform mirrors.
  Without the two settings a Google account's studies keep a local repository only.
- The paper's author block names no `github.com/<login>` for such an account; commits are made as
  `<login>@users.noreply.stemma.pub`.
- Deleting the account deletes its hosted repositories, except one behind a paper the person chose to keep public.
- Settings: `RH_GOOGLE_CLIENT_ID`, `RH_GOOGLE_CLIENT_SECRET` (the OAuth web client in the Google Cloud project
  `stemma-sign-in` of stemmapub@gmail.com; redirect URIs `https://stemma.pub/auth/google/callback` and
  `https://staging.stemma.pub/auth/google/callback`), `RH_HOSTED_GITHUB_OWNER`, `RH_HOSTED_GITHUB_TOKEN`,
  `RH_HOSTED_GITHUB_PREFIX` (`staging-` on staging).
- Tests: `tests/test_google.py`.

### Email and a PIN

The third way in (`rhweb/emailpin.py`, `/auth/email`): a 6-digit PIN mailed to the address, typed back in six boxes.
With invitations on, a new account uses **the address its invitation went to** (shown, not editable); an existing
email account types its own address. The page answers the same whether or not an address has an account. The PIN is
kept only as a keyed hash, works once for 10 minutes, dies after 5 wrong tries, and a new one can be sent after a
minute (5 an hour per address, plus per-address-of-the-visitor budgets). The account is `provider='email'`,
`ext_id=<address>`, login `<name>--e`; its repositories are hosted like a Google account's. Needs mail
(`RH_RESEND_API_KEY` or SMTP and `RH_MAIL_FROM`). Tests: `tests/test_emailpin.py`.
