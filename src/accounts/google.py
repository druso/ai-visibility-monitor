"""Signing in with Google: OpenID Connect's authorisation code flow, with PKCE, `state` and `nonce`
(https://developers.google.com/identity/openid-connect/openid-connect). Only who it is is asked for, and Google's
tokens are read and thrown away.

The ID token comes straight from Google, over TLS, in exchange for our code and secret, so its signature isn't checked
(OpenID Connect Core, 3.1.3.7); its issuer, audience, expiry and nonce are."""
import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass, field
from urllib.parse import urlencode

import requests

from accounts.line import Line

AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
ISSUERS = ("https://accounts.google.com", "accounts.google.com")
MAX_SUB = 255     # characters of an account id, by the standard
TIMEOUT_S = 10    # to connect, and for each wait on the answer

line = Line(at_once=3, waiting=10)   # where the service waits for Google


class Failed(Exception):
    """Google didn't say who it is. The message is for the log: never a value that was sent or received."""


@dataclass(frozen=True)
class Identity:
    """Who Google says it is."""
    sub: str               # Google's id of the account, which never changes
    email: str             # trimmed, lowercase; it can change
    email_verified: bool

    def __repr__(self):
        return "Identity(…)"


@dataclass(frozen=True)
class Client:
    """This instance's OAuth client, as created in Google's console (docs/accounts.md, "Google")."""
    client_id: str
    secret: str = field(repr=False)
    callback: str   # the address Google sends the browser back to, exactly as registered there

    def address(self, pending):
        """Where the browser goes to choose a Google account, for this signin.Pending."""
        challenge = base64.urlsafe_b64encode(hashlib.sha256(pending.verifier.encode()).digest()).rstrip(b"=").decode()
        return f"{AUTHORIZE}?" + urlencode({
            "client_id": self.client_id, "redirect_uri": self.callback, "response_type": "code",
            "scope": "openid email", "state": pending.state, "nonce": pending.nonce, "code_challenge": challenge,
            "code_challenge_method": "S256", "prompt": "select_account"})

    def identity(self, code, pending):
        """The Identity that Google gives for the code it sent back. Blocking. Raises Failed."""
        try:
            reply = requests.post(TOKEN, timeout=TIMEOUT_S, allow_redirects=False, data={
                "grant_type": "authorization_code", "code": code, "code_verifier": pending.verifier,
                "redirect_uri": self.callback, "client_id": self.client_id, "client_secret": self.secret})
        except requests.RequestException as e:
            raise Failed(f"no answer from Google: {type(e).__name__}") from None
        if reply.status_code != 200:
            raise Failed(f"Google answered {reply.status_code}")
        try:
            token = reply.json()["id_token"]
            claims = _claims(token)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            raise Failed("Google's answer has no readable ID token") from None
        return self._checked(claims, pending.nonce)

    def _checked(self, claims, nonce):
        audience = claims.get("aud")
        if claims.get("iss") not in ISSUERS:
            raise Failed("wrong issuer")
        if audience not in (self.client_id, [self.client_id]) or claims.get("azp", self.client_id) != self.client_id:
            raise Failed("made for another client")
        if type(claims.get("exp")) not in (int, float) or not claims["exp"] > time.time():
            raise Failed("expired")
        if not _plain(claims.get("nonce")) or not hmac.compare_digest(claims["nonce"], nonce):
            raise Failed("wrong nonce")
        sub, email = claims.get("sub"), claims.get("email")
        if not _plain(sub) or not 0 < len(sub) <= MAX_SUB:
            raise Failed("no account id")
        # An address the database couldn't take counts as none: whoever has signed in before doesn't need one.
        email = email.strip().lower() if isinstance(email, str) and email.isprintable() else ""
        return Identity(sub, email, claims.get("email_verified") in (True, "true"))


def _plain(value):
    return isinstance(value, str) and value.isascii() and value.isprintable()


def _claims(token):
    """What an ID token says: its middle part."""
    _, payload, _ = token.split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    if not isinstance(claims, dict):
        raise ValueError
    return claims
