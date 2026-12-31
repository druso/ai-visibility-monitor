"""The MCP server: the tracking data as tools for an assistant; hosted, also the web app (web/).

Hosted (`--http`, e.g. a Railway service of its own): streamable HTTP at /mcp, for the named tokens of the secret
`mcp_tokens` ("name:token,...") and, once the instance has accounts (docs/accounts.md), for the assistants that people
connect by signing in, next to the web app's pages at /; `mcp_public_host` is the public domain; logs to stdout. Local
(no argument, a developer's machine): stdio, started by Claude Code from .mcp.json (`geo`); logs to stderr (stdout is
the protocol) and data/mcp_calls.jsonl.

It reads `mcp_database_url` when set (a read-only role geo_mcp_<name>, see docs/mcp.md), else the app's
usual database (DATABASE_URL, or SQLite data/geo.db), and refuses to start on a Postgres role that can write, or that can't
read a table of a tool. The accounts and the tools that change something each have a connection of their own:
`accounts_database_url` and `editor_database_url`, or the same SQLite file.

    python src/mcp_server.py                   # stdio (Claude Code does this)
    python src/mcp_server.py --http            # the hosted server on 0.0.0.0:$PORT (default 8000)
    python src/mcp_server.py --check [--http]  # the start-up checks only, then exit
    python src/mcp_server.py --role-sql [NAME] # print the SQL creating the read-only role (and NAME's login)
    python src/mcp_server.py --role-sql accounts   # ... the accounts' role and its login
    python src/mcp_server.py --role-sql editor     # ... the role of the tools that change something, and its login
"""
import argparse
import os
import re
import subprocess
import sys

import config
from accounts import database as accounts, google, people, roles
from mcpserver import editor, missing_grants, oauth, role_sql, server
from storage import db
from web import app as web


def say(text):
    print(f"mcp_server: {text}", file=sys.stderr, flush=True)


def use_mcp_database():
    """Point the app's database at mcp_database_url when it is set. True if so. Set but empty in the environment, it
    overrides .env (as DATABASE_URL= does): the local database, e.g. in tests."""
    url = os.environ["mcp_database_url"].strip() if "mcp_database_url" in os.environ else \
        config.secret("mcp_database_url")
    if url:
        config.DATABASE_URL = url
    return bool(url)


def writable(con):
    """Whether the connection's role could change the database (Postgres)."""
    row = con.execute("SELECT r.rolsuper, has_table_privilege(current_user, 'prompts', 'INSERT'), "
                      "has_database_privilege(current_database(), 'CREATE') FROM pg_roles r "
                      "WHERE r.rolname = current_user").fetchone()
    return any(row)


def behind_main():
    """How many commits this checkout is behind origin/main (None if git can't tell). Fetches first, quietly."""
    root = str(config.ROOT)
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        subprocess.run(["git", "-C", root, "fetch", "--quiet", "origin", "main"], env=env, timeout=10,
                       capture_output=True)
        out = subprocess.run(["git", "-C", root, "rev-list", "--count", "HEAD..origin/main"], env=env, timeout=5,
                             capture_output=True, text=True)
        return int(out.stdout.strip()) if out.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def code():
    """What runs: the core's version and, when hosted, the instance repository's commit."""
    commit = os.environ.get("RAILWAY_GIT_COMMIT_SHA")
    return f"core {config.core_version()}" + (f", instance commit {commit[:7]}" if commit else "")


def check_url(setting, url):
    """Exits when this isn't a database URL, without quoting it: the driver's own message would, password included."""
    if not db.valid_url(url):
        sys.exit(f"mcp_server: {setting} isn't a valid database URL. It is postgresql://user:password@host:port/"
                 "database, with the special characters of the password percent-encoded")


