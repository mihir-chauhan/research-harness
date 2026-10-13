# Running the site off the Mac

The public site and API in a container on a managed host, so they stay up when the Mac is off. Study
runs are not part of it yet (see "What stays on the Mac").

## Shape

```
visitor -> Cloudflare (DNS, TLS, cache, rate rule) -> named tunnel -> container: cloudflared + rhweb on 127.0.0.1:8787
                                                                     disk /data: platform.db, library/, secrets.json
```

- `Dockerfile` builds the web server only (`uv sync --extra web`), with `cloudflared`, `sqlite3` and `pdftotext`.
- `deploy/start.sh` starts the server on loopback, then the tunnel (`TUNNEL_TOKEN`). The container ends
  when either stops, and the host starts a new one.
- The container has no public port. That keeps two things true without code changes: the address
  limits see the real visitor (the tunnel connects from loopback, as on the Mac), and nobody can
  reach the origin around Cloudflare.
- `render.yaml` is the Render blueprint: one background worker, a 10 GB disk at `/data`, deploy on
  every merge to `main`. Any host that runs a container with a disk works the same way.

## Where studies run

Not in this container. Either the larger image that holds the agents too (docs/AGENTS_CLOUD.md,
`render.agents.yaml`), or, as `render.yaml` is written, an executor on another machine that calls this site for
its work (`RH_EXECUTOR=remote`, docs/EXECUTOR.md). The queue is the site's in both (docs/QUEUE.md).

## Settings on the host

`TUNNEL_TOKEN` (secret, from `cloudflared tunnel token stemma`), `RH_PUBLIC_URL`, `RH_COOKIE_SECURE=1`,
`RH_AGENT=claude` with `RH_ALLOWED_USERS` (studies stay by invitation; there is no model on this host),
`RH_DEV_LOGIN=0` (no owner access code on a public host), `RH_SIGNUP_CREDITS=0`, `RH_RATE_READ=1500`.
Invitation mails need `RH_MAIL_FROM`, `RH_MAIL_NOTIFY` and `RH_RESEND_API_KEY` (docs/DEPLOY.md, "Invitations"); the
last two are typed in the dashboard. Without them requests for an invitation are stored and nothing is sent.

GitHub sign-in needs `RH_GITHUB_CLIENT_ID` (docs/DEPLOY.md); without it nobody can sign in, and
reading and invitation requests still work.

## Moving the data

Render gives no way onto a worker's disk except SSH with a key added by hand in its dashboard, so the
container fetches the data itself. On the old host: copy the database with `sqlite3 platform.db ".backup ..."`,
run `deploy/rehome.py` on the copy when it is there (study folders are stored as absolute paths), then
`tar -czf - platform.db library secrets.json integrity_waivers.json workspaces logs | openssl enc -aes-256-cbc -pbkdf2 -pass pass:KEY`
and serve the file at an address only the two hosts know. On the new host set `RH_SEED_URL`,
`RH_SEED_KEY` and `RH_SEED_SHA256` and deploy: `deploy/start.sh` checks the checksum, decrypts, and
replaces those entries on the disk before the server starts. The checksum of the last archive taken is
kept in `/data/.seeded`, so restarts do nothing and a newer archive (the final copy at cutover) is taken
once. Remove the three settings afterwards.

## What stays on the Mac

Nothing, with `Dockerfile.agents`: docs/AGENTS_CLOUD.md. The rest of this section describes the site-only image.

Study runs, revisions and reviews call `claude -p` and `codex` on the Mac's own logins. They keep
running there, on a private instance with no public address, until the platform uses paid API keys
and runs each study in its own container (#2). Papers published on the Mac reach the site by a
one-way copy of the library and the paper tables; that copy step is not written yet.

## Verified on Render (Oct 12 2026)

The image builds, the tunnel connects with the token from the environment, the data archive was taken
on first start, and the copy at a staging address served the same papers as the Mac under 20 clients
at once with no server errors.
