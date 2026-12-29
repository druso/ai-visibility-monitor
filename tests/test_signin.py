"""Signing in (docs/accounts.md): by password and with Google, the limit on tries, the waiting line, the temporary
password, how a session ends, the path to go on to, and what is stored and logged of all this.
Run with: .venv/bin/pytest"""
import base64
import hashlib
import json
import re
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import anyio
import anyio.to_thread
import pytest
import requests
from starlette.testclient import TestClient

import mcp_server
from accounts import database, google, passwords, people, roles, sessions, signin
from accounts.line import Busy, Line
from conftest import DATABASES, accounts_database
from storage import db
from web import app as web, browser, signin as pages

HOST = "geo.orchardhall.example"
ORIGIN = f"https://{HOST}"
TOKENS = {"kiosk": "k" * 40}
CLIENT = google.Client("client-7", "google-secret-7", f"{ORIGIN}/login/google/callback")
PASSWORD, OWN = "temp-orar-dpas-word", "a walk in the garden"
EMAIL = "bea@orchardhall.example"


@pytest.fixture(params=DATABASES)
def con(request, tmp_path, monkeypatch):
    """ada, an admin, and bea, a reader, who both have chosen the password OWN; bea has a Google email too."""
    monkeypatch.setattr(passwords, "N", 2 ** 4)   # a real one takes a third of a second
    monkeypatch.setattr(pages, "REFUSAL_S", 0.001)
    with accounts_database(request.param, tmp_path) as c:
        people.add(c, people.CLI, "ada", roles.ADMIN, passwords.hashed(OWN))
        people.add(c, people.CLI, "bea", "reader", passwords.hashed(OWN), EMAIL)
        c.execute("UPDATE accounts SET password_temporary_until = NULL")
        c.commit()
        yield c


@pytest.fixture
def new(con):
    """A new browser, which keeps its cookies."""
    app = mcp_server.http_app(TOKENS, HOST, CLIENT)
    return lambda: TestClient(app, base_url=ORIGIN, follow_redirects=False)


@pytest.fixture
def still_open(monkeypatch):
    """How many of the accounts' connections are open, when called."""
    connect, connections = database.connect, []

    def counted():
        connections.append(connect())
        return connections[-1]

    def is_open(c):
        if db.is_postgres():
            return not c.raw.closed
        try:
            return bool(c.total_changes + 1)
        except sqlite3.ProgrammingError:
            return False
    monkeypatch.setattr(database, "connect", counted)
    return lambda: sum(is_open(c) for c in connections)


def post(client, path, origin=ORIGIN, **fields):
    return client.post(path, headers={"origin": origin}, data=fields)


def login(client, username="bea", password=OWN, **fields):
    return post(client, "/login", username=username, password=password, **fields)


def signed_in(client):
    return client.get("/").status_code == 200


def csrf(client):
    return re.search(r'name="csrf" value="([^"]+)"', client.get("/account").text)[1]


def one(con, sql, *args):
    value = con.execute(sql, args).fetchone()[0]
    con.commit()
    return value


def change(con, sql, *args):
    con.execute(sql, args)
    con.commit()


def ago(**time_):
    return (datetime.now(timezone.utc) - timedelta(**time_)).isoformat(timespec="seconds")


def said(reply):
    return re.search(r'role="alert">([^<]*)<', reply.text)[1]


# ---- Password ------------------------------------------------------------------------------------------------------

def test_the_right_password_opens_a_session(new, con):
    client = new()
    page = client.get("/people?x=1")
    assert (page.status_code, page.headers["location"]) == (303, "/login?next=%2Fpeople%3Fx%3D1")
    form = client.get(page.headers["location"])
    assert 'name="next" value="/people?x=1"' in form.text
    reply = login(client, " Bea ", next="/people?x=1")
    assert (reply.status_code, reply.headers["location"]) == (303, "/people?x=1")
    assert re.fullmatch(r"__Host-geo_session=[\w-]{43}; HttpOnly; Max-Age=2592000; Path=/; SameSite=lax; Secure",
                        reply.headers["set-cookie"])
    assert signed_in(client) and one(con, "SELECT last_signin_at FROM accounts WHERE username = 'bea'")
    assert one(con, "SELECT COUNT(*) FROM signin_failures") == 0
    again = client.get("/login?next=/account")
    assert (again.status_code, again.headers["location"]) == (303, "/account")


def test_every_refusal_is_the_same(new, con, monkeypatch):
    change(con, "UPDATE accounts SET password_hash = NULL WHERE username = 'bea'")
    people.add(con, people.CLI, "cleo", "reader", passwords.hashed(PASSWORD))
    people.add(con, people.CLI, "dan", "reader", passwords.hashed(OWN))
    change(con, "UPDATE accounts SET password_temporary_until = ? WHERE username = 'cleo'", ago(seconds=1))
    for _ in range(signin.MAX_FAILURES):
        login(new(), "dan", "wrong")
    hashed, scrypt = [], hashlib.scrypt
    monkeypatch.setattr(passwords.hashlib, "scrypt", lambda given, **how: hashed.append(
        (how["n"], how["r"], how["p"])) or scrypt(given, **how))
    replies = [login(new(), *who) for who in (("ada", "wrong"), ("nobody", OWN), ("bea", OWN), ("cleo", PASSWORD),
                                              ("dan", OWN), ("", ""), ("a\x00b", OWN), ("x" * 5000, OWN))]
    assert {(r.status_code, r.text, r.headers.get("set-cookie")) for r in replies} == {
        (403, replies[0].text, None)}
    assert said(replies[0]) == pages.REFUSED
    assert hashed == [(2 ** 4, passwords.R, passwords.P)] * len(replies)   # each with the same work, done once


