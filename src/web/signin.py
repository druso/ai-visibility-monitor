"""The login page and what its two ways in do. Both end in the same session. The steps on the database are in
accounts/signin.py; hashing and asking Google come between them, each in a waiting line and with no connection open."""
import hmac

import anyio

from accounts import database, google, passwords, sessions, signin
from accounts.line import Busy
from web import browser

REFUSED = "Wrong username or password, or too many tries. Try again in 15 minutes."
BUSY = "Too many people are signing in right now. Try again shortly."
NO_ACCESS = "This Google account has no access here. Ask an admin to add it."
FAILED = "The sign-in with Google failed. Try again."
CANCELLED = "The sign-in with Google was cancelled."
# A refused password takes a whole number of these: with a person's name the database has a row to write, which could be
# told from the time alone.
REFUSAL_S = 1.0


async def show(visit):
    next_path = browser.safe_next(visit.request.query_params.get("next"))
    if await visit.signed_in():
        return browser.to(next_path)
    return _page(visit, next_path)


async def password(visit):
    next_path, started = browser.safe_next(visit.form.get("next")), anyio.current_time()
    try:
        value = await _with_password(visit)
    except Busy:
        visit.log(503, "the waiting line is full")
        return _page(visit, next_path, BUSY, 503)
    except signin.Refused as e:
        visit.log(403, str(e))
        await _whole_seconds(started)
        return _page(visit, next_path, REFUSED, 403)
    except Exception:   # an error too could come sooner for a name that is nobody's
        await _whole_seconds(started)
        raise
    return browser.to(next_path, session=value)


async def _whole_seconds(started):
    await anyio.sleep(REFUSAL_S - (anyio.current_time() - started) % REFUSAL_S)


async def _with_password(visit):
    username, given = visit.form.get("username", "").strip().lower(), visit.form.get("password", "")
    with passwords.line.place():
        tried = await database.run(signin.attempt, username)
        right = await passwords.line.run(passwords.matches, given, tried.password_hash or passwords.nobodys())
        if not right or not tried.password_hash:
            raise signin.Refused(tried.refused)
        return await database.run(signin.with_password, tried, visit.request.cookies.get(browser.SESSION))


async def to_google(visit):
    if not visit.site.google:
        return visit.not_found()
    next_path = browser.safe_next(visit.form.get("next"))
    try:
        async with signin.beginning.turn():
            pending = await database.run(signin.begin, next_path)
    except Busy:
        visit.log(503, "the waiting line to begin with Google is full")
        return _page(visit, next_path, BUSY, 503)
    return browser.to_google(visit.site.google.address(pending), pending.state)


async def from_google(visit):
    if not visit.site.google:
        return visit.not_found()
    return browser.forget(await _from_google(visit), browser.SIGNIN)


async def _from_google(visit):
    asked, state = visit.request.query_params, visit.request.cookies.get(browser.SIGNIN, "")
    ours = state and hmac.compare_digest(asked.get("state", "").encode(), state.encode())
    pending = await database.run(signin.take, state) if ours else None
    if not pending:
        visit.log(400, "no such Google sign-in under way in this browser, or it took too long")
        return _page(visit, "/", FAILED, 400)
    next_path = browser.safe_next(pending.next)
    if asked.get("error") == "access_denied":
        return _page(visit, next_path, CANCELLED)
    try:
        if not asked.get("code"):
            raise google.Failed("Google sent no code")
        with google.line.place():
            identity = await google.line.run(visit.site.google.identity, asked["code"], pending)
        value = await database.run(signin.with_google, identity, visit.request.cookies.get(browser.SESSION))
    except Busy:
        visit.log(503, "the waiting line for Google is full")
        return _page(visit, next_path, BUSY, 503)
    except google.Failed as e:
        visit.log(400, str(e))
        return _page(visit, next_path, FAILED, 400)
    except signin.Refused as e:
        visit.log(403, str(e))
        return _page(visit, next_path, NO_ACCESS, 403)
    return browser.to(next_path, session=value)


async def out(visit):
    await database.run(sessions.end, visit.request.cookies[browser.SESSION])
    return browser.forget(browser.to("/login"), browser.SESSION)


def _page(visit, next_path, message=None, status=200):
    reply = visit.render("login.html", status, next=next_path, message=message)
    if visit.site.google:   # its button's form goes on to Google
        reply.headers["content-security-policy"] = browser.content_policy(forms_to=google.AUTHORIZE.partition("/o/")[0])
    return reply
