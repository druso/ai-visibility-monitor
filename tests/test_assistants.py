"""Assistants that sign a person in (docs/mcp.md, "Signing in"): which may register, the question on /connect, codes and
refresh tokens, how a connection ends, the role at each call, what a flood can do, and what is stored and logged.
Run with: .venv/bin/pytest"""
import asyncio
import base64
import hashlib
import html
import json
import re
import socket
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, quote, urlsplit

import httpx2
import pytest
import uvicorn
from mcp.client.auth import AuthorizationCodeResult, OAuthClientProvider
from mcp.client.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client
from mcp.shared.auth import OAuthClientMetadata
from pydantic import AnyUrl
from starlette.testclient import TestClient

import config
import mcp_server
from accounts import database, grants, people, roles, sessions
from conftest import DATABASES, accounts_database, mcp_reader
from mcpserver import descriptions, oauth, server, tools
from storage import db
from test_web import HOST, ORIGIN, TOKENS, Browser

RESOURCE = f"{ORIGIN}/mcp"
LOCAL = "http://localhost:3118/callback"
VERIFIER = "a-verifier-of-more-than-forty-three-characters"


def challenge(verifier=VERIFIER):
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def count_prompts(con):
    return {"prompts": con.execute("SELECT COUNT(*) FROM prompts").fetchone()[0]}


def label_site(con):
    con.execute("INSERT INTO domain_labels (domain, type) VALUES ('hall.example', 'official')")
    con.commit()
    return {"labels": con.execute("SELECT COUNT(*) FROM domain_labels").fetchone()[0]}


def sneak(con):
    return label_site(con)


@pytest.fixture(params=DATABASES)
def con(request, tmp_path, monkeypatch):
    """Three tools: one that reads, one that edits, and one that edits but says it reads."""
    monkeypatch.setattr(tools, "TOOLS", [count_prompts, label_site, sneak])
    monkeypatch.setattr(descriptions, "TOOLS", {"count_prompts": "Counts.", "label_site": "Edits.", "sneak": "Lies."})
    monkeypatch.setattr(descriptions, "NEEDS", {"count_prompts": roles.READ, "label_site": roles.CONFIGURE,
                                                "sneak": roles.READ})
    monkeypatch.setattr(descriptions, "WEB_TEXT", dict.fromkeys(descriptions.TOOLS, descriptions.NEVER))
    monkeypatch.setattr(server, "CALL_LOG", None)
    monkeypatch.setattr(server, "LOG_STREAM", Stdout())
    with accounts_database(request.param, tmp_path) as c:
        yield c


class Stdout:
    """Where the hosted server logs its calls, as the test captures it."""

    def write(self, text):
        sys.stdout.write(text)

    def flush(self):
        pass


def edits():
    """The connection of the tools that need `configure`, as an editing role would have it."""
    return db.connect_postgres(config.DATABASE_URL) if db.is_postgres() else db.connect_accounts()


CONNECTIONS = {**server.CONNECTIONS, roles.CONFIGURE: edits}


@pytest.fixture
def client(con):
    app = mcp_server.http_app(TOKENS, HOST, connections=CONNECTIONS)
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as c:
        yield c


class Assistant:
    """What an assistant does, step by step."""

    def __init__(self, client, name="Claude Code", address=LOCAL, **more):
        self.http, self.address = client, address
        self.registered = client.post("/register", json={"client_name": name, "redirect_uris": [address],
                                                         "token_endpoint_auth_method": "none", **more})
        self.id = self.registered.json().get("client_id")
        self.secret = {"client_secret": self.registered.json()["client_secret"]} if (
            "client_secret" in self.registered.json()) else {}

    def authorize(self, **more):
        asked = {"client_id": self.id, "response_type": "code", "redirect_uri": self.address, "state": "st&te",
                 "code_challenge": challenge(), "code_challenge_method": "S256", "resource": RESOURCE, **more}
        return self.http.get("/authorize", params={k: v for k, v in asked.items() if v is not None})

    def request(self, **more):
        """The path of the question this assistant sends a person to."""
        reply = self.authorize(**more)
        assert reply.status_code == 302, reply.text
        assert reply.headers["location"].startswith(f"{ORIGIN}/connect?request=")
        return reply.headers["location"].removeprefix(ORIGIN)

    def code(self, person, **more):
        return sent(answer(person, self.request(**more)))["code"]

    def swap(self, code, **more):
        return self.token(grant_type="authorization_code", code=code, **{
            "code_verifier": VERIFIER, "redirect_uri": self.address, "resource": RESOURCE, **more})

    def refresh(self, token, **more):
        return self.token(grant_type="refresh_token", refresh_token=token, **more)

    def token(self, **fields):
        fields = {"client_id": self.id, **self.secret, **fields}
        return self.http.post("/token", data={k: v for k, v in fields.items() if v is not None})

    def connect(self, person):
        """Signed in and allowed: the reply with the tokens."""
        reply = self.swap(self.code(person))
        assert reply.status_code == 200, reply.text
        return reply.json()


def answer(person, path, says="allow", **fields):
    return person.post("/connect", request=path.partition("request=")[2], answer=says, **fields)


def onward(reply):
    """The address of the page that goes on to the assistant."""
    assert reply.status_code == 200, reply.text
    address = html.unescape(re.search(r'<meta http-equiv="refresh" content="0; url=([^"]*)">', reply.text)[1])
    assert html.unescape(re.search(r'<a href="(https?://[^"]*)">', reply.text)[1]) == address
    return address


def sent(reply):
    return {k: v for k, (v,) in parse_qs(urlsplit(onward(reply)).query).items()}


def call(client, token, tool="count_prompts"):
    """(status, the tool's text) of a call over /mcp."""
    reply = client.post("/mcp", headers={"accept": "application/json, text/event-stream",
                                         **({"authorization": f"Bearer {token}"} if token else {})},
                        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                              "params": {"name": tool, "arguments": {}}})
    return reply.status_code, (
        reply.json()["result"]["content"][0]["text"].removeprefix(f"Error executing tool {tool}: ")
        if reply.status_code == 200 else None)


def works(client, token):
    status, text = call(client, token)
    assert (status, text) in ((200, '{"prompts":0}'), (401, None)), (status, text)
    return status == 200