def test_a_refusal_takes_a_whole_number_of_its_time(new, monkeypatch):
    monkeypatch.setattr(pages, "REFUSAL_S", 0.5)
    compared = passwords.matches
    for username, takes, least in (("ada", 0, 0.5), ("nobody", 0, 0.5), ("ada", 0.6, 1.0)):
        monkeypatch.setattr(passwords, "matches", lambda *a: time.sleep(takes) or compared(*a))
        start = time.monotonic()
        login(new(), username, "wrong")
        assert time.monotonic() - start >= least


def test_an_error_too_takes_whole_seconds(new, monkeypatch):
    def breaks(*args):
        raise RuntimeError
    monkeypatch.setattr(pages, "REFUSAL_S", 0.4)
    monkeypatch.setattr(passwords, "matches", breaks)
    for username in ("ada", "nobody"):
        start = time.monotonic()
        assert login(new(), username).status_code == 500
        assert time.monotonic() - start >= 0.4


@pytest.mark.parametrize("name, value, charset", [
    ("password", b"+2AA-", "utf-7"), ("username", b"+2AA-", "utf-7"), ("+2AA-", b"x", "utf-7")])
def test_a_form_with_half_a_character_reaches_no_page(new, con, monkeypatch, name, value, charset):
    monkeypatch.setattr(database, "connect", lambda: pytest.fail("asked the database"))
    part = f'--b\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'.encode() + value + b"\r\n--b--\r\n"
    reply = new().post("/login", content=part, headers={
        "origin": ORIGIN, "content-type": f"multipart/form-data; boundary=b; charset={charset}"})
    assert reply.status_code == 400 and "be read. Go back" in reply.text


def test_nobodys_hash_takes_no_hashing_of_its_own(monkeypatch):
    monkeypatch.setattr(passwords.hashlib, "scrypt", lambda *a, **k: pytest.fail("hashed"))
    assert passwords.nobodys().count("$") == 5


def test_ten_failures_close_the_password_until_they_age_out(new, con):
    for _ in range(9):
        login(new(), "bea", "wrong")
    assert login(new()).status_code == 303                  # nine don't
    login(new(), "bea", "wrong")
    assert login(new()).status_code == 403                  # the right one too
    assert login(new(), "ada").status_code == 303           # nobody else's
    assert one(con, "SELECT COUNT(*) FROM signin_failures") == 10   # refused tries add none
    change(con, "UPDATE signin_failures SET at = ?", ago(minutes=14))
    assert login(new()).status_code == 403
    change(con, "UPDATE signin_failures SET at = ?", ago(minutes=16))
    assert login(new()).status_code == 303
    assert one(con, "SELECT COUNT(*) FROM signin_failures") == 0   # the old ones are deleted


def test_a_reset_forgets_the_failures(new, con):
    for _ in range(signin.MAX_FAILURES):
        login(new(), "bea", "wrong")
    people.reset(con, people.CLI, "bea", passwords.hashed(PASSWORD))
    con.commit()
    assert login(new(), "bea", PASSWORD).status_code == 303


def test_a_name_that_is_nobodys_leaves_no_row(new, con):
    for typed in ("nobody", OWN, "bea@orchardhall.example"):
        login(new(), typed, "wrong")
    assert one(con, "SELECT COUNT(*) FROM signin_failures") == 0


def test_tries_at_the_same_moment_count_one_by_one(con, monkeypatch):
    """Each on its own connection, all before the first has compared its password."""
    for _ in range(signin.MAX_FAILURES - 3):
        signin.attempt(con, "bea")
    con.commit()
    ready = threading.Barrier(8)

    def tries(_):
        c = database.connect()
        try:
            ready.wait(10)
            tried = signin.attempt(c, "bea")
            c.commit()
            return tried.password_hash is not None
        finally:
            c.close()
    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(tries, range(8))) == 3


@pytest.mark.parametrize("meanwhile, why", [
    (lambda c: people.remove(c, people.CLI, "bea"), "changed meanwhile"),
    (lambda c: people.reset(c, people.CLI, "bea", passwords.hashed(PASSWORD)), "changed meanwhile")])
def test_no_session_for_an_account_that_changed_while_the_password_was_compared(new, con, monkeypatch, capsys,
                                                                               meanwhile, why):
    compared = passwords.matches

    def slow(given, stored):
        c = database.connect()
        meanwhile(c)
        c.commit()
        c.close()
        return compared(given, stored)
    monkeypatch.setattr(passwords, "matches", slow)
    assert said(login(new())) == pages.REFUSED
    assert one(con, "SELECT COUNT(*) FROM sessions") == 0 and why in capsys.readouterr().out


