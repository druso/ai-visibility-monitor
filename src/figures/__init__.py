"""The figures: what counts, the metrics and their statistics, what each means, and the reads behind the pages and the MCP
tools. No Streamlit and no page: the dashboard, the MCP server and notebooks read the same functions. Each takes a
connection; this module holds the helper they share."""
import pandas as pd


def frame(con, sql, params=()):
    """A query's result as a DataFrame (SQLite or Postgres, through db's connection)."""
    cur = con.execute(sql, params)
    return pd.DataFrame([tuple(r) for r in cur.fetchall()], columns=[c[0] for c in cur.description])
