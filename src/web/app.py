"""The web app's routes, the guard in front of them, and the headers of every reply.

ROUTES is every page and the permission it needs, or PUBLIC. The guard reads the session and its account on each
request and checks that permission before the page's function runs, and that a form comes from our own page
(docs/development.md, "Access"). A page's function takes a Visit and returns a Response."""
import hmac
import json
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

import jinja2
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse

from accounts import database, roles, sessions
from web import home, people

HERE = Path(__file__).parent
PUBLIC = "public"                  # what a route declares that anyone may open
COOKIE = "__Host-geo_session"      # the session's value; browsers take a __Host- cookie from this host only
MAX_FORM, MAX_FIELDS = 16 * 1024, 30
LOOPBACK = ("localhost", "127.0.0.1", "::1")

# No script, no inline style, nothing from elsewhere, in nobody's frame.
CONTENT_POLICY = ("default-src 'none'; style-src 'self'; form-action 'self'; base-uri 'none'; "
                  "frame-ancestors 'none'")
HEADERS = {
    "content-security-policy": CONTENT_POLICY,
    "x-frame-options": "DENY",
    "x-content-type-options": "nosniff",
    "referrer-policy": "same-origin",   # not no-referrer: browsers would then send `Origin: null` with our own forms
    "cache-control": "no-store",
    "x-robots-tag": "noindex, nofollow",
}
HTTPS_ONLY = {"strict-transport-security": "max-age=31536000"}

_templates = jinja2.Environment(loader=jinja2.FileSystemLoader(HERE / "templates"), autoescape=True,
                                undefined=jinja2.StrictUndefined, trim_blocks=True, lstrip_blocks=True)


@dataclass(frozen=True)
class Site:
    """This service as its visitors see it."""
    origin: str               # https://<host>, or http:// on a loopback address
    token_names: tuple = ()   # of the MCP tokens: no person may have one of these names


@dataclass
class Visit:
    """One request, as the guard hands it to a page's function."""
    site: Site
    request: Request
    session: sessions.Session | None = None   # None on a public page
    form: dict = field(default_factory=dict)  # a POST's fields

    def render(self, template, status=200, **values):
        page = _templates.get_template(template).render(
            session=self.session, site=self.site, may=self.may, permissions=roles, **values)
        return HTMLResponse(page, status)

    def may(self, permission):
        return self.session is not None and roles.allows(self.session.role, permission)


@dataclass(frozen=True)
class Page:
    path: str
    show: Callable    # async, Visit -> Response
    needs: str        # a permission of accounts/roles.py, or PUBLIC
    method: str = "GET"

    def __post_init__(self):
        if self.needs != PUBLIC and self.needs not in roles.PERMISSIONS:
            raise ValueError(f"{self.path} needs {self.needs!r}, which is no permission")


async def stylesheet(visit):
    return FileResponse(HERE / "static" / "style.css", media_type="text/css")


ROUTES = (
    Page("/static/style.css", stylesheet, PUBLIC),
    Page("/", home.show, roles.READ),
    Page("/people", people.show, roles.PEOPLE),
    Page("/people", people.add, roles.PEOPLE, "POST"),
    Page("/people/{username}", people.show_one, roles.PEOPLE),
    Page("/people/{username}/change", people.change, roles.PEOPLE, "POST"),
    Page("/people/{username}/reset", people.reset, roles.PEOPLE, "POST"),
    Page("/people/{username}/remove", people.remove, roles.PEOPLE, "POST"),
)


def origin(host):
    """The address browsers show for this public host, with its port if it has one: http only on this computer."""
    return f"{'http' if urlsplit('//' + host).hostname in LOOPBACK else 'https'}://{host}"


def endpoints(site, routes=ROUTES):
    """[(path, method, endpoint)] for the MCP app, each behind the guard; `endpoint.needs` is what it declares."""
    return [(page.path, page.method, _guarded(site, page)) for page in routes]


# ---- The guard -----------------------------------------------------------------------------------------------------

def _guarded(site, page):
    async def endpoint(request):
        visit = Visit(site, request)
        try:
            return await _answer(visit, page)
        except HTTPException as e:   # a form that can't be read
            return _refused(visit, page, e.status_code, "This form can't be read. Go back and try again.")
        except Exception as e:   # noqa: BLE001: the message could hold what was typed, so it is never shown nor logged
            log(page, visit, 500, f"{type(e).__name__} at {_where(e)}")
            return visit.render("message.html", 500, title="Something went wrong",
                                text="The error was logged. Try again in a moment.")
    endpoint.needs = page.needs
    return endpoint


async def _answer(visit, page):
    request = visit.request
    if page.method == "POST" and request.headers.get("origin") != visit.site.origin:
        return _refused(visit, page, 403, "This form was not sent from this site. Open the page again and retry.")
    if page.needs != PUBLIC:
        value = request.cookies.get(COOKIE)
        visit.session = await database.run(sessions.find, value) if value else None
        if visit.session is None:
            return visit.render("message.html", 401, title="Sign in", text="You are not signed in.")
        if not visit.may(page.needs):
            return _refused(visit, page, 403, f"Your role, {visit.session.role}, doesn't allow this. Ask an admin.")
    if page.method == "POST":
        visit.form = await _form(request)
        if visit.session and not hmac.compare_digest(visit.form.get("csrf", "").encode(),
                                                     visit.session.csrf.encode()):
            return _refused(visit, page, 403, "This form is from an earlier session. Open the page again and retry.")
    return await page.show(visit)


async def _form(request):
    """A form's text fields. HTTPException when it is too long or malformed."""
    read = 0

    async def receive():
        nonlocal read
        message = await request.receive()
        read += len(message.get("body", b""))
        if read > MAX_FORM:
            raise HTTPException(413)
        return message
    sent = await Request(request.scope, receive).form(max_files=0, max_fields=MAX_FIELDS)
    return {name: value for name, value in sent.items() if isinstance(value, str)}


def _refused(visit, page, status, text):
    log(page, visit, status, text)
    return visit.render("message.html", status, title="Not possible", text=text)


def log(page, visit, status, reason):
    """One JSON line on stdout for a request that was refused or failed: the route as declared, never the address
    asked for, the form or the cookie."""
    print(json.dumps({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                      "who": visit.session.username if visit.session else None, "page": page.path,
                      "method": page.method, "status": status, "reason": reason}, ensure_ascii=False), flush=True)


def _where(e):
    """The last line of our own code that an exception passed."""
    ours = [f for f in traceback.extract_tb(e.__traceback__) if f.filename.startswith(str(HERE.parent))]
    return f"{Path(ours[-1].filename).name}:{ours[-1].lineno}" if ours else "an unknown line"


# ---- Headers -------------------------------------------------------------------------------------------------------

class Headers:
    """ASGI middleware around the whole service: HEADERS on every reply, redirects and errors included, unless the
    reply sets its own."""

    def __init__(self, app, https):
        self.app = app
        self.headers = [(k.encode(), v.encode()) for k, v in {**HEADERS, **(HTTPS_ONLY if https else {})}.items()]

    async def __call__(self, scope, receive, send):
        async def with_headers(message):
            if message["type"] == "http.response.start":
                own = {name.lower() for name, _ in message.get("headers", [])}
                message = {**message, "headers": [*message.get("headers", []),
                                                  *(h for h in self.headers if h[0] not in own)]}
            await send(message)
        await self.app(scope, receive, with_headers if scope["type"] == "http" else send)