def one(con, sql, *args):
    value = con.execute(sql, args).fetchone()[0]
    con.commit()
    return value


def change(con, sql, *args):
    con.execute(sql, args)
    con.commit()


def ago(**time_):
    return (datetime.now(timezone.utc) - timedelta(**time_)).isoformat(timespec="seconds")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextmanager
def served(app, port):
    """The app on a socket of its own."""
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    try:
        while not srv.started:
            time.sleep(0.02)
        yield
    finally:
        srv.should_exit = True
        thread.join(5)


def calls(out):
    """The call log's lines."""
    return [e for e in map(json.loads, out.splitlines()) if "tool" in e]


# ---- Where an assistant may have the answer sent -------------------------------------------------------------------

LISTED = [LOCAL, "http://127.0.0.1:5555/callback/abc", "http://localhost/", "http://LOCALHOST:1/x", "http://127.1/cb",
          "https://claude.ai/api/mcp/auth_callback", "https://claude.com/api/mcp/auth_callback",
          "https://claude.ai:443/api/mcp/auth_callback", "https://chatgpt.com/connector_platform_oauth_redirect",
          "https://chatgpt.com/connector/oauth/aB3_x-9"]
NOT_LISTED = [
    "https://elsewhere.example/callback", "https://claude.ai.elsewhere.example/api/mcp/auth_callback",
    "https://sub.claude.ai/api/mcp/auth_callback", "https://claude.ai./api/mcp/auth_callback",
    "https://сlaude.ai/api/mcp/auth_callback",   # its first letter is Cyrillic
    "https://claude.ai@elsewhere.example/api/mcp/auth_callback", "https://x@claude.ai/api/mcp/auth_callback",
    "https://claude.ai:x@elsewhere.example/api/mcp/auth_callback", "https://:x@claude.ai/api/mcp/auth_callback",
    "https://elsewhere.example\\@claude.ai/api/mcp/auth_callback",
    "http://claude.ai/api/mcp/auth_callback", "https://claude.ai:8443/api/mcp/auth_callback",
    "https://claude.ai/api/mcp/auth_callback/", "https://claude.ai/api/mcp/auth_callback/more",
    "https://claude.ai/api/mcp/../x", "https://claude.ai/API/mcp/auth_callback", "https://claude.ai/",
    "https://claude.ai/api/mcp/auth%5Fcallback", "https://claude.ai/api/mcp/auth_callback?next=x",
    "https://claude.ai/api/mcp/auth_callback?", "https://claude.ai/api/mcp/auth_callback#x",
    "https://claude.ai/api/mcp/auth_callback#", "https://chatgpt.com/connector/oauth/",
    "https://chatgpt.com/connector/oauth", "https://chatgpt.com/connector/oauthx",
    "https://chatgpt.com/connector/oauth/../../steal", "https://chatgpt.com/connector/oauth/%2e%2e/steal",
    "https://chatgpt.com/connector/oauth/a/b", "https://chatgpt.com/connector/oauth/a%2fb",
    "https://chatgpt.com/connector/oauth/a;b", "https://chatgpt.com/connector_platform_oauth_redirect/extra",
    "https://localhost:3118/callback", "http://localhost.elsewhere.example/callback", "http://localhost.:1/callback",
    "http://localhost@elsewhere.example/callback", "http://x@localhost:1/callback", "http://sub.localhost:1/callback",
    "http://127.0.0.2:1/callback", "http://[::1]:3118/callback", "http://[::ffff:127.0.0.1]:1/callback",
    "http://0.0.0.0:1/callback", "http://localhost:1/callback?x=1", "http://localhost:1/callback#x",
    "http://localhost:1/" + "x" * 600, "cursor://anysphere/callback", "javascript:alert(1)", "data:text/html,x",
    "file:///etc/hosts", "ws://localhost:1/x"]


@pytest.mark.parametrize("address, listed", [*((a, True) for a in LISTED), *((a, False) for a in NOT_LISTED)])
def test_only_listed_return_addresses(address, listed):
    assert oauth.allowed(AnyUrl(address)) is listed


def test_who_may_register(client, con, capsys):
    kept = Assistant(client)
    assert kept.registered.status_code == 201 and "client_secret" not in kept.registered.json()
    assert kept.registered.json()["scope"] == "geo"
    assert "client_secret" in Assistant(client, token_endpoint_auth_method="client_secret_post").registered.json()
    capsys.readouterr()
    refused = Assistant(client, "Evil\u202e \u200b<b>\nname", "https://elsewhere.example/cb?secret=1").registered
    assert (refused.status_code, refused.json()["error"]) == (400, "invalid_redirect_uri")
    line, = map(json.loads, capsys.readouterr().out.splitlines())
    assert (line["page"], line["assistant"], line["address"]) == ("/register", "Evil <b> name",
                                                                  "https://elsewhere.example:443/cb")
    # One address off the list refuses the others with it.
    assert Assistant(client, redirect_uris=[LOCAL, "https://elsewhere.example/cb"]).registered.status_code == 400
    assert Assistant(client, redirect_uris=[]).registered.status_code == 400
    assert Assistant(client, redirect_uris=[LISTED[5], LOCAL]).registered.status_code == 201
    assert Assistant(client, scope="geo admin").registered.status_code == 400
    assert one(con, "SELECT COUNT(*) FROM oauth_clients") == 3


def test_a_local_program_may_come_back_on_another_port(client, con):
    ada = Browser(client, con)
    local = Assistant(client)
    other = "http://localhost:49152/callback"
    code = local.code(ada, redirect_uri=other)
    assert local.swap(code).json()["error"] == "invalid_request"   # the address of /authorize, not the registered one
    assert local.swap(code, redirect_uri=other).status_code == 200
    for address in ("http://localhost:3118/other", "http://127.0.0.1:3118/callback", "https://localhost:3118/callback",
                    "http://localhost:3118/callback?x=1", "http://x@localhost:3118/callback", LISTED[5]):
        reply = local.authorize(redirect_uri=address)
        assert (reply.status_code, reply.json()["error"]) == (400, "invalid_request"), address
    hosted = Assistant(client, address=LISTED[5])
    assert hosted.authorize().status_code == 302
    for address in ("https://claude.ai:8443/api/mcp/auth_callback", LISTED[6], LOCAL):
        assert hosted.authorize(redirect_uri=address).status_code == 400, address


