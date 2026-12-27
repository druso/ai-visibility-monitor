"""The read-only MCP server: the dashboard's reads as tools for Claude Code, over stdio. Entry script
src/mcp_server.py; tools in tools.py, their texts in descriptions.py, the server in server.py.

GRANTED is every table and view the tools read: the read-only Postgres role gets SELECT on these and nothing else
(role_sql()). A test runs every tool on SQLite recording the tables read and fails on one outside this list: add it
here, then re-run the grant on production."""
import secrets

GRANTED = (
    "prompts", "brands", "domain_labels", "settings", "annotations", "analyses", "prompt_analyses",
    "collections", "replies", "answers", "reply_redirects", "scheduler_state", "pages", "page_texts", "page_mentions",
    "sources", "quotes", "quote_checks", "organic_results", "mentions", "false_matches",
    "answer_light", "question_brands", "answer_sites", "source_light", "text_light", "domain_types",
    "analysis_results", "analysis_fields", "current_answers", "source_details", "current_analyses", "current_outputs",
    "mark_outputs", "mark_states", "marks", "outputs",
    "config_changes",   # brand renames: get_answer flags false matches under a brand's current name
)
GROUP = "geo_mcp"   # holds the grants; each person logs in with their own role in it


def role_sql(name=None):
    """The SQL creating the group role and its grants on the database it is run on (idempotent), and with `name` the
    login role geo_mcp_<name> with a generated password (10 connections: three servers sharing the login, each with
    at most server.MAX_OPEN open). Run with the admin URL (docs/mcp.md, "The database roles")."""
    lines = [
        "-- Read-only access for the MCP server. Run with the admin URL.",
        "DO $$ BEGIN",
        f"  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{GROUP}') THEN CREATE ROLE {GROUP} NOLOGIN; END IF;",
        "END $$;",
        "DO $$ BEGIN",
        f"  EXECUTE format('GRANT CONNECT ON DATABASE %I TO {GROUP}', current_database());",
        "END $$;",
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
            f"CREATE ROLE {role} LOGIN PASSWORD '{password}' CONNECTION LIMIT 10 IN ROLE {GROUP};",
            f"ALTER ROLE {role} SET default_transaction_read_only = on;",
            f"ALTER ROLE {role} SET statement_timeout = '15s';",
            f"ALTER ROLE {role} SET idle_in_transaction_session_timeout = '60s';",
            f"-- Their mcp_database_url: postgresql://{role}:{password}@<proxy host>:<port>/<database>",
            f"-- Revoke: DROP ROLE {role};",
        ]
    return "\n".join(lines) + "\n"
