"""The read-only MCP server: the dashboard's reads as tools for Claude Code, over stdio. Entry script
src/mcp_server.py; tools in tools.py, their texts in descriptions.py, the server in server.py.

GRANTED is every table and view the tools read: the read-only Postgres role gets SELECT on these and nothing else
(role_sql()). A test runs every tool on SQLite recording the tables read and fails on one outside this list: add it
here, then re-run the grant on production."""
import secrets

GRANTED = (
    "prompts", "brands", "domain_labels", "domains", "settings", "annotations", "analyses", "prompt_analyses",
    "runs", "responses", "scheduler_state", "pages", "page_versions", "page_mentions", "sources", "source_urls",
    "quotes", "quote_checks", "organic_results", "mentions", "page_facts", "answer_facts", "source_facts",
    "analysis_results", "analysis_fields", "confirmed_false_matches", "source_details",
    "config_changes",   # brand renames: get_answer flags false matches under a brand's current name
)
GROUP = "geo_mcp"   # holds the grants; each person logs in with their own role in it


SERVICE = "service"   # the hosted server's login: more connections (two people's parallel calls each open one)


def role_sql(name=None, database="railway"):
    """The SQL creating the group role and its grants (idempotent), and with `name` the login role
    geo_mcp_<name> with a generated password (3 connections; the service 10). Run with the admin URL
    (docs/mcp.md, "The database roles")."""
    lines = [
        "-- Read-only access for the MCP server. Run with the admin URL.",
        "DO $$ BEGIN",
        f"  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{GROUP}') THEN CREATE ROLE {GROUP} NOLOGIN; END IF;",
        "END $$;",
        f"GRANT CONNECT ON DATABASE {database} TO {GROUP};",
        f"GRANT USAGE ON SCHEMA public TO {GROUP};",
        "REVOKE CREATE ON SCHEMA public FROM PUBLIC;   -- the default since Postgres 15",
        f"GRANT SELECT ON {', '.join(GRANTED)} TO {GROUP};",
    ]
    if name:
        if not name.isidentifier() or not name.islower():
            raise ValueError("the name must be lowercase letters, digits and _")
        role, password = f"{GROUP}_{name}", secrets.token_urlsafe(24)
        lines += [
            "",
            f"CREATE ROLE {role} LOGIN PASSWORD '{password}' CONNECTION LIMIT {10 if name == SERVICE else 3} "
            f"IN ROLE {GROUP};",
            f"ALTER ROLE {role} SET default_transaction_read_only = on;",
            f"ALTER ROLE {role} SET statement_timeout = '15s';",
            f"ALTER ROLE {role} SET idle_in_transaction_session_timeout = '60s';",
            f"-- Their mcp_database_url: postgresql://{role}:{password}@<proxy host>:<port>/{database}",
            f"-- Revoke: DROP ROLE {role};",
        ]
    return "\n".join(lines) + "\n"