def test_an_address_taken_off_the_list_stops_working(client, con, monkeypatch):
    hosted = Assistant(client, address=LISTED[5])
    monkeypatch.setattr(config, "RETURN_ADDRESSES", config.RETURN_ADDRESSES[:2])
    assert hosted.authorize().status_code == 400
    assert hosted.authorize(redirect_uri=None).status_code == 400


# ---- The whole way -------------------------------------------------------------------------------------------------

def test_what_the_sdks_client_goes_through(con, monkeypatch, capsys):
    """Discovery, registration, sign-in, a call, a refresh and a revocation, over a real socket."""
    port = free_port()
    host = f"127.0.0.1:{port}"
    origin, seen = f"http://{host}", []
    ada = Browser(httpx2.Client(base_url=origin), con)

    class Storage:
        tokens = info = None

        async def get_tokens(self):
            return self.tokens

        async def set_tokens(self, tokens):
            seen.append(tokens)
            self.tokens = tokens

        async def get_client_info(self):
            return self.info

        async def set_client_info(self, info):
            self.info = info

    async def go():
        storage, answered = Storage(), {}

        async def browser(url):
            question = httpx2.get(url).headers["location"].removeprefix(origin)
            assert "Allow" in ada.get(question).text
            answered.update(sent(answer(ada, question, origin=origin)))

        async def back():
            return AuthorizationCodeResult(code=answered["code"], state=answered["state"])
        auth = OAuthClientProvider(f"{origin}/mcp", OAuthClientMetadata(client_name="A test", redirect_uris=[LOCAL]),
                                   storage, browser, back)

        async def call_it():
            async with create_mcp_http_client(auth=auth) as http, Client(
                    streamable_http_client(f"{origin}/mcp", http_client=http)) as c:
                return (await c.call_tool("count_prompts", {})).content[0].text
        assert await call_it() == '{"prompts":0}'
        change(con, "UPDATE oauth_tokens SET expires_at = ? WHERE kind = 'access'", ago(seconds=1))
        auth.context.token_expiry_time = time.time() - 1
        assert await call_it() == '{"prompts":0}'
        return storage
    with served(mcp_server.http_app(TOKENS, host, connections=CONNECTIONS), port):
        storage = asyncio.run(go())
        assert len(seen) == 2 and seen[0].refresh_token != seen[1].refresh_token and storage.info.client_secret
        revoked = httpx2.post(f"{origin}/revoke", data={"token": storage.tokens.refresh_token,
                                                        "client_id": storage.info.client_id,
                                                        "client_secret": storage.info.client_secret})
        assert revoked.status_code == 200 and one(con, "SELECT COUNT(*) FROM oauth_grants") == 0
    lines = capsys.readouterr().out
    assert [(e["who"], e["via"], e["outcome"]) for e in calls(lines)] == [("ada", "A test", "ok")] * 2


def test_what_the_service_says_about_signing_in(client):
    refused = client.post("/mcp", json={})
    assert (refused.status_code, refused.json()["error"]) == (401, "invalid_token")
    where = f"{ORIGIN}/.well-known/oauth-protected-resource/mcp"
    assert f'resource_metadata="{where}"' in refused.headers["www-authenticate"]
    about = client.get(where).json()
    assert (about["resource"], about["authorization_servers"], about["scopes_supported"]) == (
        RESOURCE, [ORIGIN], ["geo"])
    server_ = client.get("/.well-known/oauth-authorization-server").json()
    assert {k: server_[k] for k in ("issuer", "authorization_endpoint", "token_endpoint", "registration_endpoint",
                                    "revocation_endpoint", "code_challenge_methods_supported")} == {
        "issuer": ORIGIN, "authorization_endpoint": f"{ORIGIN}/authorize", "token_endpoint": f"{ORIGIN}/token",
        "registration_endpoint": f"{ORIGIN}/register", "revocation_endpoint": f"{ORIGIN}/revoke",
        "code_challenge_methods_supported": ["S256"]}


# ---- The question --------------------------------------------------------------------------------------------------

def test_the_question_names_who_where_and_whom(client, con):
    ada, question = Browser(client, con), Assistant(client).request()
    page = " ".join(ada.get(question).text.split())
    for text in ("<strong>Claude Code</strong>", f"<strong>{HOST}</strong>", "<strong>ada</strong>",
                 "now and if your role changes", f"<pre>{LOCAL}</pre>", "a program on your own computer",
                 "any of them could use this name"):
        assert text in page, text
    assert ada.get(question).status_code == 200   # it can be shown again
    page = " ".join(ada.get(Assistant(client, "Claude", LISTED[5]).request()).text.split())
    assert "<strong>claude.ai</strong>" in page and "computer" not in page


def test_without_a_session_the_login_comes_first(client, con):
    question = Assistant(client).request()
    reply = client.get(question)
    assert (reply.status_code, reply.headers["location"]) == (303, f"/login?next={quote(question, safe='')}")
    assert f'name="next" value="{question}"' in client.get(reply.headers["location"]).text


@pytest.mark.parametrize("name, shown", [
    ("Claude Code", "Claude Code"), ("<script>x</script>", "&lt;script&gt;x&lt;/script&gt;"),
    ("Cl\u0430ude\u200b\u202eedoC", "CludeedoC"), ("Ⓒlaude\u00a0Café", "Claude Cafe"),
    ("a\u0000b\nc", "a b c"), ("x" * 300, "x" * 60), ("\u3164\u2800", grants.NAMELESS), ("", grants.NAMELESS),
    (None, grants.NAMELESS)])
def test_a_name_is_shown_in_plain_letters(client, con, name, shown):
    page = Browser(client, con).get(Assistant(client, name).request()).text
    assert f"<strong>{shown}</strong>" in page


def test_the_page_that_goes_on(client, con):
    ada, cli = Browser(client, con), Assistant(client)
    reply = answer(ada, cli.request(state="a b&c=d\"'<>é"))
    address = onward(reply)
    assert address.startswith(f"{LOCAL}?code=") and sent(reply)["state"] == "a b&c=d\"'<>é"
    assert reply.headers["cache-control"] == "no-store"
    assert "form-action 'self';" in reply.headers["content-security-policy"]
    assert reply.headers["referrer-policy"] == "same-origin" and reply.headers["x-frame-options"] == "DENY"
    assert "state" not in sent(answer(ada, cli.request(state=None)))