def check(http=False):
    """The start-up checks: the database answers, and a production role can't write (over HTTP: no role that can
    write at all) and can read what every tool reads. Exits on failure."""
    production = use_mcp_database()
    if config.DATABASE_URL:
        check_url("mcp_database_url" if production else "DATABASE_URL", config.DATABASE_URL)
    say(f"reads {db.location()}{' (mcp_database_url)' if production else ''}; {code()}")
    try:
        con = db.connect_readonly()
    except Exception as e:   # noqa: BLE001: any connection error ends here, with its reason
        sys.exit(f"mcp_server: can't open the database: {type(e).__name__}: {e}")
    try:
        con.execute("SELECT COUNT(*) FROM collections").fetchone()
        if db.is_postgres() and writable(con):
            if production or http:
                sys.exit("mcp_server: mcp_database_url's role can write to the database; it must be a read-only "
                         "geo_mcp_<name> role (python src/mcp_server.py --role-sql NAME), never the admin URL")
            say("warning: this database role can write; the server only reads, but use a read-only role")
        if db.is_postgres() and (missing := missing_grants(con)):
            sys.exit(f"mcp_server: the database role can't read {', '.join(missing)}: apply this release's schema, then run the "
                     "SQL of `python src/mcp_server.py --role-sql` with the admin URL")
    finally:
        con.close()
    if http:
        check_accounts()
        check_editor()
    else:
        n = behind_main()
        if n:
            say(f"warning: this checkout is {n} commit(s) behind origin/main: run `git pull` and restart")


def check_accounts():
    """The accounts' part of the start-up checks: their connection answers, their tables are there, and its role can't
    write the others. Exits on failure; does nothing on an instance without accounts."""
    if not accounts.on():
        return say("no accounts (accounts_database_url is unset): named tokens only, no pages")
    if db.is_postgres():
        check_url("accounts_database_url", accounts.url())
    try:
        con = accounts.connect()
        try:
            accounts.check(con)
            too_much = db.is_postgres() and writable(con)
            same = [] if too_much else [name for name in token_names() if people.find(con, name)]
        finally:
            con.close()
    except accounts.Unusable as e:
        sys.exit(f"mcp_server: {e}")
    except Exception as e:   # noqa: BLE001: any connection error ends here, with its reason
        sys.exit(f"mcp_server: can't use the accounts' database (accounts_database_url): {type(e).__name__}: {e}")
    if too_much:
        sys.exit(f"mcp_server: accounts_database_url's role can write more than the accounts; it must be "
                 f"{accounts.LOGIN} (python src/mcp_server.py --role-sql accounts), never the admin URL")
    if same:
        say(f"warning: {', '.join(same)}: a token and a person have the same name, so the logs can't tell them apart; "
            "rename the token in mcp_tokens")


def check_editor():
    """The same for the tools that change something. Does nothing where they are off, and on SQLite, where they use the
    same file."""
    if not db.is_postgres():
        return
    if not editor.on():
        return say("no changes from an assistant (editor_database_url is unset): the tools only read")
    check_url("editor_database_url", editor.url())
    try:
        con = editor.connect()
        try:
            too_much, missing = writable(con), editor.missing(con)
        finally:
            con.close()
    except Exception as e:   # noqa: BLE001: any connection error ends here, with its reason
        sys.exit(f"mcp_server: can't use the editors' database (editor_database_url): {type(e).__name__}: {e}")
    if too_much:
        sys.exit(f"mcp_server: editor_database_url's role can write more than it needs; it must be {editor.LOGIN} "
                 "(python src/mcp_server.py --role-sql editor), never the admin URL")
    if missing:
        sys.exit(f"mcp_server: the role of editor_database_url lacks {', '.join(missing)}: run the SQL of "
                 "`python src/mcp_server.py --role-sql editor` with the admin URL")


ROLES_THAT_WRITE = {"accounts": accounts.role_sql, "editor": editor.role_sql}   # --role-sql <name>


def token_names():
    """Of the named tokens; none when mcp_tokens can't be read, which http_settings() says."""
    try:
        return sorted(server.parse_tokens(config.secret("mcp_tokens")))
    except ValueError:
        return []


HOST = re.compile(r"(?P<name>[a-z0-9._-]+|\[[0-9a-f:.]+\])(:(?P<port>[0-9]{1,5}))?")


