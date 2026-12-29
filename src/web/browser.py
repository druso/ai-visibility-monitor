"""What passes between the service and a browser: the cookies of signing in, the path to go on to afterwards, the
content policy."""
import posixpath
from urllib.parse import quote, unquote

from starlette.responses import RedirectResponse

from accounts import sessions, signin

SESSION = "__Host-geo_session"   # the session's value; browsers take a __Host- cookie from this host only
SIGNIN = "__Host-geo_signin"     # the `state` of the Google sign-in this browser started
FLAGS = {"path": "/", "secure": True, "httponly": True, "samesite": "lax"}
MAX_NEXT = 1000


def content_policy(forms_to=""):
    """No script, no inline style, nothing from elsewhere, in nobody's frame; forms go to this site, and to `forms_to`:
    an origin that one of ours redirects to, since browsers check every step of the way."""
    return (f"default-src 'none'; style-src 'self'; form-action 'self'{forms_to and ' '}{forms_to}; base-uri 'none'; "
            "frame-ancestors 'none'")


def to(path, session=None):
    """Go to this path of ours; with `session`, signed in: the cookie's value."""
    reply = RedirectResponse(path, status_code=303)
    if session:
        reply.set_cookie(SESSION, session, max_age=int(sessions.LIFETIME.total_seconds()), **FLAGS)
    return reply


def to_google(address, state):
    reply = RedirectResponse(address, status_code=303)
    reply.set_cookie(SIGNIN, state, max_age=int(signin.PENDING.total_seconds()), **FLAGS)
    return reply


def forget(reply, cookie):
    """Have the browser drop this cookie."""
    reply.delete_cookie(cookie, **FLAGS)
    return reply


def here(request):
    """The path of this request with its query, as sent."""
    query = request.scope["query_string"].decode("latin-1")
    path = request.scope.get("raw_path") or quote(request.scope["path"]).encode()
    return path.decode("latin-1") + (f"?{query}" if query else "")


def safe_next(text):
    """`text` if it is a path of this site to go on to after signing in, else /. Browsers read a leading // or /\\ as
    another site, drop tabs and line breaks before they look, and go to /login for /x/../login too."""
    if (not text or len(text) > MAX_NEXT or not text.startswith("/") or text.startswith("//") or "\\" in text
            or not text.isascii() or not text.isprintable() or " " in text):
        return "/"
    path = posixpath.normpath(unquote(text.partition("?")[0].partition("#")[0]))
    return "/" if path == "/logout" or f"{path}/".startswith("/login/") else text


def with_next(path, next_path):
    """This path of ours, carrying the one to go on to."""
    return path if next_path == "/" else f"{path}?next={quote(next_path, safe='')}"
