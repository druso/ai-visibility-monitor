"""The MCP server: the tools of tools.py, each call on a fresh read-only connection and logged with who made it.

Two transports: stdio (local, started by Claude Code from .mcp.json; logs to stderr and data/mcp_calls.jsonl) and
streamable HTTP (the hosted service; logs to stdout, i.e. Railway's logs), where /mcp needs `Authorization: Bearer
<token>` matching one of the named tokens of the secret `mcp_tokens` ("name:token,..."). The web app's pages (web/) are
served next to it when the instance has accounts; without them, everything but /health needs the token."""
import contextvars
import functools
import hmac
import inspect
import json
import re
import sys
import threading
import time
from datetime import datetime, timezone

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from starlette.responses import PlainTextResponse

import config
from mcpserver import descriptions, tools
from storage import db

CALL_LOG = config.DATA_DIR / "mcp_calls.jsonl"   # stdio only; None over HTTP (the container's disk is temporary)
LOG_STREAM = sys.stderr                           # stdio: stdout is the MCP channel; HTTP: stdout
caller = contextvars.ContextVar("caller", default="local")   # the token's name over HTTP
MAX_OPEN = 3   # calls (so connections) open at once per process: three processes fit in a login's limit (role_sql())
_slots = threading.BoundedSemaphore(MAX_OPEN)


def log(event):
    """One line to LOG_STREAM and to CALL_LOG."""
    event = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "who": caller.get(), **event}
    line = json.dumps(event, ensure_ascii=False, default=str)
    print(line, file=LOG_STREAM, flush=True)
    if CALL_LOG is None:
        return
    try:
        CALL_LOG.parent.mkdir(parents=True, exist_ok=True)
        with CALL_LOG.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def _rows(result):
    return result.get("total") if isinstance(result, dict) else None


def wrap(fn, connect=db.connect_readonly):
    """The tool as MCP sees it: fn's parameters without `con`; runs fn on a fresh read-only connection.
    At most MAX_OPEN calls run at once in the process; the others wait their turn (the logged ms include the wait)."""
    sig = inspect.signature(fn)
    public = sig.replace(parameters=list(sig.parameters.values())[1:])

    @functools.wraps(fn)
    def run(**kwargs):
        t = time.perf_counter()
        event = {"tool": fn.__name__, "args": kwargs}
        try:
            with _slots:
                con = connect()
                try:
                    result = fn(con, **kwargs)
                finally:
                    con.close()
        except tools.Invalid as e:
            log({**event, "ms": round((time.perf_counter() - t) * 1000), "outcome": "invalid", "error": str(e)})
            raise ToolError(str(e)) from e
        except Exception as e:
            log({**event, "ms": round((time.perf_counter() - t) * 1000), "outcome": "error",
                 "error": f"{type(e).__name__}: {e}"})
            raise ToolError(f"internal error ({type(e).__name__}); the call was logged") from e
        text = json.dumps(result, ensure_ascii=False, separators=(",", ":"), default=str)   # compact: fewer tokens
        log({**event, "ms": round((time.perf_counter() - t) * 1000), "outcome": "ok", "rows": _rows(result),
             "chars": len(text)})
        return text

    del run.__wrapped__   # MCP must read the public signature, not fn's
    run.__signature__ = public
    run.__annotations__ = {k: v for k, v in fn.__annotations__.items() if k != "con"} | {"return": str}
    return run


def build(connect=db.connect_readonly):
    server = MCPServer("geo", instructions=descriptions.INSTRUCTIONS)
    for fn in tools.TOOLS:
        server.tool(name=fn.__name__, description=descriptions.TOOLS[fn.__name__],
                    annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
                    structured_output=False)(wrap(fn, connect))
    return server


# ---- HTTP ----------------------------------------------------------------------------------------------------------

TOKEN_NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")
MIN_TOKEN = 32


def parse_tokens(value):
    """{name: token} from "name:token,name:token". Raises ValueError on a malformed entry, a short token or a
    repeated name or token."""
    out = {}
    for entry in filter(None, (e.strip() for e in (value or "").split(","))):
        name, _, token = entry.partition(":")
        if not TOKEN_NAME.fullmatch(name) or len(token) < MIN_TOKEN:
            raise ValueError(f"mcp_tokens: each entry is name:token (name lowercase, token at least {MIN_TOKEN} "
                             f"characters); bad entry for {name!r}")
        if name in out or token in out.values():
            raise ValueError(f"mcp_tokens: {name!r} or its token appears twice")
        out[name] = token
    return out


def who(header, tokens):
    """The name whose token the Authorization header carries, or None. Constant-time comparisons, all tokens tried."""
    if not header or not header.startswith("Bearer "):
        return None
    given = header[len("Bearer "):].strip().encode()
    found = None
    for name, token in tokens.items():
        if hmac.compare_digest(given, token.encode()):
            found = name
    return found


class TokenGate:
    """ASGI middleware: /health passes without a token; every other HTTP request needs a known bearer token (401
    otherwise), and runs with `caller` set to its name. Lifespan events pass through."""

    def __init__(self, app, tokens):
        self.app, self.tokens = app, tokens

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] == "/health":
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers") or [])
        name = who(headers.get(b"authorization", b"").decode("latin-1"), self.tokens)
        if name is None:
            await _drain(receive)   # unread, the body makes the closing socket reset the client before it reads the 401
            return await _plain(send, 401, b"unauthorized", [(b"www-authenticate", b"Bearer")])
        token = caller.set(name)
        try:
            await self.app(scope, receive, send)
        finally:
            caller.reset(token)


async def _drain(receive, limit=1 << 20):
    """Read the request body (up to `limit` bytes) so the connection closes cleanly after an early reply."""
    seen = 0
    while seen <= limit:
        message = await receive()
        if message["type"] != "http.request":
            return
        seen += len(message.get("body", b""))
        if not message.get("more_body"):
            return


async def _plain(send, status, body, headers=()):
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"text/plain"), (b"content-length", str(len(body)).encode()),
                            *headers]})
    await send({"type": "http.response.body", "body": body})


async def health(_request):
    """For the platform's health check: no token, no database."""
    return PlainTextResponse("ok")


MCP_PATH = "/mcp"


def http_app(tokens, hosts, connect=db.connect_readonly, pages=()):
    """The hosted app: the server over streamable HTTP at /mcp (stateless, JSON replies). `hosts`: the public host
    names the SDK's DNS-rebinding check accepts (Railway's domain). `pages`: the web app's (path, method, endpoint)
    (web.app.endpoints()), each with a guard of its own; TokenGate is then on /mcp alone. Without pages it is around
    everything."""
    from mcp.server.transport_security import TransportSecuritySettings
    allowed = [h for host in hosts for h in (host, f"{host}:*")]
    mcp = build(connect)
    for path, method, endpoint in [("/health", "GET", health), *pages]:
        mcp.custom_route(path, methods=[method])(endpoint)
    app = mcp.streamable_http_app(
        streamable_http_path=MCP_PATH, stateless_http=True, json_response=True,
        transport_security=TransportSecuritySettings(allowed_hosts=allowed))
    if not pages:
        return TokenGate(app, tokens)
    route, = (r for r in app.routes if r.path == MCP_PATH)
    route.app = TokenGate(route.app, tokens)   # the route itself: a comparison of paths could miss one that it serves
    return app
