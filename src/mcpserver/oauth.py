"""Who calls the hosted server: a named token of the secret `mcp_tokens`, or an assistant that a person connected
(docs/mcp.md, "Signing in"). The SDK serves the addresses of OAuth and checks each request's form, the assistant's
secret, PKCE and the token's audience; what it asks for is here. The records are accounts/grants.py's, the question to
the person is web/connect.py's."""
import hmac
import json
import logging
import re
from contextvars import ContextVar
from datetime import datetime, timezone

import anyio
from mcp.server.auth.provider import (AccessToken, AuthorizationCode, AuthorizeError, OAuthAuthorizationServerProvider,
                                      RefreshToken, RegistrationError, TokenError, TokenVerifier)
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.transport_security import RequestBodyLimitMiddleware
from mcp.shared.auth import InvalidRedirectUriError, OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl
from starlette.requests import Request
from starlette.responses import JSONResponse

import config
from accounts import database, grants, roles
from accounts.line import Busy, Line

SCOPE = "geo"   # the one an assistant asks for; what the person may do is their role's, read at each call
MCP_PATH = "/mcp"
PATHS = ("/authorize", "/token", "/register", "/revoke")   # the SDK's, which anyone may ask for something
MAX_BODY = 16 * 1024          # bytes sent to one of them; the SDK takes 4 MB
MAX_UNREAD = 1024 * 1024      # ... and read of a request to /mcp that is refused, within UNREAD_S
UNREAD_S = 5
MAX_REGISTRATION = 8 * 1024   # characters kept of an assistant
MAX_STATE, MAX_ADDRESS = 4096, 512
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")       # what grants.py makes; nothing else is looked up
CLIENT_ID = re.compile(r"[0-9a-f-]{36}")       # what the SDK makes
CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")   # a SHA-256
PART = re.compile(r"[A-Za-z0-9._~-]+")         # of a path, where RETURN_ADDRESSES has a *

# Anyone can ask for these with made-up values, so they wait in lines. The accounts have three connections, given in the
# order they are asked for (accounts/database.py): with four at once from here, a page waits for two of them at most. A
# named token needs none.
asking = Line(at_once=1, waiting=20)      # to register and to be sent to a person
# Apart from the first, which costs a stranger nothing to fill: an assistant that is refused here may drop its tokens,
# and its person must then connect it again. A swap takes three turns: with 30 ahead at each, some 7 s on a busy
# computer with Postgres, within the 10 s that Claude waits for a reply.
swapping = Line(at_once=1, waiting=30)
checking = Line(at_once=2, waiting=50)    # the token of a call
_path = ContextVar("path", default=None)   # which of PATHS is being answered


class Unavailable(Exception):
    """The database didn't answer, or too many are waiting: try again. Already logged."""


# ---- Return addresses ----------------------------------------------------------------------------------------------

def allowed(address):
    """Whether this address (an AnyUrl, read as browsers read it) is one of config.RETURN_ADDRESSES."""
    if address.username or address.password or address.query is not None or address.fragment is not None \
            or len(str(address)) > MAX_ADDRESS:
        return False
    return any(_matches(address, pattern) for pattern in config.RETURN_ADDRESSES)


def _matches(address, pattern):
    if pattern.endswith(":*"):
        return f"{address.scheme}://{address.host}" == pattern.removesuffix(":*")
    listed = AnyUrl(pattern)
    if (address.scheme, address.host, address.port) != (listed.scheme, listed.host, listed.port):
        return False
    if pattern.endswith("/*"):
        before, _, last = address.path.rpartition("/")
        return f"{before}/*" == listed.path and bool(PART.fullmatch(last))
    return address.path == listed.path


def _local(address):
    return f"{address.scheme}://{address.host}:*" in config.RETURN_ADDRESSES


class Assistant(OAuthClientInformationFull):
    """A registered assistant. A local program may come back on another port than the one it registered."""

    def validate_redirect_uri(self, redirect_uri):
        found = super().validate_redirect_uri(self._registered(redirect_uri))
        if not allowed(found):   # the list may be shorter than when it registered
            raise InvalidRedirectUriError("This server doesn't send answers to that address")
        return redirect_uri or found

    def _registered(self, address):
        if address is None or not allowed(address) or not _local(address):
            return address
        return next((a for a in self.redirect_uris or () if _local(a) and (a.host, a.path or "/") == (
            address.host, address.path or "/")), address)


# ---- Who calls -----------------------------------------------------------------------------------------------------

def named(token, tokens):
    """The name of this token among `tokens` {name: token}, or None. Constant-time comparisons, all tokens tried."""
    given, found = token.strip().encode(), None
    for name, value in tokens.items():
        if hmac.compare_digest(given, value.encode()):
            found = name
    return found


