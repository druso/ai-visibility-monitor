"""Data quality (Operations): what may skew the figures. Scraping by domain, how far the LLM analyses are and their
rejections, false matches per brand, brand candidates per week, answers without sources or brands per engine, engine
quotes found on the cited page, agreement with the hand-checked set (the eval cases). No Streamlit."""
import json

import pandas as pd

from common import brands as cb
from dashboard import stats
from dashboard.queries import frame
from dashboard.queries import metrics as m
from dashboard.queries import ops
from dashboard.queries.configuration import missed_brands
from storage import config_tables


def scraping(con, limit=30):
    """Domains with the most pages not fetched: domain, pages, ok, and per non-ok status the pages, with an error."""
    df = frame(con, "SELECT domain, COALESCE(status, 'not fetched') AS status, COUNT(*) AS pages, "
                    "MAX(last_error) AS error FROM pages WHERE alias_of IS NULL GROUP BY domain, "
                    "COALESCE(status, 'not fetched')")
    if df.empty:
        return pd.DataFrame(columns=["domain", "pages", "ok", "not ok", "statuses", "error"])
    g = df.groupby("domain")
    out = pd.DataFrame({"pages": g["pages"].sum(),
                        "ok": df[df["status"] == "ok"].groupby("domain")["pages"].sum()}).fillna(0).astype(int)
    out["not ok"] = out["pages"] - out["ok"]
    bad = df[df["status"] != "ok"]
    out["statuses"] = bad.groupby("domain").apply(
        lambda x: ", ".join(f"{s} {n}" for s, n in zip(x["status"], x["pages"])), include_groups=False)
    out["error"] = bad.groupby("domain")["error"].first()
    out = out[out["not ok"] > 0].sort_values(["not ok", "pages"], ascending=False).head(limit)
    return out.reset_index()


def llm_marks(con):
    """How far each LLM analysis is, over all its records (the view mark_states): analysis, items, state (of the version
    each record wants), records, and of them with_rejection (a check rejected a reply at least once), other_version (the
    output that counts is of another version) and out_of_step (it was made from what the record no longer says)."""
    return frame(con, "SELECT s.analysis, CASE WHEN s.answer_id IS NULL THEN 'pages' ELSE 'answers' END AS items, "
                      "s.state, COUNT(*) AS records, SUM(CASE WHEN j.rejected IS NULL THEN 0 ELSE 1 END) "
                      "AS with_rejection, SUM(s.other_version) AS other_version, SUM(COALESCE(s.out_of_step, 0)) "
                      "AS out_of_step FROM mark_states s LEFT JOIN jobs j ON j.id = s.job_id GROUP BY 1, 2, 3 ORDER BY 1, 2, 3")


def rejections(con, limit=30):
    """The latest LLM replies a check rejected: task, analysis, item, status, attempts, model, last_error, rejected (the
    reply, cut), updated_at."""
    return frame(con, f"SELECT j.task, m.analysis, {ops.ITEM} AS item, j.status, j.attempts, j.model, j.last_error, "
                      f"j.rejected, j.updated_at FROM {ops.JOBS} WHERE j.rejected IS NOT NULL "
                      "ORDER BY j.updated_at DESC LIMIT ?", (limit,))


