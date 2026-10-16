"""Google sign-in (OpenID Connect, the web flow), the second way in after GitHub (docs/GITHUB.md, "Accounts without GitHub").

A Google account asks for nothing but who the person is (`openid email profile`): no repository rights. Its studies are
kept in repositories the platform holds on its own GitHub account (rhweb/github.py: `HostedGitHub`).

The account is the Google subject (`sub`), never the email address (an address can change hands) and never a name
the person can choose. The login the account gets here is made from the address and always contains "--", which no
GitHub login has: a Google account and a GitHub account can never meet in one row (`google_login`)."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import time

import requests

AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
ISSUERS = ("https://accounts.google.com", "accounts.google.com")
SCOPES = "openid email profile"
SUFFIX = "--g"                          # what every Google login here ends with (GitHub allows no "--" in a login)


class GoogleError(RuntimeError):
    pass


def pkce() -> tuple[str, str]:
    """(verifier, challenge) for PKCE S256: a code taken from the address alone is of no use without the verifier."""
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def authorize_url(client_id: str, redirect_uri: str, state: str, nonce: str, challenge: str) -> str:
    q = requests.compat.urlencode({"client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code", "scope": SCOPES,
                                   "state": state, "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256",
                                   "prompt": "select_account", "access_type": "online", "include_granted_scopes": "false"})
    return f"{AUTHORIZE}?{q}"


def exchange(client_id: str, client_secret: str, code: str, redirect_uri: str, verifier: str) -> str:
    """The ID token for an authorization code (straight from Google over TLS). Raises GoogleError."""
    try:
        r = requests.post(TOKEN, timeout=30, headers={"Accept": "application/json"},
                          data={"client_id": client_id, "client_secret": client_secret, "code": code, "redirect_uri": redirect_uri,
                                "grant_type": "authorization_code", "code_verifier": verifier})
    except requests.RequestException as e:
        raise GoogleError(f"Google could not be reached ({type(e).__name__})") from None
    try:
        tok = (r.json() if r.headers.get("content-type", "").startswith("application/json") else {}).get("id_token") if r.status_code == 200 else None
    except (ValueError, AttributeError):
        tok = None
    if not tok:
        raise GoogleError(f"Google did not return an ID token ({r.status_code})")
    return tok


def claims(id_token: str, client_id: str, nonce: str, now: float | None = None) -> dict:
    """The person an ID token names, after the checks OpenID Connect asks of a token that came straight from Google's
    token endpoint over TLS (its signature is then Google's own answer to us): issuer, audience, expiry, our nonce, and an
    address Google has verified. Returns {"sub", "email", "name", "picture"}. Raises GoogleError."""
    try:
        body = id_token.split(".")[1]
        c = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except (IndexError, ValueError, TypeError):
        raise GoogleError("the ID token cannot be read") from None
    if not isinstance(c, dict):
        raise GoogleError("the ID token cannot be read")
    t = time.time() if now is None else now
    aud = c.get("aud")
    if c.get("iss") not in ISSUERS:
        raise GoogleError("the ID token is not from Google")
    if (aud != client_id) if isinstance(aud, str) else (not isinstance(aud, list) or client_id not in aud or c.get("azp") != client_id):
        raise GoogleError("the ID token is for another site")
    if not isinstance(c.get("exp"), (int, float)) or c["exp"] < t - 60:
        raise GoogleError("the ID token has expired")
    if not nonce or not isinstance(c.get("nonce"), str) or not secrets.compare_digest(c["nonce"], nonce):
        raise GoogleError("the ID token does not belong to this sign-in")
    sub, email = c.get("sub"), c.get("email")
    if not isinstance(sub, str) or not re.fullmatch(r"[0-9A-Za-z_-]{1,255}", sub):
        raise GoogleError("the ID token names no account")
    if not isinstance(email, str) or "@" not in email or c.get("email_verified") not in (True, "true"):
        raise GoogleError("the Google account has no verified email address")
    name = c.get("name") if isinstance(c.get("name"), str) else ""
    picture = c.get("picture") if isinstance(c.get("picture"), str) and c["picture"].startswith("https://") else ""
    return {"sub": sub, "email": email.strip()[:254], "name": "".join(ch for ch in name if ch.isprintable())[:100].strip(), "picture": picture[:500]}


def google_login(email: str, taken) -> str:
    """The login a new Google account gets here: the part of its address before "@", in the letters a GitHub login
    allows, then "--g" (and a number when that is taken: "ada--g2"). `taken(login)` says whether a login is in use.
    It is a folder name and a repository name prefix, so it matches security.LOGIN (at most 39 characters)."""
    local = re.sub(r"[^a-z0-9]+", "-", (email or "").split("@")[0].lower()).strip("-")
    local = re.sub(r"-{2,}", "-", local)[:30].strip("-") or "user"
    for i in range(1, 1000):
        cand = f"{local}{SUFFIX}{'' if i == 1 else i}"
        if not taken(cand):
            return cand
    return f"{local[:20]}{SUFFIX}{secrets.token_hex(4)}"