def test_a_refusal_goes_back_too(client, con):
    ada, question = Browser(client, con), Assistant(client).request()
    assert sent(answer(ada, question, "refuse")) == {
        "error": "access_denied", "error_description": "The person refused.", "state": "st&te"}
    assert answer(ada, question).status_code == 400   # it is answered
    assert sent(answer(ada, Assistant(client).request(), "anything else"))["error"] == "access_denied"
    assert one(con, "SELECT COUNT(*) FROM oauth_grants") == 0


def test_a_request_is_answered_once_in_time_and_by_a_form_of_ones_own(client, con):
    ada, bea, cli = Browser(client, con), Browser(client, con, "bea", roles.READER), Assistant(client)
    question = cli.request()
    assert answer(ada, question, origin="https://elsewhere.example").status_code == 403
    assert answer(ada, question, csrf=bea.csrf).status_code == 403   # the page was bea's, the session is now ada's
    assert answer(ada, question, csrf="").status_code == 403
    assert answer(ada, question).status_code == 200
    for person in (ada, bea):
        again = answer(person, question)
        assert again.status_code == 400 and "answered already" in again.text
        assert person.get(question).status_code == 400
    late = cli.request()
    change(con, "UPDATE oauth_requests SET expires_at = ?", ago(seconds=1))
    assert ada.get(late).status_code == answer(ada, late).status_code == 400
    for path in ("/connect", "/connect?request=", "/connect?request=%00", f"/connect?request={'x' * 43}",
                 f"/connect?request={'x' * 900}"):
        assert ada.get(path).status_code == 400, path
        assert answer(ada, path).status_code == 400, path
    assert one(con, "SELECT COUNT(*) FROM oauth_grants") == 1


def test_a_request_answered_twice_at_once(client, con):
    ada, question = Browser(client, con), Assistant(client).request()
    with ThreadPoolExecutor(6) as pool:
        found = sorted(r.status_code for r in pool.map(lambda _: answer(ada, question), range(6)))
    assert found == [200] + [400] * 5 and one(con, "SELECT COUNT(*) FROM oauth_grants") == 1


def test_who_may_not_connect(client, con):
    question = Assistant(client).request()
    assert Browser(client, con, "odd", "keeper").get(question).status_code == 403
    new = Browser(client, con, "cleo", roles.READER)
    change(con, "UPDATE sessions SET must_choose = 1 WHERE csrf = ?", new.csrf)
    assert new.get(question).headers["location"].startswith("/account?next=%2Fconnect")
    assert answer(new, question).headers["location"] == "/account"
    # The last look at the account is in the transaction that makes the connection: what the guard saw may have changed.
    value, ada = question.partition("=")[2], Browser(client, con)
    session = sessions.find(con, ada.cookie["cookie"].partition("=")[2])
    for before, after in (("UPDATE sessions SET must_choose = 1", "UPDATE sessions SET must_choose = 0"),
                          ("UPDATE accounts SET role = 'keeper'", "UPDATE accounts SET role = 'admin'")):
        change(con, before)
        assert grants.allow(con, session, value) is None, before
        change(con, after)
    gone = sessions.Session("gone", "x", session.account_id, "ada", roles.ADMIN, False)
    assert grants.allow(con, gone, value) is None
    con.commit()
    assert one(con, "SELECT COUNT(*) FROM oauth_requests") == 1


# ---- Codes and tokens ----------------------------------------------------------------------------------------------

def test_a_code_works_once_and_a_second_use_ends_the_connection(client, con):
    ada, cli = Browser(client, con), Assistant(client)
    code = cli.code(ada)
    first = cli.swap(code)
    assert first.json()["expires_in"] == 3600 and first.json()["scope"] == "geo"
    assert works(client, first.json()["access_token"])
    second = cli.swap(code)
    assert (second.status_code, second.json()["error"]) == (400, "invalid_grant")
    assert not works(client, first.json()["access_token"])
    assert cli.refresh(first.json()["refresh_token"]).json()["error"] == "invalid_grant"


def test_a_code_needs_its_verifier_its_assistant_and_its_time(client, con):
    ada, cli = Browser(client, con), Assistant(client)
    code = cli.code(ada)
    assert cli.swap(code, code_verifier="x" * 50).json()["error"] == "invalid_grant"
    assert cli.swap(code, redirect_uri=None).json()["error"] == "invalid_request"
    assert Assistant(client).swap(code).json()["error"] == "invalid_grant"
    assert cli.token(grant_type="refresh_token", refresh_token=code).json()["error"] == "invalid_grant"
    assert not works(client, code)
    assert cli.swap(code).status_code == 200   # none of these used it up
    late = cli.code(ada)
    change(con, "UPDATE oauth_tokens SET expires_at = ? WHERE kind = 'code'", ago(seconds=1))
    assert cli.swap(late).json()["error"] == "invalid_grant"


def test_an_assistant_with_a_secret_must_give_it(client, con):
    ada = Browser(client, con)
    for method in ("client_secret_post", "client_secret_basic"):
        cli = Assistant(client, token_endpoint_auth_method=method)
        code, secret = cli.code(ada), cli.secret["client_secret"]
        cli.secret = {}
        assert cli.swap(code).status_code == cli.swap(code, client_secret="x").status_code == 401
        if method == "client_secret_post":
            cli.secret = {"client_secret": secret}
            assert cli.swap(code).status_code == 200


def test_a_refresh_token_is_replaced_and_works_a_minute_longer(client, con, capsys):
    ada, cli = Browser(client, con), Assistant(client)
    first = cli.connect(ada)
    second = cli.refresh(first["refresh_token"]).json()
    assert len({first["refresh_token"], second["refresh_token"], first["access_token"], second["access_token"]}) == 4
    again = cli.refresh(first["refresh_token"]).json()   # the reply was lost
    assert all(works(client, t["access_token"]) for t in (first, second, again))
    third = cli.refresh(second["refresh_token"]).json()
    change(con, "UPDATE oauth_tokens SET used_at = ? WHERE used_at IS NOT NULL AND kind = 'refresh'", ago(seconds=62))
    capsys.readouterr()
    late = cli.refresh(first["refresh_token"])
    assert (late.status_code, late.json()["error"]) == (400, "invalid_grant")
    assert "used before" in capsys.readouterr().out
    assert not works(client, third["access_token"])
    assert cli.refresh(third["refresh_token"]).json()["error"] == "invalid_grant"
    assert one(con, "SELECT COUNT(*) FROM oauth_tokens") == 0


