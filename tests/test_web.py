"""The web app next to the MCP server: what every route declares, who may open which page, forms from elsewhere, the
headers, the people pages, and what its log lines hold. Run with: .venv/bin/pytest"""
import json
import re
from concurrent.futures import ThreadPoolExecutor
from threading import Lock

import pytest
from mcp.server.auth.middleware.bearer_auth import RequireAuthMiddleware
from starlette.testclient import TestClient

import mcp_server
from accounts import database, passwords, people, roles
from conftest import DATABASES, accounts_database, signed_in
from mcpserver import oauth, server
from web import app as web, browser

HOST = "geo.orchardhall.example"
ORIGIN = f"https://{HOST}"
TOKENS = {"kiosk": "k" * 40}
FORMS = {"/people": {"username": "cleo", "role": "reader", "password": "yes"},
         "/people/bea/change": {"role": "editor", "google_email": ""}, "/people/bea/reset": {},
         "/people/bea/remove": {"confirm": "bea"}, "/logout": {}, "/account": {"current": "x", "new": "y"},
         "/account/disconnect": {"connection": "1"}, "/connect": {"request": "x", "answer": "allow"}}
SIGNING_IN = ("/login", "/login/google", "/login/google/callback")   # test_signin.py


@pytest.fixture(params=DATABASES)
def con(request, tmp_path, monkeypatch):
    monkeypatch.setattr(passwords, "N", 2 ** 4)   # a real one takes a third of a second
    with accounts_database(request.param, tmp_path) as c:
        people.add(c, people.CLI, "bea", "reader", "scrypt$x")
        c.commit()
        yield c


@pytest.fixture
def client(con):
    return TestClient(mcp_server.http_app(TOKENS, HOST), base_url=ORIGIN, follow_redirects=False)


class Browser:
    """A person signed in: get() and post() with their cookie, and forms with their session's token."""

    def __init__(self, client, con, username="ada", role=roles.ADMIN):
        self.client, self.cookie = client, {"cookie": f"{browser.SESSION}={signed_in(con, username, role)}"}
        self.csrf = con.execute("SELECT csrf FROM sessions s JOIN accounts a ON a.id = s.account_id "
                                "WHERE username = ?", (username,)).fetchone()[0]
        con.commit()

    def get(self, path):
        return self.client.get(path, headers=self.cookie)

    def post(self, path, origin=ORIGIN, **fields):
        headers = {**self.cookie, **({"origin": origin} if origin else {})}
        return self.client.post(path, headers=headers, data={"csrf": self.csrf, **fields})


def names(con):
    found = [p["username"] for p in people.everyone(con)]
    con.commit()
    return found


# ---- Access --------------------------------------------------------------------------------------------------------

def test_every_route_declares_what_it_needs():
    """The route table of the whole service, whoever added the route."""
    routes = server.http_app(oauth.SignIn(TOKENS, ORIGIN), [HOST], pages=web.endpoints(web.Site(ORIGIN))).routes
    declared = (*roles.PERMISSIONS, web.SIGNED_IN, web.PUBLIC)
    undeclared = [r.path for r in routes if getattr(r.endpoint, "needs", None) not in declared]
    # Where an assistant signs in, for anyone (test_assistants.py); /mcp, for whoever has a token; "ok", for anyone.
    assert undeclared == ["/.well-known/oauth-authorization-server", "/authorize", "/token", "/register", "/revoke",
                          "/mcp", "/.well-known/oauth-protected-resource/mcp", "/health"]
    gate, = (r for r in routes if r.path == "/mcp")
    assert isinstance(gate.app, RequireAuthMiddleware) and gate.app.required_scopes == ["geo"]
    assert {r.path for r in routes if getattr(r.endpoint, "needs", None) == web.PUBLIC} == {
        "/static/style.css", "/login", "/login/google", "/login/google/callback"}
    assert {r.path for r in routes if getattr(r.endpoint, "needs", None) == web.SIGNED_IN} == {
        "/account", "/account/disconnect", "/logout"}
    assert {p.path for p in web.ROUTES if p.with_temporary} == {"/account", "/logout"}
    with pytest.raises(ValueError, match="no permission"):
        web.Page("/x", None, "everyone")
    with pytest.raises(TypeError):
        web.Page("/x", None)