def test_a_sign_in_never_keeps_the_cookie_it_came_with(new, con):
    client = new()
    client.cookies.set(browser.SESSION, "planted", domain=HOST)
    planted = client.get("/")
    assert planted.status_code == 303
    login(client)
    first = client.cookies.get(browser.SESSION, domain=HOST) or list(client.cookies.jar)[-1].value
    assert first != "planted" and one(con, "SELECT COUNT(*) FROM sessions") == 1
    other = new()
    other.cookies.set(browser.SESSION, first)
    assert login(other).status_code == 303                      # signs in again: the former session ends
    old = new()
    old.cookies.set(browser.SESSION, first)
    assert not signed_in(old) and one(con, "SELECT COUNT(*) FROM sessions") == 1


def test_the_login_form_is_refused_from_elsewhere(new, con):
    for path in ("/login", "/login/google"):
        for origin in ("null", "https://elsewhere.example"):
            assert post(new(), path, origin, username="bea", password=OWN).status_code == 403
        assert new().post(path, data={"username": "bea", "password": OWN}).status_code == 403
    assert one(con, "SELECT COUNT(*) FROM sessions") == one(con, "SELECT COUNT(*) FROM pending_signins") == 0


# ---- The waiting line ----------------------------------------------------------------------------------------------

def test_a_full_line_refuses_logins_and_nothing_else(new, con, monkeypatch, still_open):
    hold, compared = threading.Event(), passwords.matches
    def slow(given, stored):
        hold.wait(20)
        return compared(given, stored)
    monkeypatch.setattr(passwords, "matches", slow)
    signed = {"cookie": f"{browser.SESSION}={_session(con, 'ada')}"}
    with new() as client, ThreadPoolExecutor(passwords.line.places) as pool:   # `with`: one event loop
        waiting = [pool.submit(client.post, "/login", headers={"origin": ORIGIN},
                               data={"username": "bea" if i % 2 else "nobody", "password": OWN})
                   for i in range(passwords.line.places)]
        try:
            until = time.monotonic() + 10
            while (passwords.line.taken < passwords.line.places or still_open()) and time.monotonic() < until:
                time.sleep(0.05)
            assert still_open() == 0   # none held while they wait or hash
            busy = client.post("/login", headers={"origin": ORIGIN}, data={"username": "ada", "password": OWN})
            assert (busy.status_code, said(busy)) == (503, pages.BUSY)
            ping = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers={
                "authorization": f"Bearer {TOKENS['kiosk']}", "accept": "application/json, text/event-stream"})
            assert ping.status_code == 200
            called = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                "name": "get_definitions", "arguments": {}}}, headers={
                "authorization": f"Bearer {TOKENS['kiosk']}", "accept": "application/json, text/event-stream"})
            assert called.status_code == 200 and "result" in called.json()
            assert client.get("/people", headers=signed).status_code == 200
        finally:
            hold.set()
        assert sorted({w.result().status_code for w in waiting}) == [303, 403]
    assert passwords.line.taken == 0


def _session(con, username):
    value = sessions.start(con, one(con, "SELECT id FROM accounts WHERE username = ?", username))
    con.commit()
    return value


def test_a_line_works_one_at_a_time_in_threads_of_its_own():
    line, lock, count = Line(at_once=1, waiting=5), threading.Lock(), {"now": 0, "peak": 0}

    def work():
        with lock:
            count["now"] += 1
            count["peak"] = max(count["peak"], count["now"])
        time.sleep(0.02)
        with lock:
            count["now"] -= 1

    async def main():
        everyones = anyio.to_thread.current_default_thread_limiter()
        everyones.total_tokens = 1
        async with everyones:   # the threads that all other work shares are taken
            with anyio.fail_after(5):
                async with anyio.create_task_group() as group:
                    for _ in range(5):
                        group.start_soon(line.run, work)
    anyio.run(main)
    assert count == {"now": 0, "peak": 1}


def test_a_new_password_waits_in_the_same_line(new, con, monkeypatch):
    client = new()
    login(client)
    token = csrf(client)
    monkeypatch.setattr(passwords.line, "taken", passwords.line.places)
    full = post(client, "/account", csrf=token, current=OWN, new=OWN + "s", again=OWN + "s")
    assert full.status_code == 503 and "busy" in said(full)
    assert one(con, "SELECT COUNT(*) FROM signin_failures") == 0


def test_a_flood_of_google_sign_ins_leaves_connections_to_the_pages(new, con, monkeypatch):
    hold, begin = threading.Event(), signin.begin
    count = {"begun": 0}

    def slow(*args):
        count["begun"] += 1
        hold.wait(20)
        return begin(*args)
    monkeypatch.setattr(signin, "begin", slow)
    signed = {"cookie": f"{browser.SESSION}={_session(con, 'ada')}"}
    with new() as client, ThreadPoolExecutor(11) as pool:
        waiting = [pool.submit(client.post, "/login/google", headers={"origin": ORIGIN}) for _ in range(11)]
        try:
            until = time.monotonic() + 10
            while (signin.beginning.taken < 11 or not count["begun"]) and time.monotonic() < until:
                time.sleep(0.01)
            busy = client.post("/login/google", headers={"origin": ORIGIN})
            assert (busy.status_code, said(busy)) == (503, pages.BUSY)
            assert client.get("/people", headers=signed).status_code == 200
            assert count["begun"] == 1
        finally:
            hold.set()
        assert {w.result().status_code for w in waiting} == {303}


