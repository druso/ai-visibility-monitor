"""The read-only MCP server: the dashboard's figures as tools for Claude Code.

Hosted (`--http`, e.g. a Railway service of its own): streamable HTTP at /mcp, every request but /health with
`Authorization: Bearer <token>` from the secret `mcp_tokens` ("name:token,..."); `mcp_public_host` is the public
domain; logs to stdout. Local (no argument, a developer's machine): stdio, started by Claude Code from .mcp.json
(`geo`); logs to stderr (stdout is the protocol) and data/mcp_calls.jsonl.

It reads `mcp_database_url` when set (a read-only role geo_mcp_<name>, see docs/mcp.md), else the app's
usual database (DATABASE_URL, or SQLite data/geo.db), and refuses to start on a Postgres role that can write.

    python src/mcp_server.py                   # stdio (Claude Code does this)
    python src/mcp_server.py --http            # the hosted server on 0.0.0.0:$PORT (default 8000)
    python src/mcp_server.py --check [--http]  # the start-up checks only, then exit
    python src/mcp_server.py --role-sql [NAME] # print the SQL creating the read-only role (and NAME's login)
"""
import argparse
import os
import subprocess
import sys

import config
from mcpserver import role_sql, server
from storage import db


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


def commit():
    if os.environ.get("RAILWAY_GIT_COMMIT_SHA"):   # Railway's build has no .git
        return os.environ["RAILWAY_GIT_COMMIT_SHA"][:7]
    try:
        out = subprocess.run(["git", "-C", str(config.ROOT), "rev-parse", "--short", "HEAD"], timeout=5,
                             capture_output=True, text=True)
        return out.stdout.strip() or "unknown"
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"


def check(http=False):
    """The start-up checks: the database answers, and a production role can't write (over HTTP: no role that can
    write at all). Exits on failure."""
    production = use_mcp_database()
    say(f"reads {db.location()}{' (mcp_database_url)' if production else ''}; code {commit()}")
    try:
        con = db.connect_readonly()
    except Exception as e:   # noqa: BLE001: any connection error ends here, with its reason
        sys.exit(f"mcp_server: can't open the database: {type(e).__name__}: {e}")
    try:
        con.execute("SELECT COUNT(*) FROM runs").fetchone()
        if db.is_postgres() and writable(con):
            if production or http:
                sys.exit("mcp_server: mcp_database_url's role can write to the database; it must be a read-only "
                         "geo_mcp_<name> role (python src/mcp_server.py --role-sql NAME), never the admin URL")
            say("warning: this database role can write; the server only reads, but use a read-only role")
    finally:
        con.close()
    if not http:
        n = behind_main()
        if n:
            say(f"warning: this checkout is {n} commit(s) behind origin/main: run `git pull` and restart")


def http_settings():
    """(tokens, public host) for --http, from the secrets mcp_tokens and mcp_public_host. Exits when either is
    missing or malformed: the hosted server never runs open."""
    try:
        tokens = server.parse_tokens(config.secret("mcp_tokens"))
    except ValueError as e:
        sys.exit(f"mcp_server: {e}")
    host = (config.secret("mcp_public_host") or "").strip().removeprefix("https://").rstrip("/")
    if not tokens:
        sys.exit("mcp_server: --http needs mcp_tokens (name:token,...): the server never runs without tokens")
    if not host:
        sys.exit("mcp_server: --http needs mcp_public_host (the service's public domain, e.g. x.up.railway.app)")
    return tokens, host


def serve_http(tokens, host):
    import uvicorn
    server.LOG_STREAM, server.CALL_LOG = sys.stdout, None   # Railway's logs; the container's disk is temporary
    port = int(os.environ.get("PORT") or 8000)
    say(f"serving /mcp on port {port} for {host}; callers: {', '.join(sorted(tokens))}")
    uvicorn.run(server.http_app(tokens, [host]), host="0.0.0.0", port=port, proxy_headers=True,
                forwarded_allow_ips="*", access_log=False, log_level="warning")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--role-sql", nargs="?", const="", metavar="NAME",
                    help="print the SQL for the read-only role (and NAME's login role), then exit")
    ap.add_argument("--http", action="store_true", help="serve over streamable HTTP (the hosted service)")
    ap.add_argument("--check", action="store_true", help="run the start-up checks, then exit")
    args = ap.parse_args()
    if args.role_sql is not None:
        print(role_sql(args.role_sql or None), end="")
        return
    settings = http_settings() if args.http else None
    check(http=args.http)
    if args.check:
        return
    if args.http:
        serve_http(*settings)
    else:
        server.build().run("stdio")


if __name__ == "__main__":
    main()