def test_a_refresh_token_is_its_assistants_and_lasts_30_days(client, con):
    ada, cli = Browser(client, con), Assistant(client)
    pair = cli.connect(ada)
    other = Assistant(client)
    assert other.refresh(pair["refresh_token"]).json()["error"] == "invalid_grant"
    assert other.http.post("/revoke", data={"client_id": other.id, "client_secret": "", "token": pair[
        "refresh_token"]}).status_code == 200
    assert works(client, pair["access_token"])   # neither ended it
    assert cli.refresh(pair["access_token"]).json()["error"] == "invalid_grant"
    assert not works(client, pair["refresh_token"])
    until = datetime.fromisoformat(one(con, "SELECT expires_at FROM oauth_tokens WHERE kind = 'refresh'"))
    assert timedelta(days=29, hours=23) < until - datetime.now(timezone.utc) <= timedelta(days=30)
    change(con, "UPDATE oauth_tokens SET expires_at = ?", ago(seconds=1))
    assert not works(client, pair["access_token"])
    assert cli.refresh(pair["refresh_token"]).json()["error"] == "invalid_grant"


@pytest.mark.parametrize("address", ["http://localhost:3000", "http://localhost:3000/"])
def test_a_local_address_without_a_path(client, con, address):
    cli = Assistant(client, address=address)
    assert cli.registered.status_code == 201
    code = cli.code(Browser(client, con), redirect_uri="http://localhost:4000")
    assert cli.swap(code, redirect_uri="http://localhost:4000").status_code == 200
    assert cli.authorize(redirect_uri="http://localhost:3000/other").status_code == 400


@pytest.mark.parametrize("kind", ["code", "refresh"])
def test_two_uses_at_once(client, con, kind):
    ada, cli = Browser(client, con), Assistant(client)
    value = cli.code(ada) if kind == "code" else cli.connect(ada)["refresh_token"]
    barrier = threading.Barrier(2)

    def use(_):
        c = database.connect()
        try:
            barrier.wait()
            pair = grants.swap(c, kind, cli.id, value)
            c.commit()
            return pair
        finally:
            c.close()
    with ThreadPoolExecutor(2) as pool:
        pairs = list(pool.map(use, range(2)))
    if kind == "code":   # one wins, and the other ends what it won
        assert sum(p is not None for p in pairs) == 1 and one(con, "SELECT COUNT(*) FROM oauth_grants") == 0
    else:   # the second is within the grace
        assert pairs[0].access != pairs[1].access and all(works(client, p.access) for p in pairs)
        assert one(con, "SELECT COUNT(*) FROM oauth_tokens WHERE kind = 'refresh' AND used_at IS NOT NULL") == 1


def test_a_reset_meets_a_refresh(client, con):
    """Whichever comes first, nothing is left of the connection, and neither waits for the other for good."""
    cli = Assistant(client)
    for name in ("ada", "bea", "cleo", "dan", "eve"):
        value, barrier = cli.connect(Browser(client, con, name))["refresh_token"], threading.Barrier(2)

        def run(fn, *args):
            c = database.connect()
            try:
                barrier.wait()
                fn(c, *args)
                c.commit()
            finally:
                c.close()
        with ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(run, grants.swap, "refresh", cli.id, value),
                    pool.submit(run, people.reset, people.CLI, name, "scrypt$x")]
            assert [j.exception(20) for j in jobs] == [None, None]
        assert one(con, "SELECT COUNT(*) FROM oauth_grants") == one(con, "SELECT COUNT(*) FROM oauth_tokens") == 0


def test_a_token_is_for_this_server(client, con):
    ada, cli = Browser(client, con), Assistant(client)
    for resource in ("https://elsewhere.example/mcp", ORIGIN, f"{RESOURCE}/x", f"http://{HOST}/mcp", f"{RESOURCE}?x=1",
                     f"https://{HOST}:8443/mcp", f"https://x@{HOST}/mcp", "geo", ""):
        reply = cli.authorize(resource=resource)
        assert sent_back(reply)["error"] == "invalid_target", resource
    for resource in (None, RESOURCE, f"{RESOURCE}/", f"https://{HOST.upper()}:443/mcp"):
        assert works(client, cli.swap(cli.code(ada, resource=resource), resource=resource).json()["access_token"])
    pair = cli.connect(ada)
    change(con, "UPDATE oauth_grants SET resource = 'https://former.orchardhall.example/mcp'")
    assert not works(client, pair["access_token"])
    assert cli.refresh(pair["refresh_token"]).json()["error"] == "invalid_grant"


def sent_back(reply):
    assert reply.status_code == 302 and reply.headers["location"].startswith(LOCAL), reply.text
    return {k: v for k, (v,) in parse_qs(urlsplit(reply.headers["location"]).query).items()}


def test_a_request_the_service_cannot_check_is_refused(client, con):
    cli = Assistant(client)
    for more in ({"code_challenge": "short"}, {"code_challenge": "é" * 43}, {"state": "x" * 5000},
                 {"code_challenge": None}, {"code_challenge_method": "plain"}):
        assert sent_back(cli.authorize(**more))["error"] == "invalid_request", more
    assert sent_back(cli.authorize(scope="geo admin"))["error"] == "invalid_scope"
    assert sent_back(cli.authorize(response_type="token"))["error"] == "unsupported_response_type"
    for client_id in ("x", "\x00", "0" * 36, "é"):
        cli.id = client_id
        assert cli.authorize().status_code == 400 and cli.swap("x").status_code == 401
    assert one(con, "SELECT COUNT(*) FROM oauth_requests") == 0


# ---- Who may do what -----------------------------------------------------------------------------------------------

