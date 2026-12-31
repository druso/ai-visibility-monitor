"""The web app's routes, the guard in front of them, and the headers of every reply.

ROUTES is every page and the permission it needs, or SIGNED_IN, or PUBLIC. The guard reads the session and its account
on each request and checks that permission before the page's function runs, and that a form comes from our own page
(docs/development.md, "Access"). Without a session it sends the browser to the login page, and while the person's
password is a temporary one, to their account. A page's function takes a Visit and returns a Response."""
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
from starlette.responses import HTMLResponse, Response

from accounts import database, roles, sessions
from accounts.google import Client
from figures import basis, definitions
from figures.fields import CannotAnswer
from storage import db
from web import (about, account, address, answers, browser, configuration, connect, dashboards, pages, people, prompts, reading,
                 signin, text)

HERE = Path(__file__).parent
# The stylesheet: the tokens, base elements and layout, then each component's own (templates/components/), by name.
STYLESHEET = "\n".join(p.read_text(encoding="utf-8") for p in
                       (HERE / "static" / "style.css", *sorted(HERE.glob("templates/components/*/*.css"))))
PUBLIC = "public"         # what a route declares that anyone may open
SIGNED_IN = "signed in"   # ... and one for everyone with an account, whatever their role
MAX_FORM, MAX_FIELDS = 16 * 1024, 30
LOOPBACK = ("localhost", "127.0.0.1", "::1")

HEADERS = {
    "content-security-policy": browser.content_policy(),
    "x-frame-options": "DENY",
    "x-content-type-options": "nosniff",
    "referrer-policy": "same-origin",   # not no-referrer: browsers would then send `Origin: null` with our own forms
    "cache-control": "no-store",
    "x-robots-tag": "noindex, nofollow",
}
HTTPS_ONLY = {"strict-transport-security": "max-age=31536000"}

_templates = jinja2.Environment(loader=jinja2.FileSystemLoader(HERE / "templates"), autoescape=True,
                                undefined=jinja2.StrictUndefined, trim_blocks=True, lstrip_blocks=True)
_templates.globals |= {"engine_names": basis.ENGINE_NAMES, "owner_words": definitions.OWNERS, "is_web": text.is_web,
                       "view": address.VIEW,
                       "in_sentence": text.in_sentence, "field_labels": text.field_labels}
_templates.filters |= {"snippet": text.snippet, "when": text.when, "timed": text.timed, "in_words": text.in_words}


@dataclass(frozen=True)
class Site:
    """This service as its visitors see it."""
    origin: str               # https://<host>, or http:// on a loopback address
    token_names: tuple = ()   # of the MCP tokens: no person may have one of these names
    google: Client | None = None   # None: this instance has no sign-in with Google
    connect: Callable = db.connect_readonly   # what the pages that show the data read on
    settings: str | None = None   # the settings app's address, where the configuration is changed

    @property
    def host(self):
        return self.origin.partition("://")[2]


@dataclass
class Visit:
    """One request, as the guard hands it to a page's function."""
    site: Site
    page: "Page"
    request: Request
    session: sessions.Session | None = None   # None on a public page
    form: dict = field(default_factory=dict)  # a POST's fields
    pinned: tuple = ()                        # the dashboards in the menu

    def render(self, template, status=200, **values):
        page = _templates.get_template(template).render(
            session=self.session, site=self.site, may=self.may, permissions=roles, pinned=self.pinned,
            **values)
        return HTMLResponse(page, status)

    def may(self, permission):
        return self.session is not None and roles.allows(self.session.role, permission)

    async def signed_in(self):
        """The session of the browser's cookie as it is now, or None. The guard has asked already, but on a public
        page."""
        value = self.request.cookies.get(browser.SESSION)
        self.session = await database.run(sessions.find, value) if value else None
        return self.session

    async def with_menu(self):
        """The dashboards of the menu, for who may see them."""
        if not self.session.must_choose and self.may(roles.READ):
            self.pinned = await reading.pinned(self.site.connect)

    def refuse(self, status, text):
        self.log(status, text)
        return self.render("message.html", status, title="Not possible", text=text)

    def not_found(self, text="There is no such page."):
        return self.render("message.html", 404, title="Not found", text=text)

    def log(self, status, reason):
        """One JSON line on stdout for a request that was refused or failed: the route as declared, never the address
        asked for, the form or the cookie."""
        line = json.dumps({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                           "who": self.session.username if self.session else None, "page": self.page.path,
                           "method": self.page.method, "status": status, "reason": reason}, ensure_ascii=False)
        print(line + "\n", end="", flush=True)   # in one go: the MCP calls write there too

@dataclass(frozen=True)
class Page:
    path: str
    show: Callable    # async, Visit -> Response
    needs: str        # a permission of accounts/roles.py, SIGNED_IN or PUBLIC
    method: str = "GET"
    with_temporary: bool = False   # opens while the person has yet to choose their password

    def __post_init__(self):
        if self.needs not in (PUBLIC, SIGNED_IN) and self.needs not in roles.PERMISSIONS:
            raise ValueError(f"{self.path} needs {self.needs!r}, which is no permission")


