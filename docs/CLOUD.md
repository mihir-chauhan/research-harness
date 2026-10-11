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
- `render.yaml` is the Render blueprint: one background worker, a 5 GB disk at `/data`, deploy on
  every merge to `main`. Any host that runs a container with a disk works the same way.

## Settings on the host

`TUNNEL_TOKEN` (secret, from `cloudflared tunnel token stemma`), `RH_PUBLIC_URL`, `RH_COOKIE_SECURE=1`,
`RH_AGENT=claude` with `RH_ALLOWED_USERS` (studies stay by invitation; there is no model on this host),
`RH_DEV_LOGIN=0` (no owner access code on a public host), `RH_SIGNUP_CREDITS=0`, `RH_RATE_READ=1500`.
GitHub sign-in needs `RH_GITHUB_CLIENT_ID` (docs/DEPLOY.md); without it nobody can sign in, and
reading and invitation requests still work.

## What stays on the Mac

Nothing, with `Dockerfile.agents`: docs/AGENTS_CLOUD.md. The rest of this section describes the site-only image.

Study runs, revisions and reviews call `claude -p` and `codex` on the Mac's own logins. They keep
running there, on a private instance with no public address, until the platform uses paid API keys
and runs each study in its own container (#2). Papers published on the Mac reach the site by a
one-way copy of the library and the paper tables; that copy step is not written yet.

## Not verified

The image has not been built (no Docker on the Mac); the first build on the host is the test.
`deploy/start.sh` was run on the Mac with the settings above and `RH_NO_TUNNEL=1` against a restored
backup: every public page answered and the owner-code sign-in was off. The tunnel line has not run
with a real token.