@pytest.mark.parametrize("role, opens", [
    (None, set()), ("a role of tomorrow", set()), (roles.READER, {roles.READ}),
    (roles.EDITOR, {roles.READ, roles.CONFIGURE}), (roles.ADMIN, set(roles.PERMISSIONS))])
def test_who_may_open_what(client, con, role, opens):
    who = Browser(client, con, "someone", role) if role else None
    before = names(con)
    if role != roles.ADMIN:
        assert not opens & {roles.PEOPLE}
    last = web.Page("/logout", None, web.SIGNED_IN, "POST")   # out of its place, as it ends the session
    for page in [*(p for p in web.ROUTES if p.path not in (*SIGNING_IN, "/logout")), last]:
        path = page.path.replace("{username}", "bea").replace("{answer}", "1").replace("{page}", "1") \
            .replace("{section}", "brands").replace("{log}", "1").replace("{dashboard}", "overview")
        if page.method == "GET":
            reply = who.get(path) if who else client.get(path)
        else:
            reply = who.post(path, **FORMS[path]) if who else client.post(path, headers={"origin": ORIGIN},
                                                                         data=FORMS[path])
        to_login = reply.status_code == 303 and reply.headers["location"].startswith("/login")
        if page.needs == web.PUBLIC or role and page.needs in {web.SIGNED_IN, *opens}:
            there = (404,) if path in ("/answers/1", "/pages/1", "/configuration/logs/1") else (200, 303, 400)   # an empty database
            assert reply.status_code in there and (not to_login or path == "/logout"), page
        else:
            assert reply.status_code == 403 if role else to_login, page
    assert (names(con) == before) == (role != roles.ADMIN)


def test_a_fourth_role_works_everywhere(client, con, monkeypatch):
    monkeypatch.setitem(roles.ROLES, "host", {roles.READ, roles.PEOPLE})
    host = Browser(client, con, "cleo", "host")
    assert "People" in host.get("/").text and "<option>host</option>" in host.get("/people").text
    assert host.post("/people", username="dan", role="host", password="yes").status_code == 200
    assert host.post("/people/dan/remove", confirm="dan").status_code == 303


def test_a_changed_role_and_a_removal_count_at_the_next_request(client, con):
    ada, bob = Browser(client, con), Browser(client, con, "bob", roles.ADMIN)
    assert bob.get("/people").status_code == 200
    assert ada.post("/people/bob/change", role="reader", google_email="bob@orchardhall.example").status_code == 303
    assert (bob.get("/people").status_code, bob.get("/").status_code) == (403, 200)
    assert ada.post("/people/bob/remove", confirm="bob").status_code == 303
    gone = bob.get("/")
    assert (gone.status_code, gone.headers["location"]) == (303, "/login")


def test_a_form_from_elsewhere_is_refused(client, con):
    ada, before = Browser(client, con), names(con)
    for path, fields in FORMS.items():
        for origin in (None, "null", "https://elsewhere.example", f"http://{HOST}", f"{ORIGIN}:444",
                       f"{ORIGIN}.elsewhere.example"):
            assert ada.post(path, origin, **fields).status_code == 403, (path, origin)
        for csrf in ("", "x", "é", Browser(client, con, f"other{len(names(con))}").csrf):
            assert ada.post(path, **{**fields, "csrf": csrf}).status_code == 403
        assert client.post(path, headers={**ada.cookie, "origin": ORIGIN}, data=fields).status_code == 403   # none
    assert set(before) <= set(names(con)) and "cleo" not in names(con)
    assert people.find(con, "bea")["role"] == "reader"


def test_a_form_that_is_too_long_or_no_form(client, con):
    ada = Browser(client, con)
    assert ada.post("/people", username="x" * web.MAX_FORM).status_code == 413
    assert ada.post("/people", **{f"f{i}": "x" for i in range(web.MAX_FIELDS + 1)}).status_code == 400
    files = client.post("/people", headers={**ada.cookie, "origin": ORIGIN}, files={"csrf": b"x"})
    assert files.status_code == 400
    assert client.post("/people", headers={**ada.cookie, "origin": ORIGIN, "content-type": "application/json"},
                       content="{}").status_code == 403


