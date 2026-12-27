"""Queue tasks `analyse_answer` and `analyse_page`: the LLM analyses (analyses/<name>/, src/llm/) on answers and
cited pages, one job per mark and version. docs/llm_analysis.md has the whole picture.

- Definitions: sync_definitions() loads analyses/ into the `analyses` table (a folder whose content is not yet a
  version becomes the current one); the jobs read the table, so a version saved by the app is used too.
- Sweep: the marks that are due (storage/marks.py says which record needs which analysis; view mark_states). A job's key
  is its mark's id, its version the one the mark wants; once the mark is no longer needed, or wants another, the job is
  skipped. Those of new records are worked before those of a request.
- Request: the version's prompt and message templates filled from what the record gives (marks.contexts()).
- Check: the quotes (`quote_fields`) are the content's own words.
- Store: outputs, one per mark and version, and analysis_fields (the reply flattened). When the record gives something
  else by then, the output is out of step.
"""
import json

from llm import checks, definitions, flatten, templates
from storage import config_tables, db, false_matches, marks
from storage.retries import ITEM_TASKS
from tasks import llm

LIGHT = {"answer": "answer_light WHERE answer_id", "page": "text_light WHERE text_id"}


# ---- Definitions -------------------------------------------------------------------------------------------------

def sync_definitions(con, root=definitions.ROOT):
    """Load every folder of analyses/ into `analyses`: a new content becomes a new, current version; a content that
    is already a version (even an older one, or one the app replaced) changes nothing. Creates each folder's
    views.sql. Returns {name: "new" | "unchanged" | "older" (a known version that isn't the current one)}. Raises
    DefinitionError on a bad folder, the database's error on a bad views.sql; nothing is loaded then."""
    out = {}
    with db.savepoint(con):
        for name, d in definitions.load_all(root, config_tables.brand_names(con)).items():
            current = con.execute("SELECT version FROM current_analyses WHERE name = ?", (name,)).fetchone()
            if current and current[0] == d["version"]:
                out[name] = "unchanged"
            elif con.execute("SELECT 1 FROM analyses WHERE name = ? AND version = ?", (name, d["version"])).fetchone():
                out[name] = "older"
            else:
                config_tables.add_version(con, name, d["version"], d["config"], d["prompt"], d["schema"])
                out[name] = "new"
            if d["views"]:
                db.script(con, d["views"])
    con.commit()
    return out


def load_definitions(con):
    """Load analyses/<name>/: a folder edited since the last deploy is a new version. Says which analyses in use are not
    what the folder holds. Queues nothing."""
    try:
        loaded = sync_definitions(con)
    except Exception as e:   # a bad folder, or a views.sql the database refuses: the run has other work
        con.rollback()
        what = "" if isinstance(e, definitions.DefinitionError) else f"{type(e).__name__}: "
        print(f"Bad analysis, definitions not loaded (the previous ones stay in use): {what}{e}")
        return
    current = [r[0] for r in con.execute("SELECT name FROM current_analyses ORDER BY name")]
    con.commit()
    differ = [f"{n} (its folder holds an earlier version)" for n, state in loaded.items() if state == "older"]
    differ += [f"{n} (no folder)" for n in current if n not in loaded]
    if differ:
        print(f"Analyses in use that differ from the configuration folder: {', '.join(differ)}.")


_cache = {}   # (name, version) -> definition: validated once per process


def definition(con, name, version=None):
    """The definition of an analysis version (default: the current one), from the table; its brands aren't checked: an
    earlier version may name one that was renamed since. None if there is none."""
    sql, params = ("SELECT * FROM analyses WHERE name = ? AND version = ?", (name, version)) if version else \
                  ("SELECT * FROM current_analyses WHERE name = ?", (name,))
    row = con.execute(sql, params).fetchone()
    if not row:
        return None
    key = (row["name"], row["version"])
    if key not in _cache:
        d = definitions.from_parts(row["name"], json.loads(row["config"]), row["prompt"], json.loads(row["schema"]))
        _cache[key] = dict(d, version=row["version"])
    return _cache[key]


# ---- Requests and replies -------------------------------------------------------------------------------------------