def test_a_line_gives_its_place_back_when_the_work_fails():
    line = Line(at_once=1, waiting=0)
    with pytest.raises(RuntimeError, match="broken"):
        with line.place():
            with pytest.raises(Busy):
                with line.place():
                    pass
            raise RuntimeError("broken")
    with line.place():
        pass


# ---- The temporary password ----------------------------------------------------------------------------------------

def test_with_a_temporary_password_nothing_opens_until_they_choose_their_own(new, con):
    people.reset(con, people.CLI, "ada", passwords.hashed(PASSWORD))
    con.commit()
    client, elsewhere = new(), new()
    login(elsewhere, "ada", PASSWORD)
    login(client, "ada", PASSWORD, next="/people/bea")
    token = csrf(client)
    for page in web.ROUTES:
        if page.needs == web.PUBLIC or page.with_temporary:
            continue
        path = page.path.replace("{username}", "bea")
        if page.method == "GET":
            reply, want = client.get(path), browser.with_next("/account", path)
        else:
            reply, want = post(client, path, csrf=token, username="eve", role="reader", confirm="bea",
                               password="yes"), "/account"
        assert (reply.status_code, reply.headers["location"]) == (303, want), page
    assert [p["username"] for p in people.everyone(con)] == ["ada", "bea"]
    page = client.get("/account?next=/people/bea").text
    assert 'name="next" value="/people/bea"' in page and "<nav>" not in page and 'action="/logout"' in page
    for new_one, again, says in ((PASSWORD, PASSWORD, "other than the temporary"), ("short", "short", "12 characters"),
                                 (OWN, OWN + "x", "not the same")):
        refused = post(client, "/account", csrf=token, current=PASSWORD, new=new_one, again=again)
        assert refused.status_code == 400 and says in said(refused)
    assert post(client, "/account", csrf="x", current=PASSWORD, new=OWN, again=OWN).status_code == 403
    done = post(client, "/account", csrf=token, current=PASSWORD, new=OWN, again=OWN, next="/people/bea")
    assert (done.status_code, done.headers["location"]) == (303, "/people/bea")
    assert client.get("/people/bea").status_code == 200
    assert elsewhere.get("/account").headers["location"].startswith("/login")   # their other session ended
    assert login(new(), "ada", PASSWORD).status_code == 403 and login(new(), "ada").status_code == 303
    last = con.execute("SELECT editor, key, new FROM config_changes ORDER BY id DESC LIMIT 1").fetchone()
    assert (last["editor"], last["key"], json.loads(last["new"])["password"]) == ("ada", "ada", "chosen")


def test_a_temporary_password_ends_after_its_days(new, con):
    people.reset(con, people.CLI, "bea", passwords.hashed(PASSWORD))
    con.commit()
    client = new()
    login(client, "bea", PASSWORD)
    token = csrf(client)
    change(con, "UPDATE accounts SET password_temporary_until = ?", ago(seconds=1))
    assert said(login(new(), "bea", PASSWORD)) == pages.REFUSED
    late = post(client, "/account", csrf=token, current=PASSWORD, new=OWN, again=OWN)
    assert late.status_code == 400 and "expired" in said(late)


def test_changing_a_password(new, con):
    change(con, "UPDATE accounts SET username = 'bea-of-the-gardens' WHERE username = 'bea'")
    client, elsewhere = new(), new()
    login(client, "bea-of-the-gardens"), login(elsewhere, "bea-of-the-gardens")
    token = csrf(client)
    said_so = post(client, "/account", csrf=token, current=OWN, new="Bea-Of-The-Gardens", again="Bea-Of-The-Gardens")
    assert "username" in said(said_so)
    wrong = post(client, "/account", csrf=token, current="wrong", new=OWN + "s", again=OWN + "s")
    assert wrong.status_code == 403 and "not your current" in said(wrong)
    assert one(con, "SELECT COUNT(*) FROM signin_failures") == 1
    done = post(client, "/account", csrf=token, current=OWN, new=OWN + "s", again=OWN + "s")
    assert done.status_code == 200 and "is changed" in done.text
    assert signed_in(client) and not signed_in(elsewhere)
    for _ in range(signin.MAX_FAILURES):   # the same limit as the login page
        post(client, "/account", csrf=token, current="wrong", new=OWN, again=OWN)
    assert post(client, "/account", csrf=token, current=OWN + "s", new=OWN, again=OWN).status_code == 403


