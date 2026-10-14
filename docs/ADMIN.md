# The owner's dashboard

A private console for the owner: invitations, accounts, every research idea, the printed QR codes and their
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
| `RH_SIGNUP_CODE` | `1`/`0`: whether a new account needs an access code at the log-in page. Empty: whenever studies are by invitation. |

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
  was a link preview or crawler) and sends the visitor to the page that asks for an invitation (`/access`). A flyer's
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

## Invitations

- A visitor asks on `/access` (a scanned flyer lands there). They get a short acknowledgement; the owner gets a note.
- **Every evening** at `RH_INVITE_HOUR` (19) in `RH_ADMIN_TZ` (America/New_York, so 7 PM Eastern in summer and in
  winter), with `RH_INVITE_AUTO=1`, everyone waiting is sent an invitation: a mail with one button, "Start
  Researching", whose link is that address's alone. The owner then gets a note with the count and the addresses
  (none on an evening with nobody waiting). With the evening run on, the note about a request is for information;
  its button only invites sooner.
- Nothing is sent twice: an evening's run is one row (`invite_runs`), an address is taken by one UPDATE before its
  mail goes out, and a mail that failed leaves its request waiting for the next run. The clock is a thread of the
  server that reads what is due from the database every half minute: a server that was down at the hour does the
  run when it is back, and a run that a restart cut off is taken up again ten minutes later for whoever it had not
  reached. An hour that passed while the runs were paused stays passed.
- An account that could already sign in but was not invited (from before the door) opens its link while signed in,
  and the invitation is spent by that account there.
- At most `RH_MAIL_DAILY` (90) invitations go out in 24 hours; with more waiting, the rest stay on the list.
- With `RH_SIGNUP_CREDITS` set, every account that may start studies gets them once, also one on the allow-list.
- The **Invitations** tab shows whether it is on, the next run, who is waiting, the last runs and every invitation
  mail. **Pause** stops the evening runs; **Send to everyone waiting now** does a run at once; **Send invite**
  on one request sends that one; tick rows and **Send to selected** sends those; **Show code** makes an XXX-XXX
  code to pass on by hand (it counts as the invitation).
- Sends by hand are the evening's invitation and follow its rules: a dialog asks first (without a script the page
  asks), only a request still waiting is sent to (never a handed-out code), at most 500 at a time and
  `RH_MAIL_DAILY` a day, and one invitation per address: an address invited by hand or by the evening is never sent
  a second, from a second tab or a double tap either (the same UPDATE that the evening run takes it with). Paused
  evenings do not stop them. Every try is in the mail log (`invite_log`: how = owner, chosen, code) and the audit
  trail; **Answered** shows when and how each address was invited.
- The door (`rhweb/gate.py`): the link (`/i/<token>`) or a typed code leaves a pass in the visitor's session for
  half an hour; GitHub's answer makes a new account only for a session that holds one, and that is the moment the
  invitation is spent, by that account and no other. The server stores hashes only. The GitHub account's address
  is not compared with the invited one (GitHub often hides it): the link is what was sent to the invited address,
  and the first account that signs in with it owns it. tests/test_door.py tries the ways around.
- Mails are HTML with the same words as plain text beside it (`rhweb/invites.py`).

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