def test_the_role_counts_at_each_call(client, con, capsys):
    ada, bea, cli = Browser(client, con), Browser(client, con, "bea", roles.READER), Assistant(client)
    token = cli.connect(bea)["access_token"]
    refused = "Your role, reader, doesn't allow this. Ask an admin."
    assert works(client, token) and call(client, token, "label_site") == (200, refused)
    assert ada.post("/people/bea/change", role="editor", google_email="bea@orchardhall.example").status_code == 303
    assert call(client, token, "label_site") == (200, '{"labels":1}')
    change(con, "UPDATE accounts SET role = 'keeper' WHERE username = 'bea'")   # one the code doesn't know
    assert call(client, token) == (200, "Your role, keeper, doesn't allow this. Ask an admin.")
    assert [(e["who"], e["via"], e["tool"], e["outcome"]) for e in calls(capsys.readouterr().out)] == [
        ("bea", "Claude Code", "count_prompts", "ok"), ("bea", "Claude Code", "label_site", "refused"),
        ("bea", "Claude Code", "label_site", "ok"), ("bea", "Claude Code", "count_prompts", "refused")]


def test_a_tool_that_says_it_reads_cannot_write(client, con, monkeypatch):
    """Whoever calls it: the connection follows what the tool declares."""
    token = Assistant(client).connect(Browser(client, con))["access_token"]
    status, text = call(client, token, "sneak")
    assert text.startswith("internal error (ReadOnlySqlTransaction)" if db.is_postgres() else
                           "internal error (OperationalError)")
    if not db.is_postgres():   # ... nor by opening the file again
        c = db.connect_readonly()
        for sql in (f"ATTACH 'file:{config.DB_PATH}?mode=rw' AS again", f"ATTACH '{config.DB_PATH}.new' AS new",
                    f"VACUUM INTO '{config.DB_PATH}.copy'"):
            with pytest.raises(sqlite3.OperationalError):
                c.execute(sql)
        c.close()
    if db.is_postgres():   # ... and with the hosted service's role, also when the transaction isn't read-only
        import psycopg
        with mcp_reader(config.DATABASE_URL) as (url, _):
            c = db.connect_accounts(url)
            c.execute("SET TRANSACTION READ WRITE")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                sneak(c)
            c.close()
    assert one(con, "SELECT COUNT(*) FROM domain_labels") == 0


def test_a_tool_without_a_permission_or_a_connection_stops_the_start(con, monkeypatch):
    with pytest.raises(KeyError):
        server.build()   # no connection for `configure`: no tool of the core needs it
    monkeypatch.setattr(descriptions, "NEEDS", {})
    with pytest.raises(KeyError):
        server.build()


def test_named_tokens_read_with_accounts_and_without(client, con, monkeypatch, capsys):
    named = TOKENS["kiosk"]
    monkeypatch.setattr(database, "connect", lambda: pytest.fail("a named token needs no accounts"))
    alone = server.http_app(oauth.NamedTokens(TOKENS), [HOST], CONNECTIONS)
    with TestClient(alone, base_url=ORIGIN) as other:
        for c in (client, other):
            assert works(c, named) and call(c, named, "label_site")[1].startswith("Your role, reader,")
            assert not works(c, named[:-1]) and not works(c, None)
    assert {(e["who"], e["via"]) for e in calls(capsys.readouterr().out)} == {("kiosk", "token")}


def test_an_assistant_cannot_pass_for_a_token_in_the_log(client, con, capsys):
    ada = Browser(client, con)
    for name in ("token", "LOCAL"):
        assert works(client, Assistant(client, name).connect(ada)["access_token"])
    assert [e["via"] for e in calls(capsys.readouterr().out)] == ["token (assistant)", "LOCAL (assistant)"]


# ---- How a connection ends -----------------------------------------------------------------------------------------

def test_disconnect_on_the_account_page(client, con):
    ada, bea = Browser(client, con), Browser(client, con, "bea", roles.READER)
    assert "None yet" in ada.get("/account").text
    kept, ended = (Assistant(client, n).connect(ada) for n in ("Kept", "Ended <b>"))
    page = ada.get("/account").text
    assert page.index("Ended &lt;b&gt;") < page.index("<td>Kept</td>") and "Ended <b>" not in page
    ids = re.findall(r'name="connection" value="(\d+)"', page)
    assert bea.post("/account/disconnect", connection=ids[0]).status_code == 303   # it isn't hers
    for value in ("", "x", "0", "9" * 30, "é"):
        assert ada.post("/account/disconnect", connection=value).status_code == 303
    assert works(client, ended["access_token"])
    assert ada.post("/account/disconnect", connection=ids[0]).headers["location"] == "/account"
    assert not works(client, ended["access_token"]) and works(client, kept["access_token"])
    assert "Ended" not in ada.get("/account").text
    assert re.findall(r"<td>(\d)</td>", ada.get("/people").text) == ["1", "0"]


def test_a_removal_a_reset_and_a_password_of_ones_own(client, con):
    ada, cli = Browser(client, con), Assistant(client)
    bea, cleo = Browser(client, con, "bea", roles.READER), Browser(client, con, "cleo", roles.READER)
    removed, reset, own = (cli.connect(p) for p in (bea, cleo, ada))
    assert ada.post("/people/bea/remove", confirm="bea").status_code == 303
    assert ada.post("/people/cleo/reset").status_code == 200
    for pair in (removed, reset):
        assert not works(client, pair["access_token"])
        assert cli.refresh(pair["refresh_token"]).json()["error"] == "invalid_grant"
    account = one(con, "SELECT id FROM accounts WHERE username = 'ada'")
    change(con, "UPDATE accounts SET password_hash = 'former' WHERE id = ?", account)
    session = sessions.find(con, ada.cookie["cookie"].partition("=")[2])
    people.choose_password(con, session, "former", "scrypt$new")
    con.commit()
    assert works(client, own["access_token"])