def test_a_reset_during_a_change_wins(new, con, monkeypatch):
    client, hashed = new(), passwords.hashed
    login(client)
    token, given = csrf(client), hashed(PASSWORD)

    def slow(password):
        c = database.connect()
        people.reset(c, people.CLI, "bea", given)
        c.commit()
        c.close()
        return hashed(password)
    monkeypatch.setattr(passwords, "hashed", slow)
    late = post(client, "/account", csrf=token, current=OWN, new=OWN + "s", again=OWN + "s")
    assert late.status_code == 400 and "changed meanwhile" in said(late)
    assert login(new(), "bea", OWN + "s").status_code == 403 and login(new(), "bea", PASSWORD).status_code == 303


def test_a_reset_ends_the_sessions_but_the_admins_own(new, con):
    ada, elsewhere, bea = new(), new(), new()
    login(ada, "ada"), login(elsewhere, "ada"), login(bea)
    token = csrf(ada)
    assert post(ada, "/people/bea/reset", csrf=token).status_code == 200
    assert bea.get("/").headers["location"] == "/login" and signed_in(ada) and signed_in(elsewhere)
    assert one(con, "SELECT COUNT(*) FROM sessions") == 2
    password = re.search(r"<pre>(.*)</pre>", post(ada, "/people/ada/reset", csrf=token).text)[1]
    assert elsewhere.get("/").headers["location"] == "/login" and ada.get("/").headers["location"] == "/account"
    assert post(ada, "/account", csrf=token, current=password, new=OWN, again=OWN).headers["location"] == "/"


# ---- Google --------------------------------------------------------------------------------------------------------

class Google:
    """Google's token endpoint: gives an ID token made of `claims` for the nonce the sign-in began with."""

    def __init__(self):
        self.claims, self.status, self.error, self.sent, self.body = {}, 200, None, [], None
        self.connections = lambda: 0

    def post(self, url, data, timeout, allow_redirects):
        assert (url, allow_redirects) == ("https://oauth2.googleapis.com/token", False) and timeout
        assert self.connections() == 0   # no database connection while Google is asked
        self.sent.append(data)
        if self.error:
            raise self.error
        reply = requests.Response()
        reply.status_code = self.status
        reply._content = self.body if self.body is not None else json.dumps(
            {"access_token": "at-secret", "id_token": self.token()}).encode()
        return reply

    def token(self):
        claims = {"iss": "https://accounts.google.com", "aud": CLIENT.client_id, "azp": CLIENT.client_id, "sub": "1001",
                  "email": "Bea@OrchardHall.example", "email_verified": True, "exp": time.time() + 3600,
                  "nonce": self.nonce, **self.claims}
        return ".".join(["e30", base64.urlsafe_b64encode(json.dumps(
            {k: v for k, v in claims.items() if v is not None}).encode()).decode().rstrip("="), "sig"])


@pytest.fixture
def fake(monkeypatch, still_open):
    fake = Google()
    fake.connections = still_open
    monkeypatch.setattr(google.requests, "post", fake.post)
    return fake


def start(client, fake, next_path="/account"):
    """Press the button: what Google is asked, as a dict."""
    reply = post(client, "/login/google", next=next_path)
    assert reply.status_code == 303
    asked = {k: v[0] for k, v in parse_qs(urlsplit(reply.headers["location"]).query).items()}
    fake.nonce = asked["nonce"]
    return asked


def back(client, state, **query):
    return client.get("/login/google/callback", params={"state": state, "code": "code-9", **query})


def with_google(client, fake, **claims):
    fake.claims = claims
    return back(client, start(client, fake)["state"])


def test_what_google_is_asked(new, con, fake):
    client = new()
    reply = post(client, "/login/google", next="/people")
    address = urlsplit(reply.headers["location"])
    assert f"{address.scheme}://{address.netloc}{address.path}" == "https://accounts.google.com/o/oauth2/v2/auth"
    asked = {k: v[0] for k, v in parse_qs(address.query).items()}
    assert {k: asked[k] for k in ("client_id", "redirect_uri", "response_type", "scope", "code_challenge_method")} == {
        "client_id": "client-7", "redirect_uri": f"{ORIGIN}/login/google/callback", "response_type": "code",
        "scope": "openid email", "code_challenge_method": "S256"}
    assert re.fullmatch(r"__Host-geo_signin=[\w-]{43}; HttpOnly; Max-Age=600; Path=/; SameSite=lax; Secure",
                        reply.headers["set-cookie"])
    fake.nonce = asked["nonce"]
    done = back(client, asked["state"])
    assert (done.status_code, done.headers["location"]) == (303, "/people") and signed_in(client)
    sent, = fake.sent
    challenge = base64.urlsafe_b64encode(google.hashlib.sha256(sent["code_verifier"].encode()).digest()).decode()
    assert challenge.rstrip("=") == asked["code_challenge"] and sent["client_secret"] == "google-secret-7"
    assert one(con, "SELECT COUNT(*) FROM pending_signins") == 0


