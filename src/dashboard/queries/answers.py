"""Answers: the prompt × engine grid, one answer with everything about it (the answer inspector), full-text search.
No Streamlit."""
import json

import pandas as pd

from dashboard.queries import frame
from dashboard.queries import metrics as m
from storage import config_tables, db

ROLES = {"cited": "Cited", "listed": "Listed, not cited"}
ROLE_UNKNOWN = "Cited or only listed: the reply doesn't tell"   # role NULL


def prompt_grid(con, f):
    """One row per prompt × engine in the window (branded prompts too, flagged): answers (n), answers naming us (k,
    false matches excluded), the brand most often named first, and the share."""
    ans = m.answers(con, f, branded=None)
    if ans.empty:
        return pd.DataFrame(columns=["prompt_id", "number", "text", "group_code", "branded", "engine", "n", "k",
                                     "share", "first_brand"])
    h = m.hits(con, f, branded=None)
    us = set(h.loc[h["brand"] == m.us(f), "answer_id"])
    first = h[(h["first_pos"] == 1) & (h["brand"] != m.US)][["answer_id", "brand"]]
    ans = ans.assign(named=ans["answer_id"].isin(us)).merge(first, on="answer_id", how="left")
    g = ans.groupby(["prompt_id", "engine"])
    out = g.agg(n=("answer_id", "nunique"), k=("named", "sum")).reset_index()
    top = (ans.dropna(subset=["brand"]).groupby(["prompt_id", "engine"])["brand"]
           .agg(lambda s: s.value_counts().index[0]).rename("first_brand"))
    out = out.merge(top, on=["prompt_id", "engine"], how="left")
    out["share"] = out["k"] / out["n"]
    texts = prompts(con, f)[["prompt_id", "number", "text", "group_code", "branded"]]
    return texts.merge(out, on="prompt_id").sort_values(["number", "engine"], ignore_index=True)


def prompts(con, f):
    """Every prompt: prompt_id, number, text, group_code, group_name, branded (names us, metrics.branded_sql()),
    active, intent, weight."""
    names_us, ids = m.branded_sql(f)
    return frame(con, f"SELECT p.id AS prompt_id, p.number, p.text, p.group_code, p.group_name, {names_us} AS branded, "
                      "p.active, p.intent, p.weight FROM prompts p ORDER BY p.number", ids)


def prompt_answers(con, f, prompt_id):
    """What came back to a prompt in the window, collections under way and replies without an answer included:
    reply_id, answer_id (None without an answer), collected_on, engine, outcome (health.QUESTIONS), error."""
    sql, params = m.questions_sql(f)
    df = frame(con, f"SELECT reply_id, answer_id, collected_on, engine, outcome, error FROM ({sql}) b "
                    "WHERE prompt_id = ? ORDER BY collected_on DESC, reply_id DESC, engine", [*params, prompt_id])
    return df.assign(answer_id=df["answer_id"].astype("Int64"))