async def nothing_there(visit):
    """Any address that is no page's. With the menu for whoever is signed in."""
    if await visit.signed_in():
        await visit.with_menu()
    return visit.not_found()


async def stylesheet(visit):
    return Response(STYLESHEET, media_type="text/css")


GOOGLE_CALLBACK = "/login/google/callback"
ROUTES = (
    Page("/static/style.css", stylesheet, PUBLIC),
    Page("/login", signin.show, PUBLIC),
    Page("/login", signin.password, PUBLIC, "POST"),
    Page("/login/google", signin.to_google, PUBLIC, "POST"),
    Page(GOOGLE_CALLBACK, signin.from_google, PUBLIC),
    Page("/logout", signin.out, SIGNED_IN, "POST", with_temporary=True),
    Page("/account", account.show, SIGNED_IN, with_temporary=True),
    Page("/account", account.change_password, SIGNED_IN, "POST", with_temporary=True),
    Page("/account/disconnect", account.disconnect, SIGNED_IN, "POST"),
    Page("/connect", connect.show, roles.READ),
    Page("/connect", connect.answer, roles.READ, "POST"),
    Page("/", dashboards.home, roles.READ),
    Page("/dashboards", dashboards.show, roles.READ),
    Page("/dashboards/{dashboard}", dashboards.show_one, roles.READ),
    Page("/about", about.show, roles.READ),
    Page("/prompts", prompts.show, roles.READ),
    Page("/answers", answers.show, roles.READ),
    Page("/answers/{answer}", answers.show_one, roles.READ),
    Page("/pages", pages.show, roles.READ),
    Page("/pages/{page}", pages.show_one, roles.READ),
    Page("/configuration", configuration.show, roles.READ),
    Page("/configuration/health", configuration.show_health, roles.READ),
    Page("/configuration/history", configuration.show_history, roles.READ),
    Page("/configuration/logs", configuration.show_logs, roles.CONFIGURE),
    Page("/configuration/logs/{log}", configuration.show_log, roles.CONFIGURE),
    Page("/configuration/{section}", configuration.show_section, roles.READ),   # after those with a name of their own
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


def unknown(site):
    """What answers for an address that is no page's nor the MCP server's, as a Starlette exception handler."""
    endpoint = _guarded(site, Page("no page", nothing_there, PUBLIC))

    async def handler(request, _error):
        return await endpoint(request)
    return handler


# ---- The guard -----------------------------------------------------------------------------------------------------

def _guarded(site, page):
    async def endpoint(request):
        visit = Visit(site, page, request)
        try:
            return await _answer(visit)
        except CannotAnswer as e:   # an address that asks for what isn't there: said to them, not logged
            return visit.render("message.html", 400, title="Not possible", text=str(e), again=request.url.path)
        except HTTPException as e:   # a form that can't be read
            return visit.refuse(e.status_code, "This form can't be read. Go back and try again.")
        except Exception as e:   # noqa: BLE001: the message could hold what was typed, so it is never shown nor logged
            visit.log(500, f"{type(e).__name__} at {_where(e)}")
            return visit.render("message.html", 500, title="Something went wrong",
                                text="The error was logged. Try again in a moment.")
    endpoint.needs = page.needs
    return endpoint


async def _answer(visit):
    request, page = visit.request, visit.page
    if page.method == "POST" and request.headers.get("origin") != visit.site.origin:
        return visit.refuse(403, "This form was not sent from this site. Open the page again and retry.")
    if page.needs != PUBLIC:
        back = browser.safe_next(browser.here(request)) if page.method == "GET" else "/"
        if not await visit.signed_in():
            return browser.to(browser.with_next("/login", back))
        if visit.session.must_choose and not page.with_temporary:
            return browser.to(browser.with_next("/account", back))
        if page.needs != SIGNED_IN and not visit.may(page.needs):
            return visit.refuse(403, f"Your role, {visit.session.role}, doesn't allow this. Ask an admin.")
    if page.method == "POST":
        visit.form = await _form(request)
        if visit.session and not hmac.compare_digest(visit.form.get("csrf", "").encode(),
                                                     visit.session.csrf.encode()):
            return visit.refuse(403, "This form is from an earlier session. Open the page again and retry.")
    if visit.session:
        await visit.with_menu()
    return await page.show(visit)


async def _form(request):
    """A form's text fields. HTTPException when it is too long or malformed, or holds half a character: its sender
    chooses the encoding, and that would fail later, where the text is first used."""
    read = 0

    async def receive():
        nonlocal read
        message = await request.receive()
        read += len(message.get("body", b""))
        if read > MAX_FORM:
            raise HTTPException(413)
        return message
    try:
        sent = await Request(request.scope, receive).form(max_files=0, max_fields=MAX_FIELDS)
        fields = {name: value for name, value in sent.items() if isinstance(value, str)}
        "".join([*fields, *fields.values()]).encode()
    except UnicodeError:
        raise HTTPException(400) from None
    return fields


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