def test_the_first_time_by_email_then_by_googles_id(new, con, fake):
    assert with_google(new(), fake, email_verified=False).status_code == 403
    assert with_google(new(), fake).status_code == 303
    assert one(con, "SELECT google_sub FROM accounts WHERE username = 'bea'") == "1001"
    assert with_google(new(), fake, email="new@elsewhere.example", email_verified=False).status_code == 303
    taken = with_google(new(), fake, sub="2002")   # another account, now with bea's address
    assert taken.status_code == 403 and said(taken) == pages.NO_ACCESS
    people.change(con, people.CLI, "bea", "reader", "b@orchardhall.example")   # the admin gives another address
    con.commit()
    assert with_google(new(), fake).status_code == 403
    assert with_google(new(), fake, sub="2002", email="b@orchardhall.example").status_code == 303


def test_who_is_not_invited_reads_the_same(new, con, fake, capsys):
    change(con, "UPDATE accounts SET google_sub = '5005' WHERE username = 'bea'")
    replies = [with_google(new(), fake, **claims) for claims in (
        {"email": "stranger@elsewhere.example"}, {}, {"email_verified": False}, {"email": None}, {"email": ""},
        {"email": "bea@orchardhall.example\x00"}, {"email": "\ud800@orchardhall.example"})]
    assert {(r.status_code, said(r)) for r in replies} == {(403, pages.NO_ACCESS)}
    out = capsys.readouterr().out
    assert "another Google account already signs in" in out and "example" not in out and "1001" not in out
    assert one(con, "SELECT COUNT(*) FROM sessions") == 0


@pytest.mark.parametrize("claims, why", [
    ({"iss": "https://accounts.elsewhere.example"}, "wrong issuer"), ({"iss": None}, "wrong issuer"),
    ({"aud": "client-8"}, "another client"), ({"aud": ["client-7", "client-8"]}, "another client"),
    ({"aud": None}, "another client"), ({"azp": "client-8"}, "another client"),
    ({"nonce": "other"}, "wrong nonce"), ({"nonce": None}, "wrong nonce"),
    ({"exp": 1}, "expired"), ({"exp": None}, "expired"), ({"exp": "9999999999"}, "expired"),
    ({"exp": True}, "expired"), ({"sub": None}, "no account id"), ({"sub": 1001}, "no account id"),
    ({"sub": ""}, "no account id"), ({"sub": "1" * 256}, "no account id"), ({"sub": "1\x00"}, "no account id"),
    ({"sub": "\ud800"}, "no account id"), ({"sub": "é"}, "no account id"), ({"nonce": "\ud800"}, "wrong nonce")])
def test_an_id_token_that_fails_a_check(new, con, fake, capsys, claims, why):
    reply = with_google(new(), fake, **claims)
    assert (reply.status_code, said(reply)) == (400, pages.FAILED) and why in capsys.readouterr().out
    assert one(con, "SELECT COUNT(*) FROM sessions") == 0


def test_the_way_back_works_once_in_the_same_browser_and_in_time(new, con, fake):
    def comes_back(state, cookie):
        """A browser with this cookie, or none."""
        headers = {"cookie": f"{browser.SIGNIN}={cookie}"} if cookie else {}
        return new().get("/login/google/callback", params={"state": state, "code": "code-9"}, headers=headers)
    state = start(new(), fake)["state"]
    for given, cookie in ((state, None), (state, "other"), ("other", state), ("", state), ("other", "other"), ("", "")):
        assert comes_back(given, cookie).status_code == 400
    assert not fake.sent
    assert comes_back(state, state).status_code == 303   # none of these used it up
    assert comes_back(state, state).status_code == 400
    state = start(new(), fake)["state"]
    change(con, "UPDATE pending_signins SET expires_at = ?", ago(seconds=1))
    assert comes_back(state, state).status_code == 400 and len(fake.sent) == 1


def test_cancelled_failed_and_not_answering(new, con, fake, capsys):
    client = new()
    cancelled = client.get("/login/google/callback", params={
        "state": start(client, fake, "/people")["state"], "error": "access_denied"})
    assert (cancelled.status_code, said(cancelled)) == (200, pages.CANCELLED)
    assert 'name="next" value="/people"' in cancelled.text
    assert "geo_signin=" in cancelled.headers["set-cookie"] and "Max-Age=0" in cancelled.headers["set-cookie"]
    other = client.get("/login/google/callback", params={"state": start(client, fake)["state"], "error": "x-secret"})
    assert (other.status_code, said(other)) == (400, pages.FAILED) and "x-secret" not in other.text
    for trouble in ({"error": requests.ConnectTimeout("code-9")}, {"error": None, "status": 400},
                    {"status": 200, "body": b"<html>"}, {"body": b"[]"}, {"body": b'{"id_token": 5}'},
                    {"body": b'{"id_token": "a.!.c"}'}, {"body": b'{"id_token": "e30.W10.x"}'},
                    {"body": b"[" * 200_000}):
        for name, value in trouble.items():
            setattr(fake, name, value)
        assert said(back(client, start(client, fake)["state"])) == pages.FAILED, trouble
    out = capsys.readouterr().out
    assert "ConnectTimeout" in out and "Google answered 400" in out and "no readable ID token" in out
    assert "code-9" not in out and "secret" not in out