def build_request(con, d, item_type, item_id):
    """The request of a definition on an answer or a page text, filled from what the record gives now."""
    ctx = marks.contexts(con, item_type, [item_id]).get(item_id)
    if ctx is None:
        raise ValueError(f"{item_type} {item_id} not found")
    light = con.execute(f"SELECT light_version FROM {LIGHT[item_type]} = ?", (item_id,)).fetchone()[0]
    return {"name": d["name"], "analysis": d, "item_type": item_type, "item_id": item_id, "context": ctx,
            "light_version": light, "input_hash": marks.input_hash(d, item_type, ctx),
            "system": templates.fill_text(d["prompt"], ctx),
            "user": templates.fill_text(d["config"]["message"][item_type], ctx),
            "schema": templates.fill_schema(d["schema"], ctx),
            "models": {"sync": definitions.models(d, item_type, sync=True),
                       **({} if definitions.mode(d) == "sync" else
                          {"batch": definitions.models(d, item_type, sync=False)})}}


def check(con, job, data, req):
    checks.check_quotes(data, req["analysis"]["config"].get("quote_fields") or [], req["context"]["content"])


def store(con, job, data, req, model):
    """Keep the output of the job's mark in this version, in the place of the one it had. Holds the record first, so
    what it was made from is compared with the record as it stays."""
    d, item_type, item_id = req["analysis"], req["item_type"], req["item_id"]
    false_matches.hold(con, item_type, [item_id])
    now = marks.input_hash(d, item_type, marks.contexts(con, item_type, [item_id])[item_id])
    output_id = con.execute(
        "INSERT INTO outputs (mark_id, version, light_version, input_hash, out_of_step, job_id, model, output) "
        "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT (mark_id, version) DO UPDATE SET light_version = excluded.light_version, "
        "input_hash = excluded.input_hash, out_of_step = excluded.out_of_step, job_id = excluded.job_id, "
        "model = excluded.model, output = excluded.output, created_at = excluded.created_at RETURNING id",
        (int(job["item_key"]), d["version"], req["light_version"], req["input_hash"], int(req["input_hash"] != now),
         job["id"], model, json.dumps(data, ensure_ascii=False))).fetchone()[0]
    con.execute("DELETE FROM analysis_fields WHERE output_id = ?", (output_id,))
    con.executemany("INSERT INTO analysis_fields (output_id, record, position, field, n, value) "
                    "VALUES (?,?,?,?,?,?)", [(output_id, *row) for row in flatten.flatten(data)])
    return output_id


# ---- Registration ------------------------------------------------------------------------------------------------

def _register(item_type):
    name, column = ITEM_TASKS[item_type], marks.COLUMN[item_type]

    def versions(con):
        return [r[0] for r in con.execute("SELECT DISTINCT version FROM jobs WHERE task = ? AND status = 'queued' "
                                          "ORDER BY version", (name,))]

    def modes(con):
        out = {}
        for v in versions(con):
            row = con.execute("SELECT config FROM analyses WHERE version = ?", (v,)).fetchone()
            if row and (mode := definitions.mode({"config": json.loads(row[0])})):
                out[v] = mode
        return out

    def sweep(con):
        return [tuple(r) for r in con.execute(
            f"SELECT mark_id, wanted_version FROM mark_states WHERE state = 'due' AND {column} IS NOT NULL "
            "ORDER BY CASE WHEN request_id IS NULL THEN 0 ELSE 1 END, mark_id")]

    def request(con, job):
        m = con.execute(f"SELECT analysis, {column} AS item FROM marks WHERE id = ?", (int(job["item_key"]),)).fetchone()
        return build_request(con, definition(con, m["analysis"], job["version"]), item_type, m["item"])

    def sync_models(con, version):
        row = con.execute("SELECT name FROM analyses WHERE version = ?", (version,)).fetchone()
        return definitions.models(definition(con, row["name"], version), item_type, sync=True)

    llm.register(name, versions=versions, modes=modes, sweep=sweep, request=request, check=check, store=store,
                 sync_models=sync_models,
                 later="item_key IN (SELECT CAST(id AS TEXT) FROM marks WHERE request_id IS NOT NULL)",
                 # The mark by its id, job by job: in a join on the key, Postgres may compare each job with each mark.
                 wanted="COALESCE((SELECT m.needed FROM marks m WHERE m.id = CAST(jobs.item_key AS INTEGER) "
                        "AND m.wanted_version = jobs.version), 0) = 1")


for _t in ITEM_TASKS:
    _register(_t)
