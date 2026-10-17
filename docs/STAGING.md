# Staging: staging.stemma.pub

A copy of the site to try changes on before they reach stemma.pub. It shares nothing with production.

| | Production (stemma.pub) | Staging (staging.stemma.pub) |
|---|---|---|
| Render service | `stemma-web`, worker, 1 CPU / 2 GB, disk, Cloudflare tunnel | `stemma-staging`, **free** web service, no disk |
| Branch | `main`, deployed by hand | the branch under test, deploys on push |
| Data | the disk (`/data`) | the container's own folder: wiped at every deploy and after ~15 idle minutes |
| Studies | the executor (real models) | the mock agent (`RH_AGENT=mock`): no model, no cost |
| Payments | Stripe live | none (no Stripe key: nothing can be bought) |
| Mail | Resend | none |
| GitHub sign-in | OAuth app on mihir-chauhan | OAuth app "Stemma (staging)" on stemma-pub |
| Google sign-in | the same Google client, its own redirect URI |
| Hosted repositories | `stemma-pub/<login>-<slug>` | `stemma-pub/staging-<login>-<slug>`, with a token of its own (revoke it when staging goes) |
| Access codes | required for a new account | off (`RH_SIGNUP_CODE=0`), so every sign-in can be tried |

The free service sleeps after about 15 minutes without a visit; the first visit after that takes about a minute.
`deploy/start.sh` serves on `0.0.0.0:$RH_PORT` there (`RH_LISTEN_HOST=0.0.0.0`, `RH_NO_TUNNEL=1`); DNS is a
DNS-only CNAME `staging.stemma.pub -> stemma-staging.onrender.com` at Cloudflare.