def _access(token, client_id, username, role, via, resource, expires_at=None):
    return AccessToken(token=token, client_id=client_id, scopes=[SCOPE], resource=resource,
                       expires_at=expires_at and int(expires_at.timestamp()),
                       claims={"who": username, "role": role, "via": via})


class NamedTokens(TokenVerifier):
    """An instance without accounts: the tokens of `mcp_tokens` and no sign-in."""

    def __init__(self, tokens):
        self.tokens = tokens

    def settings(self):
        return {"token_verifier": self, "auth": AuthSettings(   # the issuer is asked for, and told to nobody
            issuer_url="https://localhost", resource_server_url=None, required_scopes=[SCOPE])}

    async def verify_token(self, token):
        name = named(token, self.tokens)
        return name and _access(token, name, name, roles.READER, "token", None)


class SignIn(OAuthAuthorizationServerProvider):
    """An instance with accounts: the named tokens first, then people through their assistants. `origin`: this service
    as browsers see it."""

    def __init__(self, tokens, origin):
        self.tokens, self.origin, self.resource = tokens, origin, origin + MCP_PATH

    def settings(self):
        """The arguments of MCPServer() that turn it on."""
        return {"auth_server_provider": self, "auth": AuthSettings(
            issuer_url=self.origin, resource_server_url=self.resource, validate_token_resource=True,
            required_scopes=[SCOPE], revocation_options=RevocationOptions(enabled=True),
            client_registration_options=ClientRegistrationOptions(enabled=True, valid_scopes=[SCOPE],
                                                                  default_scopes=[SCOPE]))}

    async def load_access_token(self, token):
        name = named(token, self.tokens)
        if name:
            return _access(token, name, name, roles.READER, "token", self.resource)
        holder = TOKEN.fullmatch(token) and await _run(checking, grants.holder, token)
        if not holder:
            return None
        # An assistant can give itself any name, also one that the log uses for something else.
        via = f"{holder.assistant} (assistant)" if holder.assistant.lower() in ("token", "local") else holder.assistant
        return _access(token, holder.client_id, holder.username, holder.role, via, holder.resource, holder.expires_at)

    # Registering

    async def get_client(self, client_id):
        line = swapping if _path.get() in ("/token", "/revoke") else asking
        kept = CLIENT_ID.fullmatch(client_id) and await _run(line, grants.registration, client_id)
        return Assistant.model_validate_json(kept) if kept else None

    async def register_client(self, client_info):
        refused = [a for a in client_info.redirect_uris or () if not allowed(a)]
        if refused:
            log("/register", 400, "a return address that isn't on the list",
                assistant=grants.shown(client_info.client_name), address=_logged(refused[0]))
            raise RegistrationError("invalid_redirect_uri", "This server doesn't send answers to that address")
        kept = client_info.model_dump_json(exclude_none=True)
        if len(kept) > MAX_REGISTRATION:
            raise RegistrationError("invalid_client_metadata", "The registration is too long")
        await _run(asking, grants.register, client_info.client_id, kept)

    # Asking the person

    async def authorize(self, client, params):
        if params.resource is not None and not self._ours(params.resource):
            raise AuthorizeError("invalid_target", f"This server gives access to {self.resource} only")
        if not CHALLENGE.fullmatch(params.code_challenge) or len(params.state or "") > MAX_STATE:
            raise AuthorizeError("invalid_request", "The code_challenge isn't a SHA-256, or the state is too long")
        request = await _run(asking, grants.ask, client.client_id, {
            "redirect_uri": str(params.redirect_uri), "explicit": params.redirect_uri_provided_explicitly,
            "challenge": params.code_challenge, "state": params.state, "resource": self.resource})
        if not request:
            raise AuthorizeError("unauthorized_client", "This registration is gone: register again")
        return f"{self.origin}/connect?request={request}"

    def _ours(self, resource):
        """Whether an assistant means this server: the address compared as a URL, a final slash aside."""
        try:
            return str(AnyUrl(resource)).removesuffix("/") == str(AnyUrl(self.resource))
        except ValueError:
            return False

    # Tokens

    async def load_authorization_code(self, client, authorization_code):
        found = await self._token("code", client, authorization_code)
        if not found:
            return None
        expires_at, resource, asked = found
        return AuthorizationCode(code=authorization_code, scopes=[SCOPE], expires_at=expires_at.timestamp(),
                                 client_id=client.client_id, code_challenge=asked["challenge"],
                                 redirect_uri=asked["redirect_uri"], resource=resource,
                                 redirect_uri_provided_explicitly=asked["explicit"])

    async def exchange_authorization_code(self, client, authorization_code):
        return await self._swap("code", client, authorization_code.code)

    async def load_refresh_token(self, client, refresh_token):
        found = await self._token("refresh", client, refresh_token)
        return found and RefreshToken(token=refresh_token, client_id=client.client_id, scopes=[SCOPE],
                                      expires_at=int(found[0].timestamp()), resource=found[1])

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        return await self._swap("refresh", client, refresh_token.token)

    async def revoke_token(self, token):
        await _run(swapping, grants.end_of, token.client_id, token.token)

    async def _token(self, kind, client, value):
        """grants.token(), or None too when it was made for another address of this service."""
        found = TOKEN.fullmatch(value) and await _run(swapping, grants.token, kind, client.client_id, value)
        return found if found and found[1] == self.resource else None

    async def _swap(self, kind, client, value):
        pair = await _run(swapping, grants.swap, kind, client.client_id, value)
        if not pair:
            log("/token", 400, f"a {kind} that was used before or is gone: any connection it had is ended",
                assistant=grants.shown(client.client_name))
            raise TokenError("invalid_grant", "Used before, or the connection has ended: sign in again")
        return OAuthToken(access_token=pair.access, expires_in=int(grants.ACCESS.total_seconds()), scope=SCOPE,
                          refresh_token=pair.refresh)


