# The owner's dashboard

A private console for the owner: accounts, every research idea, the printed QR codes and their
scans, credits and payments, failed runs, and its own sign-in log. Code: `rhweb/admin.py`, `rhweb/track.py`,
templates in `rhweb/admin_templates/`.

## Where it lives

It is a separate application inside the same server that answers **only on its own host name**
(`RH_ADMIN_HOST`, e.g. `admin.stemma.pub`). The public site has no route, link or word for it; a request for
the dashboard's host never enters the site, and the other way round. Route the host name to the same server
(one more public hostname on the Cloudflare tunnel, pointing at the same local port).

## Settings

| Setting | Meaning |
|---|---|
| `RH_ADMIN_HOST` | The dashboard's host name. Without it there is no dashboard. |
| `RH_ADMIN_PASS_HASH` | scrypt hash of the password. Never the password itself. `rhweb admin-setup` prints a new password once, with its hash. |
| `RH_ADMIN_TOTP_SECRET` | Optional. With it, signing in also takes the six digits of an authenticator app (`rhweb admin-setup --totp`). |
| `RH_ADMIN_TZ` | The time zone days are cut in (default `America/New_York`). |
| `RH_QR_HOST` | Optional short host name printed in the QR codes (e.g. `go.stemma.pub`). It answers nothing but a forward: `/q/<code>` to the same path on the site, `/campus...` to the dashboard's Log a flyer page, anything else to the start page. |

Changing the password: run `rhweb admin-setup`, put the new hash in `RH_ADMIN_PASS_HASH`, restart. Every
session ends at the restart only if you also press "Sign out everywhere" (sessions are rows in the database).

## Signing in

One password field (and the authenticator code when a secret is set). Wrong tries are counted per address in
the database: three free, then a wait that doubles from 30 seconds up to an hour; sign-in tries from everywhere
are bounded per minute. A session lives on the server, ends after 30 idle minutes and after 8 hours at most;
the cookie is `HttpOnly`, `Secure`, `SameSite=Strict`. Every form carries its session's token and must come from
the dashboard's own origin. Every page is `noindex` and `no-store`. Sign-ins, refusals and every change made
from the dashboard are listed under **Security**.

## QR codes and their scans

- A printed code holds `https://<RH_QR_HOST or the site>/q/<code>`. Opening it records one row in `qr_scans`
  (time, code, a keyed hash that tells phones apart, the city Cloudflare worked out, device family, whether it
  was a link preview or crawler) and sends the visitor to the landing page (`/`). A flyer's
  number counts as the same code with or without its zeros (`/q/1` is `001`). No address is stored. The scanning
  phone keeps a random number in a cookie on `/q/` so that two phones behind one campus address count as two.
- The visit remembers the code: an account made, an invitation asked for or an idea typed after it carries the
  code as its source. Those are the "accounts" and "requests" columns.
- **QR codes** tab: every code with its poster style, its place, scans and phones in the chosen range, scans
  ever, accounts and requests, last scan; the same by poster style and by place; CSV export. Add one code by
  name or a numbered run (001, 002, ...). A code that was scanned but never added shows as "not on the list".
- **Poster style** (`qr_codes.style`): which poster a code is printed on, when a print run has several (the
  flyers cycle through five headlines page by page). "Add a numbered run" takes the styles one per line in page
  order and deals them out in turn (code 1 the first, code 2 the second, starting again when they run out), on
  every code of the run, also on codes that exist: that is how a run is written down afterwards. One code's
  style is a field on its page. From a shell: `rhweb qr-styles 1 250 --style "..." --style "..."`. The style is
  a column of both CSV exports and of `codes.csv` inside the zip of QR images.
- A code's own page: its link, the QR image (PNG and SVG downloads), scans per day, where it hangs (place,
  notes, print run, and the phone's position with "Use my location"), who came through it, its latest scans.
  All images of a print run: "Download all QR images (zip)".
- **Log a flyer** (`/log`, made for the phone; `go.stemma.pub/campus` leads there): one flyer at a time. Take a
  photo of the hung flyer (the server reads its QR code, which holds the same number as the "No. NNN" under it),
  or type the number; the building is the nearest one to the phone's position (rhweb/buildings.json, Purdue)
  unless one is picked. It writes the code's place, position and notes, so the QR codes tab and the ranking by
  building on the page count each flyer's scans where it hangs. "N of 250" counts the numbered codes on the list.
  Each flyer is first kept on the phone (IndexedDB) and sent from there: with no connection, or after the
  session ended, nothing is lost and it goes out later by itself. A photo that could not be read, a number that
  is not on the list, a flyer logged before, or a photo that shows another number than the one typed waits under
  "Needs you" (type the number, replace, or discard). The go. host's `/campus` redirect names the dashboard's host to whoever opens it; the dashboard
  still needs the password. Photos are kept smaller and re-encoded under
  `<data>/flyer-photos/` (table `qr_photos`); Undo takes a placement back, its scans stay. Code: `rhweb/flyers.py`.
- **QR scans** tab: the same scans on a map and one by one, with a CSV of everything.

## Sign-up

Sign-up is open (since Oct 17, 2026): anyone signs in with GitHub, Google or an email PIN and can start studies.
There is no access code and no invitation; a scanned flyer lands on the landing page. Every new account gets
`RH_SIGNUP_CREDITS` once (never again for a login that was deleted); credits and the daily limits bound what one
account can spend. The requests for an invitation from before stay in `access_requests` (`rhweb requests` lists them).

## Things to know

- The dashboard needs the site to be public over https (`RH_PUBLIC_URL=https://...`): that is what makes its
  cookies `Secure` and `__Host-` prefixed.
- Access codes are six letters, so wrong guesses are counted for everyone together as well (200 in 15 minutes,
  1500 a day, `rhweb/gate.py`). While that limit is reached nobody's code is checked. To clear it by hand:
  `DELETE FROM gate_attempts`.
- A code that is not on the list is still counted when scanned, but one address can add only 10 such scans an
  hour, and 300 scans an hour in all.
- The map on the QR scans page loads its tiles from tile.openstreetmap.org, which sees the dashboard's host name
  as the referring site (their tile policy asks for it). Nothing else is fetched from another host.
- Pages read at most the newest 50,000 scans of a range.

## What is not here

No page changes an account's credits or deletes anything but a code from the list (its scans stay). Grants are
`rhweb grant`; refunds are made in Stripe and arrive through the webhook.