def answer(con, f, answer_id):
    """Everything about one answer: the answer and its prompt (`replaced_by`: the answer that counts instead, when its
    reply was read again; None: this one counts); brands (with snippet, whether each is us and whether an
    analysis called it a false match); sources by role with page, owner and quotes; organic results
    (AI Overview); LLM results; and the id of the answer before it to the same prompt on the same engine and provider
    (None if none)."""
    names_us, ids = m.branded_sql(f)
    a = con.execute(
        "SELECT a.id, r.id AS reply_id, r.engine, a.has_answer, a.model, a.answer_md, r.prompt_id, c.due_at, "
        "substr(c.due_at, 1, 10) AS collected_on, c.provider, "
        "CASE WHEN r.answer_id = a.id THEN NULL ELSE r.answer_id END AS replaced_by, "
        f"p.number, p.text AS prompt, {names_us} AS branded FROM answers a JOIN replies r ON r.id = a.reply_id "
        "JOIN collections c ON c.id = r.collection_id JOIN prompts p ON p.id = r.prompt_id WHERE a.id = ?",
        (*ids, answer_id)).fetchone()
    if not a:
        return None
    a = dict(zip(a.keys(), a))
    results = [dict(zip(r.keys(), r)) for r in con.execute(
        "SELECT analysis, version, status, model, output FROM analysis_results WHERE item_type = 'answer' "
        "AND answer_id = ? ORDER BY analysis", (answer_id,))]
    configs = {}   # (name, version) -> config; the current version's under (name, None)
    for name, version, current, cfg in con.execute("SELECT name, version, is_current, config FROM analyses"):
        configs[(name, version)] = cfg
        if current:
            configs[(name, None)] = cfg
    for r in results:
        r["config"] = configs.get((r["analysis"], r["version"])) or configs.get((r["analysis"], None))
    renamed = config_tables.renamed_brands(con)
    false, main = set(), config_tables.main_analysis(con)
    for r in results:
        r["output"] = json.loads(r["output"])
        fm = json.loads(r.pop("config") or "{}").get("false_match_field")
        if fm and r["analysis"] == main:   # the main analysis's flags only, as on Data quality
            false |= {renamed.get(b, b) for b in r["output"].get(fm, [])}
    brands = [dict(zip(r.keys(), r), us=m.is_ours(f, r["name"], r["kind"]), false_match=r["name"] in false)
              for r in con.execute("SELECT b.name, b.kind, m.first_pos, m.mention_count, m.snippet FROM mentions m "
                                   "JOIN brands b ON b.id = m.brand_id WHERE m.answer_id = ? ORDER BY m.first_pos",
                                   (answer_id,))]
    # Not from source_details, which has only the answers that count.
    sources = frame(con, "SELECT id AS source_id, role, marked, linked, rank, page_id, title, source_name FROM sources "
                         "WHERE answer_id = ? ORDER BY role, rank", (answer_id,))
    sources = sources.merge(m.page_sites(con, f, sources["page_id"]).rename(columns={"group": "type_group"}),
                            on="page_id", how="left")
    quotes = frame(con, "SELECT q.source_id, q.kind, q.text FROM quotes q JOIN sources s ON s.id = q.source_id "
                        "WHERE s.answer_id = ? ORDER BY q.source_id, q.kind, q.position", (answer_id,))
    organic = frame(con, "SELECT rank, url, url_key, domain, title FROM organic_results WHERE answer_id = ? "
                         "ORDER BY rank", (answer_id,))
    prev = con.execute(
        "SELECT answer_id FROM current_answers WHERE prompt_id = ? AND engine = ? AND provider = ? "
        "AND (due_at < ? OR (due_at = ? AND reply_id < ?)) AND has_answer = 1 "
        "ORDER BY due_at DESC, reply_id DESC LIMIT 1",
        (a["prompt_id"], a["engine"], a["provider"], a["due_at"], a["due_at"], a["reply_id"])).fetchone()
    return {"answer": a, "brands": brands, "sources": sources, "quotes": quotes, "organic": organic,
            "results": results, "previous_id": prev[0] if prev else None}


def search(con, f, q, advanced=False):
    """Answers in the filters matching a full-text query: answer_id, collected_on, engine, number, prompt, snippet
    (matches in **bold**); only the answers that count. Postgres: English stemming; SQLite: FTS5. Raises on a bad query."""
    if db.is_postgres():
        fn = "websearch_to_tsquery" if advanced else "phraseto_tsquery"
        sql = (f"SELECT id AS answer_id, ts_headline('english', answer_md, tsq, "
               f"'StartSel=**, StopSel=**, MaxWords=24, MinWords=12') AS snippet "
               f"FROM answers, {fn}('english', ?) tsq WHERE answer_tsv @@ tsq ORDER BY ts_rank(answer_tsv, tsq) DESC")
        match = q
    else:
        sql = ("SELECT answer_id, snippet(answers_fts, 0, '**', '**', '…', 24) AS snippet "
               "FROM answers_fts WHERE answers_fts MATCH ? ORDER BY rank")
        match = q if advanced else '"' + q.replace('"', '""') + '"'
    hits = frame(con, sql, [match])
    base_sql, params = m.base_sql(f, None)
    base = frame(con, f"SELECT b.answer_id, b.collected_on, b.engine, b.number, p.text AS prompt FROM ({base_sql}) b "
                      "JOIN prompts p ON p.id = b.prompt_id", params)
    return hits.merge(base, on="answer_id")