def test_mcp_keeps_its_gate_next_to_the_pages(client):
    with client:
        for path in ("/mcp", "/mcp%0A", "/mcp/", "/MCP"):
            for headers in ({}, {"authorization": "Bearer x"}):
                assert client.post(path, json={}, headers=headers).status_code in (401, 307, 404), path
        assert client.post("/mcp%0A", json={}).status_code == 401   # the route serves it, so the gate is there too
        ping = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers={
            "authorization": f"Bearer {TOKENS['kiosk']}", "accept": "application/json, text/event-stream"})
        assert ping.status_code == 200
    assert client.get("/health").text == "ok"


def test_without_accounts_there_is_no_page(monkeypatch):
    app = TestClient(server.http_app(oauth.NamedTokens(TOKENS), [HOST]), base_url=ORIGIN)
    assert app.get("/health").text == "ok"
    for path in ("/", "/people", "/static/style.css", "/authorize", "/token", "/register", "/connect",
                 "/.well-known/oauth-authorization-server", "/.well-known/oauth-protected-resource/mcp"):
        assert app.get(path).status_code == 404, path
    refused = app.get("/mcp")
    assert (refused.status_code, refused.json()["error"]) == (401, "invalid_token")
    assert "resource_metadata" not in refused.headers["www-authenticate"]


# ---- Headers -------------------------------------------------------------------------------------------------------

def test_headers_on_pages_redirects_and_errors(client, con, monkeypatch):
    ada = Browser(client, con)
    replies = {200: ada.get("/"), 404: client.get("/nothing"), 405: client.post("/"),
               303: ada.post("/people/bea/remove", confirm="bea"), 403: ada.post("/people", None)}
    monkeypatch.setattr(database, "connect", lambda: 1 / 0)
    replies[500] = ada.get("/")
    for status, reply in replies.items():
        assert reply.status_code == status
        for name, value in {**web.HEADERS, **web.HTTPS_ONLY}.items():
            assert reply.headers[name] == value, (status, name)
    local = TestClient(mcp_server.http_app({}, "127.0.0.1:8000"), base_url="http://127.0.0.1:8000")
    assert "strict-transport-security" not in local.get("/").headers


def test_nothing_inline_and_nothing_from_elsewhere(client, con):
    ada = Browser(client, con)
    for path in ("/", "/people", "/people/bea"):
        page = ada.get(path).text
        assert not re.search(r"<script|<style|\sstyle=|\son\w+=|(?:src|href|action)=\"(?!/|#main\")", page), path


@pytest.mark.parametrize("host, origin", [
    ("geo.example", "https://geo.example"), ("127.0.0.1:8000", "http://127.0.0.1:8000"),
    ("localhost", "http://localhost"), ("[::1]:8000", "http://[::1]:8000"),
    ("localhost.elsewhere.example", "https://localhost.elsewhere.example")])
def test_the_address_is_https_but_on_this_computer(host, origin):
    assert web.origin(host) == origin


# ---- The people pages ----------------------------------------------------------------------------------------------

def test_a_person_added_with_a_password_sees_it_once(client, con):
    ada = Browser(client, con)
    reply = ada.post("/people", username="Cleo", role="editor", password="yes", google_email="Cleo@orchardhall.example")
    password = re.search(r"<pre>([a-z0-9-]{19})</pre>", reply.text)[1]
    stored = con.execute("SELECT password_hash FROM accounts WHERE username = 'cleo'").fetchone()[0]
    con.commit()
    assert passwords.matches(password, stored)
    listed = ada.get("/people").text
    assert password not in listed and "cleo" in listed and "temporary password until" in listed
    again = ada.post("/people/cleo/reset").text
    assert password not in again and "<pre>" in again


def test_a_person_added_with_google_alone(client, con):
    ada = Browser(client, con)
    reply = ada.post("/people", username="cleo", role="reader", google_email="cleo@orchardhall.example")
    assert (reply.status_code, reply.headers["location"]) == (303, "/people")
    assert people.ways(people.find(con, "cleo")) == ["google"]


