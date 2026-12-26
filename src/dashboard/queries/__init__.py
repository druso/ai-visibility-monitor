"""Reads for the dashboard (one module per page area; this one holds the shared helpers): pure SQL to pandas, no
Streamlit, so notebooks and the MCP server can use them. Each function takes a connection: views open one per
call (Streamlit reruns on other threads)."""
import pandas as pd


def frame(con, sql, params=()):
    """A query's result as a DataFrame (SQLite or Postgres, through db's connection)."""
    cur = con.execute(sql, params)
    return pd.DataFrame([tuple(r) for r in cur.fetchall()], columns=[c[0] for c in cur.description])
