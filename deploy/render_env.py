"""Put settings from a local file onto a Render service as environment variables, without showing them.

    python deploy/render_env.py <env file> <service name> KEY [KEY ...]            # says what it would set
    python deploy/render_env.py <env file> <service name> KEY [KEY ...] --apply

The file holds KEY=VALUE lines (the owner's own, outside the repository) and must also hold RENDER_API_KEY.
Only names are ever printed. Values go from the file to Render's API over https and nowhere else: not into an
argument, the repository, or a log. Render restarts the service on its next deploy; `--apply` does not start one.
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://api.render.com/v1"


def read_env(path: str) -> dict[str, str]:
    out = {}
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        out[k.strip().removeprefix("export ").strip()] = v
    return out


def call(method: str, url: str, key: str, body: dict | None = None, opener=urllib.request.urlopen):
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {key}", "Accept": "application/json", "Content-Type": "application/json"})
    try:
        with opener(req, timeout=30) as r:
            text = r.read().decode() or "null"
            return r.status, json.loads(text)
    except urllib.error.HTTPError as e:            # the answer may repeat what was sent: only the status goes on
        return e.code, None


def find_service(name: str, key: str, opener=urllib.request.urlopen) -> str | None:
    status, rows = call("GET", f"{API}/services?name={urllib.parse.quote(name)}&limit=20", key, opener=opener)
    for row in rows or []:
        s = row.get("service", row)
        if s.get("name") == name:
            return s.get("id")
    return None


def main(argv: list[str], opener=urllib.request.urlopen, out=print) -> int:
    apply = "--apply" in argv
    args = [a for a in argv if a != "--apply"]
    if len(args) < 3:
        out(__doc__)
        return 2
    env_file, service, keys = args[0], args[1], args[2:]
    env = read_env(env_file)
    api_key = env.get("RENDER_API_KEY", "")
    if not api_key:
        out("RENDER_API_KEY is not in the file")
        return 2
    missing = [k for k in keys if not env.get(k)]
    if missing:
        out("not in the file (or empty): " + ", ".join(missing))
        return 2
    sid = find_service(service, api_key, opener)
    if not sid:
        out(f"no Render service is called {service!r} yet; nothing was set. Wanted: " + ", ".join(keys))
        return 3
    if not apply:
        out(f"would set on {service}: " + ", ".join(keys) + "  (add --apply)")
        return 0
    failed = []
    for k in keys:
        status, _ = call("PUT", f"{API}/services/{sid}/env-vars/{urllib.parse.quote(k)}", api_key, {"value": env[k]}, opener)
        out(f"{k}: {'set' if status in (200, 201) else 'NOT SET (HTTP ' + str(status) + ')'}")
        if status not in (200, 201):
            failed.append(k)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
