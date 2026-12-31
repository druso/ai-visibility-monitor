"""The MCP server: the tools of tools.py. Each call is checked against the caller's role, runs on a fresh connection of
the kind its tool declares, is written out by reply.render() and logged with who made it, and whether the reply carried
words from outside.

Two transports: stdio (local, started by Claude Code from .mcp.json; logs to stderr and data/mcp_calls.jsonl) and
streamable HTTP (the hosted service; logs to stdout, i.e. Railway's logs), where /mcp needs a token: a named one of the
secret `mcp_tokens` ("name:token,...") or, when the instance has accounts, one that an assistant got when a person
signed in (oauth.py). The web app's pages (web/) are then served next to it."""
import functools
import inspect
import json
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from mcp.server import MCPServer
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from starlette.responses import PlainTextResponse

import config
from accounts import roles
from changes import Refused
from figures.fields import CannotAnswer
from mcpserver import descriptions, editor, oauth, tools
from questions.reply import Invalid, Rows, render
from storage import db, readers

CALL_LOG = config.DATA_DIR / "mcp_calls.jsonl"   # stdio only; None over HTTP (the container's disk is temporary)
LOG_STREAM = sys.stderr                           # stdio: stdout is the MCP channel; HTTP: stdout


# The connection a tool runs on, by the permission it declares (descriptions.NEEDS). A tool can't choose: what reads
# runs on the role that can only read, whoever calls it.
CONNECTIONS = {roles.READ: db.connect_readonly, roles.CONFIGURE: editor.connect}
GIVEN = ("con", "who")   # the parameters of a tool that the server fills in: its connection, and the caller's name


@dataclass(frozen=True)
class Caller:
    who: str    # a person's username, a token's name, or "local"
    role: str
    via: str    # the assistant's name, "token" or "local"


def local():
    """Over stdio: whoever has the checkout."""
    return Caller("local", roles.READER, "local")


def hosted():
    """Over HTTP: whose token the request carries, with the role of that moment."""
    return Caller(**get_access_token().claims)


def log(event, caller):
    """One line to LOG_STREAM and to CALL_LOG."""
    event = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "who": caller.who, "via": caller.via,
             **event}
    line = json.dumps(event, ensure_ascii=False, default=str)
    LOG_STREAM.write(line + "\n")   # in one go: calls end side by side
    LOG_STREAM.flush()
    if CALL_LOG is None:
        return
    try:
        CALL_LOG.parent.mkdir(parents=True, exist_ok=True)
        with CALL_LOG.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def _rows(result):
    """How many rows the reply gives in its main list, once written out."""
    found = result.get("rows")
    return len(found.rows) if isinstance(found, Rows) else None


def wrap(fn, needs, web=descriptions.NEVER, connections=CONNECTIONS, calling=local, site=None):
    """The tool as MCP sees it: fn's parameters without GIVEN. `needs`: the permission it declares, which the role of
    `calling()` must have and which gives the connection it runs on. `web`: whether its replies carry web text
    (descriptions.WEB_TEXT), which the log says of each. `site`: the address of the web app, for the replies' links. The
    calls wait their turn for a connection (storage/readers.py); the logged ms include the wait."""
    connect = connections[needs]
    sig = inspect.signature(fn)
    public = sig.replace(parameters=[p for n, p in sig.parameters.items() if n not in GIVEN])

    @functools.wraps(fn)
    def run(**kwargs):
        t, caller = time.perf_counter(), calling()

        def ended(outcome, **more):
            log({"tool": fn.__name__, "args": kwargs, "ms": round((time.perf_counter() - t) * 1000),
                 "outcome": outcome, **more}, caller)
        if not roles.allows(caller.role, needs):
            ended("refused")
            raise ToolError(f"Your role, {caller.role}, doesn't allow this. Ask an admin.")
        try:
            with readers.connection(connect) as con:
                given = {"con": con, "who": caller.who}
                result = fn(**{n: given[n] for n in GIVEN if n in sig.parameters}, **kwargs)
                text, marked = render(result, site)
                if needs != roles.READ:
                    con.commit()   # last: whatever raises before leaves nothing behind
        except (Invalid, CannotAnswer, Refused) as e:
            ended("invalid", error=str(e))
            raise ToolError(str(e)) from e
        except Exception as e:
            ended("error", error=f"{type(e).__name__}: {e}")
            raise ToolError(f"internal error ({type(e).__name__}); the call was logged") from e
        ended("ok", rows=_rows(result), chars=len(text), web_text=marked or web == descriptions.ALWAYS)
        return text

    del run.__wrapped__   # MCP must read the public signature, not fn's
    run.__signature__ = public
    run.__annotations__ = {k: v for k, v in fn.__annotations__.items() if k not in GIVEN} | {"return": str}
    return run


def build(connections=CONNECTIONS, calling=local, site=None, **settings):
    """The server with its tools. `site`: of wrap(). `settings`: more arguments of MCPServer()."""
    server = MCPServer("geo", instructions=descriptions.INSTRUCTIONS, **settings)
    for fn in tools.TOOLS:
        needs = descriptions.NEEDS[fn.__name__]
        server.tool(name=fn.__name__, description=descriptions.TOOLS[fn.__name__],
                    annotations=ToolAnnotations(readOnlyHint=needs == roles.READ, openWorldHint=False,
                                                destructiveHint=fn.__name__ == descriptions.APPLIES),
                    structured_output=False)(
            wrap(fn, needs, descriptions.WEB_TEXT[fn.__name__], connections, calling, site))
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


async def health(_request):
    """For the platform's health check: no token, no database."""
    return PlainTextResponse("ok")


def http_app(access, hosts, connections=CONNECTIONS, pages=(), site=None, unknown=None):
    """The hosted app: the server over streamable HTTP at /mcp (stateless, JSON replies). `access`: who may call it, an
    oauth.NamedTokens or an oauth.SignIn. `hosts`: the public host names the SDK's DNS-rebinding check accepts
    (Railway's domain). `pages`: the web app's (path, method, endpoint) (web.app.endpoints()), each with a guard of its
    own; `site`: their address; `unknown`: what answers for an address that isn't there (web.app.unknown())."""
    from mcp.server.transport_security import TransportSecuritySettings
    allowed = [h for host in hosts for h in (host, f"{host}:*")]
    mcp = build(connections, hosted, site, **access.settings())
    for path, method, endpoint in [("/health", "GET", health), *pages]:
        mcp.custom_route(path, methods=[method])(endpoint)
    app = mcp.streamable_http_app(
        streamable_http_path=oauth.MCP_PATH, stateless_http=True, json_response=True,
        transport_security=TransportSecuritySettings(allowed_hosts=allowed))
    if unknown:
        app.add_exception_handler(404, unknown)
    return oauth.protect(app)