async def _run(line, fn, *args):
    """fn(con, *args) on the accounts' connection, once its turn in the line comes. Raises Unavailable, for any error:
    its message could quote a value."""
    try:
        async with line.turn():
            return await database.run(fn, *args)
    except Busy:
        reason = "the waiting line is full"
    except Exception as e:   # noqa: BLE001
        reason = type(e).__name__
    log(fn.__name__, 503, reason)
    raise Unavailable


# ---- In front of the SDK's addresses -------------------------------------------------------------------------------

def protect(app):
    """Put what the SDK leaves out around its app: short bodies, forms as OAuth sends them, refusals that arrive, a 503
    while the database or the waiting lines can't answer."""
    for route in app.routes:
        if route.path in PATHS:
            route.app = RequestBodyLimitMiddleware(_PlainForms(route.app, route.path), MAX_BODY)
    app.add_middleware(_Refusals)
    # The SDK logs a traceback for each error of /authorize: not for the ones logged here.
    logger = logging.getLogger("mcp.server.auth.handlers.authorize")
    if _unexpected not in logger.filters:
        logger.addFilter(_unexpected)
    return app


def _unexpected(record):
    return not (record.exc_info and isinstance(record.exc_info[1], Unavailable))


class _PlainForms:
    """Refuses a multipart form: no assistant sends one, and it could hold files, and text in any encoding.
    Notes which address this is, for the line that get_client() waits in."""

    def __init__(self, app, path):
        self.app, self.path = app, path

    async def __call__(self, scope, receive, send):
        if Request(scope).headers.get("content-type", "").lower().startswith("multipart/"):
            return await JSONResponse({"error": "invalid_request"}, 415)(scope, receive, send)
        _path.set(self.path)
        await self.app(scope, receive, send)


class _Refusals:
    """Answers 503 for Unavailable, and reads the rest of a request before a 401 or a 503: unread, it makes the closing
    socket reset the connection, and the assistant never learns that it must sign in or try again. One that is too long
    or too slow isn't waited for."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        declared = Request(scope).headers.get("content-length", "")
        unread = 0 if declared.isdecimal() and int(declared) > MAX_UNREAD else MAX_UNREAD

        async def reading():
            nonlocal unread
            message = await receive()
            more = message["type"] == "http.request" and message.get("more_body")
            unread = unread - len(message.get("body", b"")) if more else 0
            return message

        async def answering(message):
            if message["type"] == "http.response.start" and message["status"] in (401, 503):
                with anyio.move_on_after(UNREAD_S):
                    while unread > 0:
                        await reading()
            await send(message)
        try:
            await self.app(scope, reading, answering)
        except Unavailable:   # raised before anything is sent: the SDK replies once it has its answer
            await JSONResponse({"error": "temporarily_unavailable"}, 503, {"retry-after": "5"})(
                scope, reading, answering)


def _logged(address):
    """An address without what could be secret in it."""
    port = f":{address.port}" if address.port else ""
    return f"{address.scheme}://{address.host or ''}{port}{address.path or ''}"[:200]


def log(where, status, reason, **more):
    """One JSON line on stdout for what was refused, as the web app writes them: never a token, a code or a secret."""
    line = json.dumps({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "who": None, "page": where,
                       "status": status, "reason": reason, **more}, ensure_ascii=False)
    print(line + "\n", end="", flush=True)   # in one go: the calls write there too
