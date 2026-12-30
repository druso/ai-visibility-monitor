"""The Postgres roles that write, each limited to the tables it needs: the SQL that makes one, with its login for the hosted
service, and what a connection's role lacks. The accounts' (accounts/database.py) and the editors' (mcpserver/editor.py)."""
import secrets

# What a change log line is made of: all that such a role may write there, so not the id, which the database gives.
LOG_COLUMNS = ("at", "editor", "table_name", "key", "old", "new")
WRITE = ("SELECT", "INSERT", "UPDATE", "DELETE")


def missing(con, writes, reads=()):
    """The rights that a connection's role lacks, as "SELECT on x", those on a table that isn't there included."""
    needed = [(t, p) for t in writes for p in WRITE] + [(t, "SELECT") for t in reads]
    out = [f"{p} on {t}" for t, p in needed if not con.execute(
        "SELECT to_regclass(?) IS NOT NULL AND has_table_privilege(to_regclass(?), ?)", (t, t, p)).fetchone()[0]]
    return out + [f"INSERT on config_changes ({c})" for c in LOG_COLUMNS if not con.execute(
        "SELECT has_column_privilege(current_user, 'config_changes', ?, 'INSERT')", (c,)).fetchone()[0]]


def sql(about, group, login, setting, writes, reads):
    """The SQL creating the group and its grants on the database it is run on, and the hosted service's login unless
    there is one. Run with the admin URL, once the schema has the tables (docs/mcp.md, "The database roles")."""
    password = secrets.token_urlsafe(24)
    return "\n".join([
        f"-- {about} Run with the admin URL.",
        "DO $$ BEGIN",
        f"  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{group}') THEN CREATE ROLE {group} NOLOGIN; END IF;",
        "END $$;",
        "DO $$ BEGIN",
        f"  EXECUTE format('GRANT CONNECT ON DATABASE %I TO {group}', current_database());",
        "END $$;",
        f"GRANT USAGE ON SCHEMA public TO {group};",
        f"GRANT {', '.join(WRITE)} ON {', '.join(writes)} TO {group};",
        f"GRANT INSERT ({', '.join(LOG_COLUMNS)}) ON config_changes TO {group};",
        f"GRANT SELECT ON {', '.join(reads)} TO {group};",
        "DO $$ BEGIN",
        f"  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{login}') THEN",
        f"    CREATE ROLE {login} LOGIN PASSWORD '{password}' CONNECTION LIMIT 10 IN ROLE {group};",
        "  END IF;",
        "END $$;",
        f"ALTER ROLE {login} SET statement_timeout = '15s';",
        f"ALTER ROLE {login} SET idle_in_transaction_session_timeout = '60s';",
        f"-- The service's {setting}: postgresql://{login}:{password}@<private host>:<port>/<database>",
        "-- If the login was there before, it keeps the password it had and the one above is nobody's.",
    ]) + "\n"