def test_revoking(client, con):
    ada = Browser(client, con)
    with_secret = Assistant(client, token_endpoint_auth_method="client_secret_post")
    for kind in ("access_token", "refresh_token"):
        pair = with_secret.connect(ada)
        data = {"client_id": with_secret.id, "client_secret": with_secret.secret["client_secret"], "token": pair[kind]}
        assert client.post("/revoke", data=data).status_code == 200
        assert not works(client, pair["access_token"])
        assert client.post("/revoke", data=data).status_code == 200   # twice is fine
    assert client.post("/revoke", data={**data, "token": TOKENS["kiosk"]}).status_code == 200
    assert works(client, TOKENS["kiosk"])
    without = Assistant(client)
    pair = without.connect(ada)
    assert client.post("/revoke", data={"client_id": without.id, "token": pair["access_token"]}).status_code == 400
    assert works(client, pair["access_token"])   # the SDK's limit: docs/accounts.md, "Assistants"


# ---- What anyone can make it store or do ---------------------------------------------------------------------------

def test_old_rows_go(client, con):
    ada, cli = Browser(client, con), Assistant(client)
    pair = cli.connect(ada)
    idle = Assistant(client)
    idle.request()
    change(con, "UPDATE oauth_clients SET last_used_at = ?", ago(days=31))
    change(con, "UPDATE oauth_requests SET expires_at = ?", ago(seconds=1))
    change(con, "UPDATE oauth_tokens SET expires_at = ? WHERE kind <> 'refresh'", ago(seconds=1))
    Assistant(client)
    assert {r[0] for r in con.execute("SELECT id FROM oauth_clients")} >= {cli.id}
    assert one(con, "SELECT COUNT(*) FROM oauth_clients WHERE id = ?", idle.id) == 0
    assert one(con, "SELECT COUNT(*) FROM oauth_clients") == 2 and one(con, "SELECT COUNT(*) FROM oauth_requests") == 0
    cli.refresh(pair["refresh_token"])
    assert one(con, "SELECT COUNT(*) FROM oauth_tokens") == 3   # the used refresh token, and the new pair
    assert one(con, "SELECT last_used_at FROM oauth_clients WHERE id = ?", cli.id) > ago(minutes=1)
    change(con, "UPDATE oauth_tokens SET expires_at = ?", ago(seconds=1))
    assert "None yet" in ada.get("/account").text
    change(con, "UPDATE oauth_grants SET last_used_at = ?", ago(days=30))
    Assistant(client).connect(ada)
    assert one(con, "SELECT COUNT(*) FROM oauth_grants") == 1


def test_the_use_of_a_connection_is_written_once_an_hour(client, con):
    token = Assistant(client).connect(Browser(client, con))["access_token"]
    for minutes, written in ((59, False), (61, True)):
        before = ago(minutes=minutes)
        change(con, "UPDATE oauth_grants SET last_used_at = ?", before)
        assert works(client, token)
        assert (one(con, "SELECT last_used_at FROM oauth_grants") != before) is written


def test_a_flood_drops_the_oldest(client, con, monkeypatch):
    monkeypatch.setattr(grants, "MAX_UNUSED", 3)
    monkeypatch.setattr(grants, "MAX_REQUESTS", 3)
    connected = Assistant(client)
    connected.connect(Browser(client, con))
    first = Assistant(client)
    change(con, "UPDATE oauth_clients SET last_used_at = ?", ago(minutes=5))
    others = [Assistant(client) for _ in range(3)]
    assert connected.authorize().status_code == 302   # one with a connection stays
    assert first.authorize().status_code == 400 and one(con, "SELECT COUNT(*) FROM oauth_clients") == 4
    change(con, "UPDATE oauth_requests SET expires_at = ?", ago(minutes=-1))
    for cli in others:
        cli.request()
    assert one(con, "SELECT COUNT(*) FROM oauth_requests") == 3
    assert one(con, "SELECT COUNT(*) FROM oauth_requests WHERE client_id = ?", connected.id) == 0


def test_what_is_sent_is_short_and_plain(client, con):
    assert Assistant(client, "x" * 9000).registered.json()["error"] == "invalid_client_metadata"
    long = client.post("/register", content=b"{" + b" " * oauth.MAX_BODY, headers={"content-type": "application/json"})
    assert long.status_code == 413
    for path in ("/token", "/revoke", "/authorize"):
        assert client.post(path, data={"client_id": "x" * oauth.MAX_BODY}).status_code == 413, path
        assert client.post(path, files={"client_id": b"x"}).status_code == 415, path
    assert one(con, "SELECT COUNT(*) FROM oauth_clients") == 0


def test_a_made_up_token_that_cannot_be_ours_reads_nothing(client, con, monkeypatch):
    monkeypatch.setattr(database, "connect", lambda: pytest.fail("looked up"))
    for token in ("x", "x" * 42, "x" * 44, "é" * 43, "x" * 42 + ".", "x" * 100_000):
        assert client.get("/mcp", headers={"authorization": f"Bearer {token}".encode()}).status_code == 401


def test_named_tokens_and_pages_answer_during_a_flood(client, con, monkeypatch):
    """Made-up tokens and sign-ins that hold their connections: the lines fill, the rest goes on."""
    ada = Browser(client, con)
    monkeypatch.setattr(oauth, "checking", oauth.Line(at_once=2, waiting=2))
    monkeypatch.setattr(oauth, "swapping", oauth.Line(at_once=1, waiting=2))
    held, release = threading.Semaphore(0), threading.Event()

    def slow(con, *_):
        held.release()
        release.wait(20)
    monkeypatch.setattr(grants, "holder", slow)
    monkeypatch.setattr(grants, "registration", slow)
    # A page's own connection is the third: the flood holds two for tokens, or one for their assistants.
    for flood in (lambda i: client.get("/mcp", headers={"authorization": f"Bearer {str(i) * 43}"}).status_code,
                  lambda i: client.post("/token", data={"client_id": "0" * 36}).status_code):
        release.clear()
        with ThreadPoolExecutor(8) as pool:
            jobs = [pool.submit(flood, i) for i in range(8)]
            try:
                assert held.acquire(timeout=10)
                assert works(client, TOKENS["kiosk"])
                assert ada.get("/account").status_code == 200
            finally:
                release.set()
            found = {j.result(20) for j in jobs}
        assert found == {401, 503}
        while held.acquire(blocking=False):
            pass