def test_two_first_sign_ins_at_once_bind_one_account(con):
    ready = threading.Barrier(2)

    def binds(sub):
        c = database.connect()
        try:
            ready.wait(10)
            signin.with_google(c, google.Identity(sub, EMAIL, True))
            c.commit()
            return "in"
        except signin.Refused as e:
            return str(e)
        finally:
            c.close()
    with ThreadPoolExecutor(2) as pool:
        done = list(pool.map(binds, ("1001", "2002")))
    assert done.count("in") == 1 and "another Google account" in "".join(done)


def test_one_pending_sign_in_taken_twice_at_once(con):
    pending, ready = signin.begin(con, "/"), threading.Barrier(2)
    con.commit()

    def takes(_):
        c = database.connect()
        try:
            ready.wait(10)
            taken = signin.take(c, pending.state)
            c.commit()
            return taken
        finally:
            c.close()
    with ThreadPoolExecutor(2) as pool:
        assert [t for t in pool.map(takes, range(2)) if t] == [pending]


def test_signing_in_with_google_skips_the_choice_of_a_password(new, con, fake):
    people.reset(con, people.CLI, "bea", passwords.hashed(PASSWORD))
    con.commit()
    client = new()
    assert with_google(client, fake).status_code == 303 and signed_in(client)


def test_pending_sign_ins_are_few_short_and_deleted(new, con, fake, monkeypatch):
    monkeypatch.setattr(signin, "MAX_PENDING", 3)
    for _ in range(3):
        post(new(), "/login/google", next="/" + "x" * 5000)
    assert one(con, "SELECT MAX(LENGTH(next)) FROM pending_signins") == 1
    change(con, "UPDATE pending_signins SET expires_at = ?", ago(minutes=-5))
    change(con, "UPDATE pending_signins SET expires_at = ? WHERE state_hash = (SELECT MAX(state_hash) FROM "
                "pending_signins)", ago(minutes=-1))
    oldest = one(con, "SELECT MAX(state_hash) FROM pending_signins")
    assert post(new(), "/login/google").status_code == 303   # one more, in the place of the oldest
    assert one(con, "SELECT COUNT(*) FROM pending_signins") == 3
    assert one(con, "SELECT COUNT(*) FROM pending_signins WHERE state_hash = ?", oldest) == 0
    change(con, "UPDATE pending_signins SET expires_at = ?", ago(seconds=1))
    state = start(new(), fake)["state"]
    assert one(con, "SELECT COUNT(*) FROM pending_signins") == 1
    row = con.execute("SELECT * FROM pending_signins").fetchone()
    con.commit()
    assert state not in tuple(row)


def test_without_a_google_client_there_is_only_the_password(new, con):
    client = TestClient(mcp_server.http_app(TOKENS, HOST), base_url=ORIGIN, follow_redirects=False)
    assert "Google" not in client.get("/login").text
    assert "accounts.google.com" not in client.get("/login").headers["content-security-policy"]
    assert post(client, "/login/google").status_code == 404
    assert client.get("/login/google/callback?state=x&code=y").status_code == 404
    login(client, "ada")
    assert "Google is off" in client.get("/people").text and "Google is off" in client.get("/people/bea").text
    client = new()
    login(client, "ada")
    assert "Google is off" not in client.get("/people").text


def test_the_policy_lets_the_button_through_to_google_from_the_login_page_alone(new, con):
    client = new()
    for reply in (client.get("/login"), login(client, "bea", "wrong"), client.get("/login/google/callback")):
        assert "form-action 'self' https://accounts.google.com;" in reply.headers["content-security-policy"]
    login(client)
    assert "google" not in client.get("/account").headers["content-security-policy"]


@pytest.mark.parametrize("given, ends", [
    ({"google_client_id": "x"}, "google_client_id is set without google_client_secret"),
    ({"google_client_secret": "hidden"}, "google_client_secret is set without google_client_id")])
def test_one_google_setting_alone_stops_the_start(monkeypatch, given, ends):
    monkeypatch.setattr(mcp_server.config, "secret", lambda name: {**given, "mcp_public_host": HOST}.get(name))
    monkeypatch.setattr(mcp_server.config, "DATABASE_URL", None)
    with pytest.raises(SystemExit, match=ends) as e:
        mcp_server.http_settings()
    assert "hidden" not in str(e.value)


def test_the_callback_follows_the_public_host(monkeypatch):
    given = {"google_client_id": "x", "google_client_secret": "hidden"}
    monkeypatch.setattr(mcp_server.config, "secret", given.get)
    assert mcp_server.google_client("127.0.0.1:8000").callback == "http://127.0.0.1:8000/login/google/callback"
    client = mcp_server.google_client(HOST)
    assert client.callback == CLIENT.callback and "hidden" not in repr(web.Site(ORIGIN, (), client))


# ---- Sessions ------------------------------------------------------------------------------------------------------

