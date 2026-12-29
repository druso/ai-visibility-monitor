"""The question an assistant's sign-in ends in: may it use this instance as you? It is always asked, since anyone can
register an assistant under any name: without it, a link would be enough to connect a stranger's program to someone who
is signed in. The records are in accounts/grants.py; the assistant comes here from mcpserver/oauth.py."""
import re
from urllib.parse import urlsplit

from accounts import database, grants

REQUEST = re.compile(r"[A-Za-z0-9_-]{43}")
GONE = "This request was answered already, or is more than 10 minutes old. Start again from your assistant."


async def show(visit):
    value = visit.request.query_params.get("request", "")
    asked = REQUEST.fullmatch(value) and await database.run(grants.asked, value)
    if not asked:
        return _gone(visit)
    assistant, address = asked
    parts = urlsplit(address)
    return visit.render("connect.html", request=value, assistant=assistant, address=address, host=parts.hostname,
                        local=parts.scheme == "http")   # only an address of the person's own computer has no https


async def answer(visit):
    value, allowed = visit.form.get("request", ""), visit.form.get("answer") == "allow"
    if not REQUEST.fullmatch(value):
        return _gone(visit)
    address = await (database.run(grants.allow, visit.session, value) if allowed else
                     database.run(grants.refuse, value))
    if not address:
        return _gone(visit)
    # A page and not a redirect: the page's form may only lead to this site, and browsers check every step of the way.
    return visit.render("onward.html", address=address, allowed=allowed)


def _gone(visit):
    return visit.refuse(400, GONE)
