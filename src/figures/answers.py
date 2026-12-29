"""Answers: the prompt × engine grid, one answer with everything about it (the answer inspector), full-text search.
No Streamlit."""
import json

import pandas as pd

from figures import basis, frame
from storage import config_tables, db, marks, schedule

ROLES = {"cited": "Cited", "listed": "Listed, not cited"}
ROLE_UNKNOWN = "Cited or only listed: the reply doesn't tell"   # role NULL


def prompt_grid(con, f):
    """One row per prompt × engine in the window (branded prompts too, flagged): answers (n), answers naming us
    (k), the brand most often named first, and the share."""
    f = basis.every_prompt(f)
    ans = basis.answers(con, f)
    if ans.empty:
        return pd.DataFrame(columns=["prompt_id", "number", "text", "group_code", "branded", "engine", "n", "k",
                                     "share", "first_brand"])
    h = basis.hits(con, f)
    us = set(h.loc[h["brand"] == basis.us(f), "answer_id"])
    first = h[(h["first_pos"] == 1) & (h["brand"] != basis.US)][["answer_id", "brand"]]
    ans = ans.assign(named=ans["answer_id"].isin(us)).merge(first, on="answer_id", how="left")
    g = ans.groupby(["prompt_id", "engine"])
    out = g.agg(n=("answer_id", "nunique"), k=("named", "sum")).reset_index()
    top = (ans.dropna(subset=["brand"]).groupby(["prompt_id", "engine"])["brand"]
           .agg(lambda s: s.value_counts().index[0]).rename("first_brand"))
    out = out.merge(top, on=["prompt_id", "engine"], how="left")
    out["share"] = out["k"] / out["n"]
    latest = ans.sort_values(["due_at", "answer_id"]).drop_duplicates("prompt_id", keep="last")
    out = out.merge(latest[["prompt_id", "branded"]], on="prompt_id")   # as its latest answer was read
    texts = prompts(con, f)[["prompt_id", "number", "text", "group_code"]]
    out = texts.merge(out, on="prompt_id").sort_values(["number", "engine"], ignore_index=True)
    return out[["prompt_id", "number", "text", "group_code", "branded", "engine", "n", "k", "first_brand", "share"]]


def prompts(con, f):
    """Every prompt: prompt_id, number, text, group_code, group_name, branded (names us by today's brands,
    config_tables.prompts_naming()), active, intent, weight."""
    df = frame(con, "SELECT p.id AS prompt_id, p.number, p.text, p.group_code, p.group_name, p.active, p.intent, "
                    "p.weight FROM prompts p ORDER BY p.number")
    df.insert(5, "branded", df["prompt_id"].isin(config_tables.prompts_naming(con, f.perspective)).astype(int))
    return df


def prompt_answers(con, f, prompt_id):
    """What came back to a prompt in the window, collections under way and replies without an answer included:
    reply_id, answer_id (None without an answer), collected_on, engine, outcome (health.QUESTIONS), error."""
    sql, params = basis.questions_sql(f)
    df = frame(con, f"SELECT reply_id, answer_id, due_at AS collected_on, engine, outcome, error FROM ({sql}) b "
                    "WHERE prompt_id = ? ORDER BY due_at DESC, reply_id DESC, engine", [*params, prompt_id])
    return df.assign(answer_id=df["answer_id"].astype("Int64"),
                     collected_on=df["collected_on"].map(schedule.shown(con)))


def outputs(con, item_type, item_id):
    """The LLM results of an answer or a page text, per analysis the output that would count: analysis, version, model,
    output, needed (0: the record no longer needs the analysis, so it is in no figure) and out_of_step (1: made from
    what the record no longer says)."""
    return [{**dict(r), "output": json.loads(r["output"])} for r in con.execute(
        "SELECT analysis, version, model, output, needed, out_of_step FROM mark_outputs "
        f"WHERE {marks.COLUMN[item_type]} = ? ORDER BY analysis", (item_id,))]


