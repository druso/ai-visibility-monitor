"""The MCP server: everything worth reading in the database as tools for an assistant, and the changes one can make. Entry script
src/mcp_server.py. The tools, listed in tools.py: the questions of questions/, and those about the set-up (setup.py), the
health (health.py) and the dashboards (boards.py); those that change something also use changing.py, on a role of their own
(editor.py). Their inputs and the form of a reply: questions/scope.py, reply.py. What
an assistant reads of them: descriptions.py. The server: server.py.

GRANTED is every table and view the tools and the web app's pages read: the read-only Postgres role gets SELECT on these and nothing else
(role_sql()), and the server doesn't start without one of them (missing_grants()). A test runs every tool on SQLite
recording the tables read and fails on one outside this list: add it here, then run the role's SQL again on production
before the release that needs it."""
import secrets

GRANTED = (
    "prompts", "brands", "domain_labels", "settings", "annotations", "dashboards", "analyses", "prompt_analyses",
    "collections", "replies", "answers", "reply_redirects", "scheduler_state", "pages", "page_texts", "page_mentions",
    "sources", "quotes", "quote_checks", "organic_results", "mentions", "false_matches",
    "answer_light", "question_brands", "answer_sites", "source_light", "text_light", "domain_types",
    "analysis_fields", "current_answers", "source_details", "current_analyses", "current_outputs",
    "mark_outputs", "mark_states", "marks", "outputs", "eval_cases", "brand_notes", "config_changes",
    "jobs", "redo_requests", "light_versions",
    "logs",   # of the web app's pages for editors only: no tool reads it
    "ads", "ad_brands", "products", "product_brands", "offers", "places", "place_brands", "search_queries",
)
GROUP = "geo_mcp"   # holds the grants; each person logs in with their own role in it


def missing_grants(con):
    """The tables of GRANTED that a Postgres connection's role can't read, those that aren't there included."""
    return [r[0] for r in con.execute(
        "SELECT t FROM unnest(?::text[]) AS t WHERE to_regclass(t) IS NULL OR NOT has_table_privilege(to_regclass(t), "
        "'SELECT') ORDER BY t", (list(GRANTED),))]


def role_sql(name=None):
    """The SQL creating the group role and its grants on the database it is run on (idempotent), and with `name` the
    login role geo_mcp_<name> with a generated password (10 connections: three servers sharing the login, each with
    at most readers.MAX_OPEN open). Run with the admin URL (docs/mcp.md, "The database roles")."""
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