def public_host(value):
    """mcp_public_host as browsers write it: lowercase, without https:// and a final slash. Exits when more than a name
    and a port is left: the pages would then refuse every form, whose Origin is compared with it."""
    host = (value or "").strip().lower().removeprefix("https://").rstrip("/")
    if not host:
        sys.exit("mcp_server: --http needs mcp_public_host (the service's public domain, e.g. x.up.railway.app)")
    found = HOST.fullmatch(host)
    port = found and found["port"]
    if not found or port and not 0 < int(port) < 65536:
        sys.exit("mcp_server: mcp_public_host must be a domain alone (x.up.railway.app), or with a port "
                 "(127.0.0.1:8000): no http://, path or user")
    if port and int(port) == (443 if web.origin(host).startswith("https:") else 80):
        sys.exit(f"mcp_server: mcp_public_host must not name port {port}, which browsers leave out: remove it")
    return host


def google_client(host):
    """This instance's Google client, or None when it has none. Exits when only one of its two settings is there."""
    client_id, secret = config.secret("google_client_id"), config.secret("google_client_secret")
    if bool(client_id) != bool(secret):
        given, lacks = ("google_client_id", "google_client_secret")[::1 if client_id else -1]
        sys.exit(f"mcp_server: {given} is set without {lacks}: set both, or neither for no sign-in with Google")
    return google.Client(client_id, secret, web.origin(host) + web.GOOGLE_CALLBACK) if client_id else None


def http_settings():
    """(tokens, public host, Google client) for --http, from the secrets mcp_tokens, mcp_public_host and
    google_client_*. Exits when the host is missing or malformed, a token is malformed, only one of the Google settings
    is there, or there are neither tokens nor accounts: the hosted server never runs open."""
    try:
        tokens = server.parse_tokens(config.secret("mcp_tokens"))
    except ValueError as e:
        sys.exit(f"mcp_server: {e}")
    if not tokens and not accounts.on():
        sys.exit("mcp_server: --http needs mcp_tokens (name:token,...) or accounts_database_url: the server never runs "
                 "without either")
    host = public_host(config.secret("mcp_public_host"))
    return tokens, host, google_client(host)


def serve_http(tokens, host, client):
    import uvicorn
    server.LOG_STREAM, server.CALL_LOG = sys.stdout, None   # Railway's logs; the container's disk is temporary
    port = int(os.environ.get("PORT") or 8000)
    pages = accounts.on()
    app = f" and the web app (sign-in with Google {'on' if client else 'off'})" if pages else ""
    say(f"serving /mcp{app} on port {port} for {host}; named tokens: {', '.join(sorted(tokens)) or 'none'}")
    uvicorn.run(http_app(tokens, host, client) if pages else server.http_app(oauth.NamedTokens(tokens), [host]),
                host="0.0.0.0", port=port, proxy_headers=True, forwarded_allow_ips="*", access_log=False,
                log_level="warning")


def http_app(tokens, host, client=None, connections=server.CONNECTIONS):
    """The hosted service of an instance with accounts: the MCP server, its sign-in and the web app at one address."""
    site = web.Site(web.origin(host), tuple(sorted(tokens)), client, connections[roles.READ],
                    config.secret("dashboard_url"))
    return web.Headers(server.http_app(oauth.SignIn(tokens, site.origin), [host], connections, web.endpoints(site),
                                       site.origin, web.unknown(site)),
                       https=site.origin.startswith("https:"))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--role-sql", nargs="?", const="", metavar="NAME",
                    help="print the SQL for the read-only role (and NAME's login role), or with the name "
                         "`accounts` or `editor` for the role that writes for these and its login, then exit")
    ap.add_argument("--http", action="store_true", help="serve over streamable HTTP (the hosted service)")
    ap.add_argument("--check", action="store_true", help="run the start-up checks, then exit")
    args = ap.parse_args()
    if args.role_sql is not None:
        writes = ROLES_THAT_WRITE.get(args.role_sql)
        print(writes() if writes else role_sql(args.role_sql or None), end="")
        return
    check(http=args.http)
    settings = http_settings() if args.http else None
    if args.check:
        return
    if args.http:
        serve_http(*settings)
    else:
        server.build().run("stdio")


if __name__ == "__main__":
    main()