def answer(con, f, answer_id):
    """Everything about one answer: the answer and its prompt (`replaced_by`: the answer that counts instead, when its
    reply was read again; None: this one counts); brands (with snippet, whether each is us and whether an
    analysis called it a false match), and `false_matches`, the names confirmed as false; sources by role with page,
    owner and quotes; organic results (AI Overview); LLM results; and the id of the answer before it to the same prompt
    on the same engine and provider (None if none)."""
    names_us, us = basis.branded_sql(f, "a.id")
    a = con.execute(
        "SELECT a.id, r.id AS reply_id, r.engine, a.has_answer, a.model, a.answer_md, r.prompt_id, c.due_at, "
        "c.provider, "
        "CASE WHEN r.answer_id = a.id THEN NULL ELSE r.answer_id END AS replaced_by, "
        f"p.number, p.text AS prompt, {names_us} AS branded FROM answers a JOIN replies r ON r.id = a.reply_id "
        "JOIN collections c ON c.id = r.collection_id JOIN prompts p ON p.id = r.prompt_id WHERE a.id = ?",
        (*us, answer_id)).fetchone()
    if not a:
        return None
    a = dict(zip(a.keys(), a))
    a["collected_on"] = schedule.shown(con)(a["due_at"])
    results = outputs(con, "answer", answer_id)
    configs = {(name, version): cfg for name, version, cfg in con.execute("SELECT name, version, config FROM analyses")}
    renamed = config_tables.renamed_brands(con)
    false, main = set(), config_tables.main_analysis(con)
    for r in results:
        fm = json.loads(configs[(r["analysis"], r["version"])]).get("false_match_field")
        if fm and r["analysis"] == main:   # the main analysis's flags only, as on Data quality
            false |= {renamed.get(b, b) for b in r["output"].get(fm, [])}
    brands = [dict(zip(r.keys(), r), us=basis.is_ours(f, r["name"], r["kind"]), false_match=r["name"] in false)
              for r in con.execute("SELECT b.name, m.kind, m.first_pos, m.mention_count, m.snippet FROM mentions m "
                                   "JOIN brands b ON b.id = m.brand_id WHERE m.answer_id = ? ORDER BY m.first_pos",
                                   (answer_id,))]
    confirmed = [r[0] for r in con.execute("SELECT b.name FROM false_matches c JOIN brands b ON b.id = c.brand_id "
                                           "WHERE c.reply_id = ? ORDER BY b.name", (a["reply_id"],))]
    # Not from source_details, which has only the answers that count.
    sources = basis.with_owner(f, frame(
        con, "SELECT s.id AS source_id, s.role, s.marked, s.linked, s.rank, s.page_id, s.title, s.source_name, p.url, "
             f"p.domain, {basis.SITE}, l.page_type FROM sources s JOIN pages p ON p.id = s.page_id "
             "JOIN source_light l ON l.source_id = s.id LEFT JOIN answer_sites w ON w.answer_id = s.answer_id "
             f"AND w.domain = p.domain {basis.SITE_NAMES} WHERE s.answer_id = ? ORDER BY s.role, s.rank", (answer_id,)))
    quotes = frame(con, "SELECT q.source_id, q.kind, q.text FROM quotes q JOIN sources s ON s.id = q.source_id "
                        "WHERE s.answer_id = ? ORDER BY q.source_id, q.kind, q.position", (answer_id,))
    organic = frame(con, "SELECT rank, url, url_key, domain, title FROM organic_results WHERE answer_id = ? "
                         "ORDER BY rank", (answer_id,))
    prev = con.execute(
        "SELECT answer_id FROM current_answers WHERE prompt_id = ? AND engine = ? AND provider = ? "
        "AND (due_at < ? OR (due_at = ? AND reply_id < ?)) AND has_answer = 1 "
        "ORDER BY due_at DESC, reply_id DESC LIMIT 1",
        (a["prompt_id"], a["engine"], a["provider"], a["due_at"], a["due_at"], a["reply_id"])).fetchone()
    return {"answer": a, "brands": brands, "false_matches": confirmed, "sources": sources, "quotes": quotes,
            "organic": organic, "results": results, "previous_id": prev[0] if prev else None}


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
    base_sql, params = basis.base_sql(basis.every_prompt(f))
    base = frame(con, f"SELECT b.answer_id, b.due_at AS collected_on, b.engine, b.number, p.text AS prompt "
                      f"FROM ({base_sql}) b JOIN prompts p ON p.id = b.prompt_id", params)
    base["collected_on"] = base["collected_on"].map(schedule.shown(con))
    return hits.merge(base, on="answer_id")