def false_matches(con, f):
    """Per brand, the window's answered answers our text search found it in (all prompts), how many an LLM analysis
    flagged as a false match (an alert) and how many were confirmed by hand (only those change the figures: they are in
    no mention): brand, kind (today's), found, flagged, confirmed, rate (flagged of found)."""
    sql, params = m.base_sql(f, None)
    found = frame(con, "SELECT b.name AS brand, b.kind, m.answer_id, 0 AS confirmed FROM mentions m "
                       f"JOIN brands b ON b.id = m.brand_id WHERE m.answer_id IN (SELECT answer_id FROM ({sql}) x) "
                       "UNION ALL SELECT b.name, b.kind, a.answer_id, 1 FROM false_matches c "
                       "JOIN current_answers a ON a.reply_id = c.reply_id JOIN brands b ON b.id = c.brand_id "
                       f"WHERE c.removed IS NOT NULL AND a.answer_id IN (SELECT answer_id FROM ({sql}) y)",
                  params + params)
    if found.empty:
        return pd.DataFrame(columns=["brand", "kind", "found", "flagged", "confirmed", "rate"])
    flagged = m.flagged_false_matches(con, f)
    found["flagged"] = [p in flagged for p in zip(found["answer_id"], found["brand"])]
    out = found.groupby(["brand", "kind"]).agg(found=("answer_id", "nunique"), flagged=("flagged", "sum"),
                                               confirmed=("confirmed", "sum")).reset_index()
    out["rate"] = out["flagged"] / out["found"]
    return out.sort_values(["flagged", "found"], ascending=False, ignore_index=True)


def false_match_flags(con, f):
    """Every false-match flag to review: the window's answers (all prompts) and the page texts their citations were read
    with, with the flagged brand and whether it is confirmed: item_type, item_id, item (engine #prompt, or the page
    URL), brand (its name today), analysis, confirmed, by. The main analysis's flags only
    (metrics.false_match_source())."""
    sql, params = m.base_sql(f, None)
    source = m.false_match_source(con)
    cols = ["item_type", "item_id", "item", "brand", "analysis", "confirmed", "by"]
    if not source:
        return pd.DataFrame(columns=cols)
    renamed = config_tables.renamed_brands(con)
    df = frame(con, f"""
        SELECT CASE WHEN o.answer_id IS NULL THEN 'page' ELSE 'answer' END AS item_type,
               COALESCE(o.answer_id, o.text_id) AS item_id,
               COALESCE(p.url, r.engine || ' #' || pr.number || ' ' || pr.text) AS item, af.value AS brand,
               o.analysis, r.reply_id, o.text_id
        FROM mark_outputs o JOIN analysis_fields af ON af.output_id = o.output_id
        LEFT JOIN current_answers r ON r.answer_id = o.answer_id LEFT JOIN prompts pr ON pr.id = r.prompt_id
        LEFT JOIN page_texts v ON v.id = o.text_id LEFT JOIN pages p ON p.id = v.page_id
        WHERE o.analysis = ? AND af.record = ? AND (o.answer_id IN (SELECT answer_id FROM ({sql}) x)
             OR o.text_id IN ({m.CITED_TEXTS.format(answers=sql)}))
        ORDER BY 1, item""", [*source, *params, *params])
    by = {(r[0], r[1], r[2]): r[3] for r in con.execute(
        "SELECT c.reply_id, c.text_id, b.name, c.editor FROM false_matches c JOIN brands b ON b.id = c.brand_id")}
    df["brand"] = [renamed.get(b, b) for b in df["brand"]]
    ids = df[["reply_id", "text_id"]].astype(object).where(df[["reply_id", "text_id"]].notna(), None)
    df["by"] = [by.get((*i, b)) for i, b in zip(ids.itertuples(index=False, name=None), df["brand"])]
    df["confirmed"] = df["by"].notna()
    return df[cols]


def candidates_by_week(con, f, top=10):
    """Brand names the main analysis listed as missed that no tracked brand matches (now), per ISO week of the
    answers' collections (window and earlier): week, name, answers. The top names over the period only."""
    sql, params = m.base_sql(f, None, start="2000-01-01")
    analysis, field = missed_brands(con)
    df = frame(con, "SELECT b.collected_on, af.value AS name FROM analysis_fields af JOIN current_outputs o "
                    "ON o.output_id = af.output_id JOIN (" + sql + ") b ON b.answer_id = o.answer_id "
                    "WHERE af.record = ? AND o.analysis = ?",
               [*params, field, analysis])
    if df.empty:
        return pd.DataFrame(columns=["week", "name", "answers"])
    tracked = cb.load_brands(con)
    df["name"] = df["name"].str.strip()
    df = df[[not cb.brand_mentions(n, tracked) for n in df["name"]]]   # tracked since (as in candidates())
    if df.empty:
        return pd.DataFrame(columns=["week", "name", "answers"])
    df["week"] = [stats.week_start(d).isoformat() for d in df["collected_on"]]
    names = df["name"].value_counts().head(top).index
    return df[df["name"].isin(names)].groupby(["week", "name"]).size().rename("answers").reset_index()