def test_what_is_refused_is_said_on_the_page(client, con):
    ada = Browser(client, con)
    for path, fields, says in (
            ("/people", {"username": "kiosk", "role": "reader", "password": "yes"}, "something else in the logs"),
            ("/people", {"username": "cleo", "role": "reader"}, "no way to sign in"),
            ("/people", {"username": "<b>x</b>", "role": "reader", "password": "yes"}, "&lt;b&gt;x&lt;/b&gt;"),
            ("/people/ada/remove", {"confirm": "ada"}, "last one who can manage people"),
            ("/people/ada/change", {"role": "reader", "google_email": "ada@orchardhall.example"}, "last one"),
            ("/people/bea/change", {"role": "", "google_email": ""}, "Choose a role"),
            ("/people/bea/remove", {"confirm": "be"}, "type their username")):
        reply = ada.post(path, **fields)
        assert reply.status_code == 400 and says in reply.text, path
        assert "<b>x" not in reply.text
    for reply in (ada.get("/people/nobody"), ada.get("/people/a%00b"), ada.post("/people/nobody/reset")):
        assert reply.status_code == 404
    assert names(con) == ["ada", "bea"]


def test_an_unknown_role_is_shown_and_can_be_corrected(client, con):
    ada = Browser(client, con)
    Browser(client, con, "odd", "keeper")
    assert "unknown role: may do nothing" in ada.get("/people").text
    assert "keeper: unknown, choose another" in ada.get("/people/odd").text
    ada.post("/people/odd/change", role="reader", google_email="odd@orchardhall.example")
    assert people.find(con, "odd")["role"] == "reader"


def test_the_remove_form_says_what_it_does_not_cover(client, con):
    page = " ".join(Browser(client, con).get("/people/bea").text.split())
    assert "shared passwords and a named token" in page


# ---- Load and logs -------------------------------------------------------------------------------------------------

def test_no_more_than_three_connections_at_once(client, con, monkeypatch):
    ada, connect, lock, count = Browser(client, con), database.connect, Lock(), {"open": 0, "peak": 0}

    class Counted:
        def __init__(self):
            with lock:
                count["open"] += 1
                count["peak"] = max(count["peak"], count["open"])
            self.con = connect()

        def __getattr__(self, name):
            return getattr(self.con, name)

        def close(self):
            self.con.close()
            with lock:
                count["open"] -= 1
    monkeypatch.setattr(database, "connect", Counted)
    with client, ThreadPoolExecutor(12) as pool:   # `with`: every request on one event loop, as in the service
        assert {r.status_code for r in pool.map(lambda _: ada.get("/people"), range(24))} == {200}
    assert count["open"] == 0 and 1 <= count["peak"] <= database.MAX_OPEN


def test_logs_hold_no_password_email_or_cookie(client, con, monkeypatch, capsys):
    ada = Browser(client, con)
    capsys.readouterr()
    page = ada.post("/people", username="cleo", role="reader", password="yes", google_email="cleo@orchardhall.example")
    password = re.search(r"<pre>(.*)</pre>", page.text)[1]
    ada.post("/people", None, username="dan")
    Browser(client, con, "eve", "reader").get("/people")

    def breaks(con, *args):   # as a unique constraint does, whose message quotes the row
        raise RuntimeError(f"Key (google_email)=({args[4]}) already exists")
    monkeypatch.setattr(people, "add", breaks)
    assert ada.post("/people", username="fay", role="reader",
                    google_email="fay@orchardhall.example").status_code == 500
    out = capsys.readouterr()
    lines = [json.loads(line) for line in out.out.splitlines()]
    assert [(e["who"], e["page"], e["status"]) for e in lines] == [
        (None, "/people", 403), ("eve", "/people", 403), ("ada", "/people", 500)]
    assert re.fullmatch(r"RuntimeError at \w+\.py:\d+", lines[-1]["reason"])
    for secret in (password, "orchardhall.example", ada.csrf, ada.cookie["cookie"].split("=")[1]):
        assert secret not in out.out + out.err


@pytest.mark.parametrize("path", ["/nothing", "/overview", "/answers/none/here"])
def test_an_address_that_isnt_there_says_so(client, con, path):
    reply = client.get(path)
    assert reply.status_code == 404 and "There is no such page" in reply.text and "text/html" in reply.headers["content-type"]
    reply = Browser(client, con).get(path)
    assert reply.status_code == 404 and "There is no such page" in reply.text and "/people" in reply.text


def test_an_unknown_address_of_an_assistants_kind_is_a_404_too(client):
    assert client.post("/nothing", json={}).status_code == 404
