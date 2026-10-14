# Security: what is defended, and what is not

No site is unhackable. This page lists what the platform does about each kind of attack, the
settings behind it, and the risks that remain. The code is in `rhweb/security.py`; every attack that
worked against a staging copy before these defences is a test in `tests/test_security.py`.

## What each defence stops

| Attack | Defence |
|---|---|
| Guessing the owner's access code | The code is short (six letters, about 27 bits), so the limits carry the weight: at 200 guesses a day from everyone together, guessing it takes on the order of a thousand years. 8 wrong tries per address per 15 minutes, and for all addresses together 40 per 15 minutes and 200 per day: past either, the code is not checked for anyone until the window has passed (`access_code_locked_for_everyone` in the log), so changing address buys no guesses. The address is the one the server saw (through the tunnel: the one Cloudflare reports); headers a client types (`CF-Connecting-IP`, `X-Forwarded-For`) are ignored, and a caller on this machine that types its own `X-Forwarded-For` is counted as this machine |
| Guessing an invitation code, or an approval link | A code has about 59 bits and an approval token 256; both are stored as SHA-256, work once, and run out after 30 days. 8 tries per address and per account in 15 minutes, signed in only (`invitation_code_locked` in the log) |
| Using the invitation form to mail strangers | An address is sent one confirmation, ever (`access_requests.acked_ts`; a send the provider refused is tried again when the address next asks); one address is acknowledged at most 4 times a day and the site sends `RH_MAIL_DAILY` (90) acknowledgements, with invitations and the owner's notes counted apart so a flood cannot stop them; the text sent is fixed, and what the visitor typed goes only to the owner. An address or subject with a line break in it is refused or flattened; links in mails come from `RH_PUBLIC_URL` only |
| Flooding | Per-address request budgets (`RH_RATE_READ`, `RH_RATE_WRITE`), 100 kB body limit, same address rule as above |
| Stolen or copied session cookie | Sessions live in the database (`sessions`, hashed ids). Signing out deletes the session, so a copy of the cookie stops working. Sessions end after 30 idle days or 90 days. A new session id is issued at every sign-in. Cookie: HttpOnly, SameSite=Lax, Secure over https |
| Cross-site requests (CSRF) | Every state-changing route refuses a request whose `Origin`, `Sec-Fetch-Site` or `Referer` names another site. JSON routes accept only `application/json`. A cross-site link cannot sign anyone out |
| Script injection (XSS) | Templates escape everything; the scripts build text nodes, never HTML; a content security policy with a per-response nonce allows no inline script. Links built from stored data are `http(s)` only. The API explorer (a third-party script, served from this site's own `/static/vendor` at an exact version, no CDN) runs in a sandboxed page with no cookies and no same-site rights. Text a model wrote is stored and served without control characters, and is escaped where the site writes XML or Markdown around it |
| SQL injection | Every value is a bound parameter; column names come from code |
| Reading files off the server | Paper files are looked up by a fixed name table. A study's workspace is written by model-made code, so the server reads or serves a file from it only when it is a real file inside the workspace (never a link out of it, symbolic or hard, nor a file reached through a linked folder); the same rule applies to every file copied when a paper is published, and the platform's own report files are written as new files moved into place, never through a name the agent left there |
| Open redirect, host header tricks | After sign-in the browser goes to a path on this site only. Links use `RH_PUBLIC_URL`; without one, a host header is used only if it looks like a host |
| One account using up the machine | Per account, per 24 hours: `RH_DAILY_STUDIES` (3), `RH_DAILY_CHATS` (60), `RH_DAILY_REVISIONS` (6); at most `RH_MAX_ACTIVE_STUDIES` (2) at work at once (a draft waiting for its owner is not counted). Rewriting a brief counts as a question. The owner's access-code session and `RH_QUOTA_EXEMPT` logins are not limited |
| Free credits | The no-card top-up is off with a model backend unless `RH_TEST_CHECKOUT=1`, and then limited to `RH_DAILY_CHECKOUTS` (2) a day. Its credits count as paid, so it closes for everyone but the owner's session once a GPU host is connected: and it is closed whenever Stripe is on. No amount of credits opens a GPU study: that takes the Pro plan, which cannot be bought yet (docs/BILLING.md) |
| GitHub tokens | Stored encrypted, and only for accounts that can start studies; everyone else's token is dropped right after it has told us who they are. `RH_GITHUB_SCOPES` sets what the sign-in asks for |
| Secrets reaching an agent | The agent's environment carries no provider key, token, password or platform secret (kept: the model CLI's own login and the literature-search key; and, only with `RH_RUN_GITHUB=token`, a file with the study owner's own GitHub token that this run alone can read, removed when the run ends: docs/GITHUB.md, with what that setting costs). The same goes for the paper build and the `rh` calls on a workspace. Its sandbox (macOS `sandbox-exec`) refuses it the platform's `secrets.json`, database, settings and run folder, and this machine's `~/.ssh`, `~/.config/gh`, `~/.aws`, `~/.netrc`, `~/.gnupg` |
| Publishing a paper other than the one checked | The PDF, the sources and the run registry are hashed before the checks and again after them (the checks re-run the study's own code). Any difference fails the checks |
| Reviewers being instructed by the author | The owner's direction and the author's response letter cannot close their quoting tags in the reviewers' prompt |

The server's files (`platform.db`, `secrets.json`, `platform.env`, `run/`) are made readable by its
own user only at start. Refusals (wrong access code, cross-site request, limit reached,
rate limit) are written to the server log by the `rhweb.security` logger, one line each, without
secrets.

## The executor's addresses

With `RH_EXECUTOR=remote` the site has five addresses under `/internal/executor/` for the machine that does its
model work (docs/EXECUTOR.md). What keeps them to that machine:

- They answer 404 to any request without the bearer token, as if they did not exist, and read no body before the
  token is checked. The site stores the token's SHA-256 only and compares in constant time. A request without the
  token counts against its address's rate limit like any other; one with it does not.
- The token lets its holder take jobs (the ideas and study folders in them) and send results. It opens no account,
  no session, no GitHub token and no route outside `/internal/executor/`.
- A folder that comes back is unpacked as data: absolute paths, paths that climb out, links that point out,
  devices and any `.git` entry fail the whole unpack. History arrives as a git bundle, fetched with object checks
  into a repository the site made, with hooks, helpers and outside configuration switched off.
- The site itself refuses to run model-written commands in this mode (`backends.refuse_local`), so a code path
  that was missed fails with an error instead of executing a study's code next to the accounts.
- Not closed: whoever holds the token can send a wrong result for a job it took (a paper that did not come from
  the run). The Cloudflare rule that limits `/internal/*` to the executor's address is the second lock.

## What remains

0. **In the container (docs/AGENTS_CLOUD.md) each study is a Unix user of its own**, which closes other studies'
   files, processes and environments and the platform's to it. The network, a hard memory limit and the
   model login itself are not closed; that page lists them. The rest of this list is the Mac.
1. **A study runs model-written code as this machine's user (issue #2).** The sandbox blocks signals
   and the files listed above. It does not block the network, the rest of the home folder, or the
   macOS keychain. Until each run has its own container or VM, the allow-list must stay limited to
   people trusted with a shell on this machine. This is the largest risk by far.
2. **Reviewers run with a shell too** and read text the pipeline wrote, so a paper could try to
   instruct them. They are inside the same sandbox, and the copy they read is read-only.
3. **The number check can be evaded by sources written to evade it** (docs/INTEGRITY.md §6, and the
   issues filed from this audit: numbers built from LaTeX tricks, numbers passed as command notes,
   the predictable choice of runs to re-execute). It stops mistakes and casual fabrication. It is not
   proof against an author who sets out to deceive.
4. **The `repo` scope** lets the platform act on all of an allow-listed user's repositories, because
   GitHub's OAuth apps have no narrower scope that can create a private repository. A GitHub App with
   per-repository permission would fix that. The encryption key sits beside the database.
5. **A distributed flood** (many addresses) is absorbed only as far as Cloudflare and one process on
   one Mac can. There is no second server.
6. **Credits become money when the Stripe keys are set.** The card is typed on Stripe's page, never here. Credits
   are added only by the webhook, whose signature is checked, once per payment, and only for the pack's own
   price; the browser returning from the payment page adds nothing. Refunds and disputes take the credits back, once each. A live key is ignored without
   `RH_STRIPE_LIVE=1`. The keys are environment values and never reach a study (docs/BILLING.md).
7. **The access code is the keys to the machine.** Whoever has it acts as the owner's GitHub account.
   Keep it out of chats and screenshots; `RH_DEV_LOGIN=0` turns it off once GitHub sign-in is set up.