def test_a_session_ends_unused_or_after_its_whole_time(new, con):
    client = new()
    login(client)
    change(con, "UPDATE sessions SET seen_at = ?", ago(minutes=50))
    seen = one(con, "SELECT seen_at FROM sessions")
    assert signed_in(client) and one(con, "SELECT seen_at FROM sessions") == seen      # written once an hour at most
    change(con, "UPDATE sessions SET seen_at = ?", ago(days=13, hours=23))
    assert signed_in(client) and one(con, "SELECT seen_at FROM sessions") > ago(minutes=1)
    change(con, "UPDATE sessions SET seen_at = ?", ago(days=14, seconds=1))
    assert not signed_in(client)
    login(client)
    assert one(con, "SELECT COUNT(*) FROM sessions") == 1   # the one that is over is deleted
    change(con, "UPDATE sessions SET expires_at = ?", ago(seconds=1))
    assert not signed_in(client)


def test_signing_out(new, con):
    client = new()
    login(client)
    token, value = csrf(client), client.cookies[browser.SESSION]
    assert client.get("/logout").status_code == 405
    assert post(client, "/logout", csrf="x").status_code == 403 and signed_in(client)
    reply = post(client, "/logout", csrf=token)
    assert (reply.status_code, reply.headers["location"]) == (303, "/login")
    assert "Max-Age=0" in reply.headers["set-cookie"]
    stolen = new()
    stolen.cookies.set(browser.SESSION, value)
    assert not signed_in(stolen) and one(con, "SELECT COUNT(*) FROM sessions") == 0


def test_sign_ins_resets_and_visits_at_once_never_block_each_other(con):
    """A deadlock would show as an error of the driver."""
    stored = con.execute("SELECT password_hash FROM accounts WHERE username = 'bea'").fetchone()[0]
    con.commit()
    value = _session(con, "ada")

    def works(who):
        for i in range(12):
            c = database.connect()
            try:
                step = (who + i) % 4
                if step == 0:
                    people.reset(c, people.CLI, "bea", stored)
                elif step == 1:
                    signin.with_google(c, google.Identity("1001", EMAIL, True), former=value)
                elif step == 2:
                    sessions.find(c, value)
                else:
                    tried = signin.attempt(c, "bea")
                    c.commit()
                    if tried.password_hash:
                        signin.with_password(c, tried)
                c.commit()
            finally:
                c.close()
        return "done"
    with ThreadPoolExecutor(6) as pool:
        assert list(pool.map(works, range(6))) == ["done"] * 6


# ---- The path to go on to ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("path", ["/", "/people", "/people/bea?x=1&y=%2F", "/connect?request=a-b_c", "/loginx",
                                  "/a//b"])
def test_a_path_of_ours_is_gone_on_to(path):
    assert browser.safe_next(path) == path


@pytest.mark.parametrize("path", [
    None, "", "people", "//elsewhere.example", "///elsewhere.example", "/\\elsewhere.example", "\\\\elsewhere.example",
    "/x\\y", "https://elsewhere.example", "https:/elsewhere.example", "javascript:alert(1)", " //elsewhere.example",
    "/\t/elsewhere.example", "/\n/elsewhere.example", "/\r\nset-cookie: x", "/\x00", "/\x7f", "/ x", "/\u2028x", "/é",
    "/login", "/login/", "/login?next=/login", "/login#x", "/login/google/callback?code=1", "/logout", "/%6cogin",
    "/x/../login", "/x/%2e%2e/logout", "/" + "x" * 1000])
def test_anything_else_goes_to_the_first_page(path):
    assert browser.safe_next(path) == "/"


def test_no_way_in_leads_elsewhere(new, con, fake):
    for bad in ("//elsewhere.example", "/\\elsewhere.example", "https://elsewhere.example", "/login", "/\t/x.example"):
        client = new()
        assert 'name="next" value="/"' in client.get("/login", params={"next": bad}).text
        assert login(client, next=bad).headers["location"] == "/"
        assert client.get("/login", params={"next": bad}).headers["location"] == "/"
        client = new()
        asked = start(client, fake, bad)
        assert back(client, asked["state"]).headers["location"] == "/"
    assert new().get("//elsewhere.example/people").headers.get("location", "/").startswith("/")


# ---- Logs ----------------------------------------------------------------------------------------------------------

def test_nothing_typed_or_secret_is_logged_or_shown_back(new, con, fake, capsys):
    login(new(), OWN, "typed-word-1")           # a password in the username box
    wrong = login(new(), "bea", "typed-word-2")
    assert "typed-word" not in wrong.text and 'value="bea"' not in wrong.text
    client = new()
    assert with_google(client, fake).status_code == 303
    with_google(new(), fake, sub="77", email="stranger@elsewhere.example")
    login(client)
    token = csrf(client)
    post(client, "/account", csrf=token, current="typed-word-3", new="typed-word-4", again="typed-word-4")
    out = capsys.readouterr()
    lines = [json.loads(line) for line in out.out.splitlines()]
    assert [(e["who"], e["page"], e["status"], e["reason"]) for e in lines] == [
        (None, "/login", 403, "no such username"), (None, "/login", 403, "wrong password for bea"),
        (None, "/login/google/callback", 403, "unknown Google account"),
        ("bea", "/account", 403, "wrong password for bea")]
    for secret in (OWN, "typed-word", "example", "code-9", "at-secret", "google-secret", token, fake.nonce,
                   client.cookies[browser.SESSION]):
        assert secret not in out.out + out.err, secret