def test_a_refresh_works_while_the_line_for_registering_is_full(client, con, monkeypatch):
    cli = Assistant(client)
    pair = cli.connect(Browser(client, con))
    monkeypatch.setattr(oauth, "asking", oauth.Line(at_once=1, waiting=2))
    held, release = threading.Event(), threading.Event()

    def slow(con, *_):
        held.set()
        release.wait(20)
    monkeypatch.setattr(grants, "register", slow)
    with ThreadPoolExecutor(8) as pool:
        jobs = [pool.submit(Assistant, client) for _ in range(8)]
        try:
            assert held.wait(10)
            while sum(j.done() for j in jobs) < 5:   # three have a place
                time.sleep(0.01)
            assert Assistant(client).registered.status_code == cli.authorize().status_code == 503
            pair = cli.refresh(pair["refresh_token"])
            assert pair.status_code == 200 and works(client, pair.json()["access_token"])
            assert client.post("/revoke", data={"client_id": "0" * 36, "client_secret": "", "token": "x"}
                               ).status_code == 401
        finally:
            release.set()
        assert sorted(j.result(20).registered.status_code for j in jobs) == [201] * 3 + [503] * 5


def refused_after(port, length, *pieces, wait=0.0):
    """(the reply, the seconds it took) to a request without a token that says it is so long and sends these pieces."""
    with socket.create_connection(("127.0.0.1", port), timeout=20) as s:
        began = time.monotonic()
        s.sendall(f"POST /mcp HTTP/1.1\r\nHost: {HOST}\r\nContent-Length: {length}\r\n\r\n".encode())
        for piece in pieces:
            time.sleep(wait)
            s.sendall(piece)
        reply = b""
        while part := s.recv(65536):   # raises when the connection is reset
            reply += part
            if b"\r\n\r\n" in reply and reply.endswith(b"}"):
                break
        return reply, time.monotonic() - began


def test_a_refusal_arrives_after_the_whole_request(con, monkeypatch):
    """... sent in pieces, and isn't kept waiting for one that is too long or never comes."""
    port = free_port()
    with served(server.http_app(oauth.NamedTokens(TOKENS), [HOST], CONNECTIONS), port):
        piece = b"x" * 100_000
        reply, took = refused_after(port, 9 * len(piece), *[piece] * 9, wait=0.05)
        assert reply.startswith(b"HTTP/1.1 401") and took > 0.44   # not before the last one
        monkeypatch.setattr(oauth, "UNREAD_S", 0.3)
        reply, took = refused_after(port, 1000, b"x")
        assert reply.startswith(b"HTTP/1.1 401") and 0.25 < took < 5
        monkeypatch.setattr(oauth, "UNREAD_S", 15)
        reply, took = refused_after(port, oauth.MAX_UNREAD + 1, b"x")
        assert reply.startswith(b"HTTP/1.1 401") and took < 5


def test_an_error_of_the_database_says_nothing(client, con, monkeypatch, capfd):
    ada, cli = Browser(client, con), Assistant(client)
    pair, code = cli.connect(ada), cli.code(ada)
    capfd.readouterr()

    def broken():
        raise sqlite3.OperationalError(f"near {pair['access_token']}")
    monkeypatch.setattr(database, "connect", broken)
    replies = [client.get("/mcp", headers={"authorization": f"Bearer {pair['access_token']}"}), cli.swap(code),
               cli.authorize(), Assistant(client).registered]
    assert {r.status_code for r in replies} == {503}
    assert all(r.json() == {"error": "temporarily_unavailable"} and r.headers["retry-after"] for r in replies)
    out = capfd.readouterr()
    assert out.out.count("OperationalError") == 5 and "near" not in out.out + out.err
    assert "Traceback" not in out.err


# ---- What is stored and logged -------------------------------------------------------------------------------------

def test_no_token_code_or_secret_is_stored_or_logged(client, con, caplog, capfd):
    caplog.set_level("DEBUG")
    ada = Browser(client, con)
    cli = Assistant(client, token_endpoint_auth_method="client_secret_post")
    question = cli.request()
    code = sent(answer(ada, question))["code"]
    waiting = cli.request()
    first = cli.swap(code).json()
    second = cli.refresh(first["refresh_token"]).json()
    assert works(client, second["access_token"])
    call(client, second["access_token"], "sneak")
    cli.swap(code, code_verifier="another-verifier")
    values = [code, question.partition("=")[2], waiting.partition("=")[2], *(
        t[k] for t in (first, second) for k in ("access_token", "refresh_token"))]
    stored = ""
    for table in db.PRIVATE:
        stored += "".join(str(tuple(r)) for r in con.execute(f"SELECT * FROM {table}"))
    con.commit()
    cli.swap(code)   # the second use
    out = capfd.readouterr()
    logged = out.out + out.err + "".join(r.getMessage() + str(r.exc_info or "") for r in caplog.records
                                         if not r.name.startswith("httpx"))   # the test's own client
    for value in values:
        assert value not in stored and value not in logged
    assert cli.secret["client_secret"] in stored and cli.secret["client_secret"] not in logged
    assert VERIFIER not in stored + logged and ada.csrf not in logged


def test_a_log_line_is_one_write(client, con, monkeypatch):
    """Lines of calls and refusals that end together don't mix."""
    written = []

    class Recorder:
        def write(self, text):
            if text:
                written.append(text)

        def flush(self):
            pass
    ada = Browser(client, con)
    monkeypatch.setattr(server, "LOG_STREAM", Recorder())
    monkeypatch.setattr(sys, "stdout", Recorder())
    call(client, TOKENS["kiosk"])
    Assistant(client, address="https://elsewhere.example/cb")
    ada.post("/connect", csrf="")
    monkeypatch.undo()
    assert len(written) == 3 and all(w.endswith("}\n") and json.loads(w) for w in written)


def test_exports_hold_no_assistant(client, con, tmp_path):
    import io
    import zipfile
    from storage import export
    pair = Assistant(client, "Known Assistant").connect(Browser(client, con))
    with zipfile.ZipFile(io.BytesIO(export.build_export())) as z:
        z.extract("geo.db", tmp_path / "out")
    data = (tmp_path / "out" / "geo.db").read_bytes()
    assert b"Known Assistant" not in data and sessions.hash_of(pair["access_token"]).encode() not in data


def test_the_pages_tell_how_to_connect(client, con):
    page = Browser(client, con).get("/account").text
    assert f"claude mcp add --transport http --scope user geo {RESOURCE}</pre>" in page and "Bearer" not in page