def answers_by_engine(con, f):
    """Per engine, what became of the window's questions (all prompts, ended collections): answered, no_answer (no AI
    Overview shown), unreadable, failed; and of the answered: without any cited source
    (those whose reply doesn't tell left out), without any tracked brand (metrics.hits()), and short (under 40 words:
    e.g. an AI Overview cut to its first sentence)."""
    sql, params = m.questions_sql(f)
    df = frame(con, "SELECT b.answer_id, b.number, b.engine, b.outcome, b.not_told, a.n_cited, a.words "
                    f"FROM ({sql}) b LEFT JOIN answer_light a ON a.answer_id = b.answer_id "
                    "WHERE b.ended_at IS NOT NULL", params)
    if df.empty:
        return pd.DataFrame(columns=["engine"])
    out = df.pivot_table(index="engine", columns="outcome", values="number", aggfunc="size", fill_value=0)
    done = df[df["outcome"] == "answered"]
    told = ~done["not_told"].fillna("").str.contains('"cited"')
    out["no source"] = done[told & (done["n_cited"].fillna(0) == 0)].groupby("engine").size()
    named = done["answer_id"].isin(m.hits(con, f, None)["answer_id"])
    out["no tracked brand"] = done[~named].groupby("engine").size()
    out["under 40 words"] = done[done["words"].fillna(0) < 40].groupby("engine").size()
    return out.fillna(0).astype(int).reset_index()


def page_quotes(con, f):
    """Per engine, the quotes the engine gives from a cited page (Gemini, AI Mode) checked against the page version the
    citation was read with, and how many were found on it: engine, quotes, checked, found, rate."""
    sql, params = m.base_sql(f, None)
    df = frame(con, "SELECT b.engine, q.id, k.found FROM quotes q "
                    "JOIN sources s ON s.id = q.source_id JOIN (" + sql + ") b ON b.answer_id = s.answer_id "
                    "JOIN source_light l ON l.source_id = s.id LEFT JOIN quote_checks k ON k.quote_id = q.id "
                    "AND k.text_id = l.text_id WHERE q.kind = 'page'", params)
    if df.empty:
        return pd.DataFrame(columns=["engine", "quotes", "checked", "found", "rate"])
    df["checked"] = df["found"].notna()
    out = df.groupby("engine").agg(quotes=("id", "size"), checked=("checked", "sum"),
                                   found=("found", lambda s: int((s == 1).sum()))).reset_index()
    out["rate"] = out["found"] / out["checked"].where(out["checked"] > 0)
    return out


def evaluation(con):
    """The pass rates on the eval cases, per analysis and field (settings `eval.<analysis>`): analysis, field,
    pass rate, version measured, current (that version is the analysis's current one), date; empty until published."""
    current = {r[0]: r[1] for r in con.execute("SELECT name, version FROM current_analyses")}
    rows = []
    for key, value in con.execute("SELECT key, value FROM settings WHERE key LIKE 'eval.%'").fetchall():
        s, name = json.loads(value) or {}, key[5:]
        for field, v in (s.get("fields") or {}).items():
            rows.append((name, field, v, s.get("version"), s.get("version") == current.get(name), s.get("date")))
    return pd.DataFrame(rows, columns=["analysis", "field", "pass rate", "version", "current", "date"])
