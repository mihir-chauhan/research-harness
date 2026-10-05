# Campus QR analytics (internal)

Numbered QR codes hang around campus. Each scan is counted for its code; you mark where each code
hangs from your phone; a private page ranks the places. Code: `rhweb/campus.py`.

## The pieces

| What | Where |
|---|---|
| A scan | `<site>/q/?c=012` (also `/q/012`, or any page with `?src=q012`). Counted, then sent to the home page. |
| Mark placements | `<site>/campus?key=<campus key>` once per browser, then `/campus`. |
| Analytics | `/campus/stats` (same browser). Raw JSON: `/campus/data.json`. |
| Print codes | `uv run scripts/campus_qr.py --base <site> --count 24 --out qr` |

The campus key is `campus_key` in `<data dir>/secrets.json` (made on first start; `RH_CAMPUS_KEY`
overrides it). Without the key the campus pages answer 404. `RH_CAMPUS_BASE` is the address shown
for the codes when it differs from the site's own (the github.io forwarding address).

## What is stored

Two tables in `platform.db`:

- `campus_placements`: code number, latitude/longitude and GPS accuracy of the phone that marked it,
  the building, label, notes.
- `campus_events`: timestamp, code number, kind (`scan`, `signup`, `study`), and a random id that lives
  in the visitor's session cookie. No IP address, no user agent, no account id.

The database is the only place this feature writes. The web server's own access log
(`<data dir>/run/server.log`) lists every request with the client address as before, scans included,
and the one request that carries the campus key; it stays on this machine.

Rules: at most 3,000 scans are logged per hour in total (a flood cannot fill the database); the same browser scanning the same code again within 30 minutes counts once; link previews
and crawlers are skipped; a browser that has opened `/campus` (you) is never counted. A new account,
or a study started, in a session that arrived through a code is credited to the last code scanned,
once per browser and code.

## Buildings

`rhweb/campus_buildings.json`: 212 named buildings on and around the Purdue West Lafayette campus
with their centre points, from OpenStreetMap (© OpenStreetMap contributors, ODbL). Marking a
placement picks the nearest one; the page offers the next four in case GPS is off indoors, and any
building can be picked by hand.

## Changing the domain

Print with the new `--base`, and set `RH_CAMPUS_BASE` to it. Codes printed with the old address keep
working while that address still forwards to the site. Numbers are the identity: keep them unique
across print runs (`--start`).
