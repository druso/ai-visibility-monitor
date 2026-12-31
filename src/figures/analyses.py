"""What every read of the LLM analyses starts from: an analysis's fields, the window's items it has read, and how well a
field did on the test cases. An item counts while it needs the analysis (storage/marks.py), with the output that counts
(the view current_outputs) or that of a version asked for; items are restricted to the window:
- answers: the base set's answered answers (non-branded or branded, as the filters say; never pooled);
- pages: the texts those answers' citations were read with.
The fields and their kinds (enum, occurrence, stances, strings) are llm/flatten.py's. No Streamlit."""
import json

from figures import basis
from llm import flatten
from storage import config_tables, marks


def schema(con, analysis, version=None):
    sql = ("SELECT schema FROM analyses WHERE name = ? AND version = ?" if version else
           "SELECT schema FROM current_analyses WHERE name = ?")
    row = con.execute(sql, (analysis, version) if version else (analysis,)).fetchone()
    return json.loads(row[0]) if row else None


def fields(con, analysis, version=None):
    """The fields of an analysis's schema (llm.flatten.fields()); version: default the current one."""
    return flatten.fields(schema(con, analysis, version))


def items_sql(f, analysis, item_type, version=None):
    """(sql, params): output_id, item_id, version of the window's items that need the analysis and have an output: the one that
    counts or, with a version, that version's, whichever counts."""
    base, params = basis.base_sql(f)
    items = f"SELECT answer_id FROM ({base}) b" if item_type == "answer" else basis.CITED_TEXTS.format(answers=base)
    column = marks.COLUMN[item_type]
    if version is None:
        return (f"SELECT o.output_id, o.{column} AS item_id, o.version FROM current_outputs o WHERE o.analysis = ? "
                f"AND o.{column} IN ({items})", [analysis, *params])
    return (f"SELECT o.id AS output_id, k.{column} AS item_id, o.version FROM outputs o JOIN marks k ON k.id = o.mark_id "
            f"WHERE k.needed = 1 AND k.analysis = ? AND o.version = ? AND k.{column} IN ({items})",
            [analysis, version, *params])


def evaluated(con, analysis, field):
    """The pass rate for a field on the test cases (setting `eval.<analysis>`, written by `llm_analysis.py
    --eval ... --publish`), or None: not evaluated, or evaluated on another version than the current one."""
    s = config_tables.setting(con, f"eval.{analysis}") or {}
    row = con.execute("SELECT version FROM current_analyses WHERE name = ?", (analysis,)).fetchone()
    if not s.get("fields") or not row or s.get("version") != row[0]:
        return None
    return s["fields"].get(field)
