"""Examples: the raw items behind a figure, and that figure week by week (the Examples page). Three kinds:

- brand:     answers naming a brand (or "us"), naming it first, or not naming it; with the brand order and the text
             around the first match. Its figure: visibility or first-mention rate.
- field:     answers or cited pages whose LLM analysis gave a field a value (prominence = key; risk = crowds; value
             `origin` with stance negative; a missed brand …), with the quote. Its figure: the share of analysed
             items with that value.
- citation:  answers citing our sites, a competitor's, a given domain or page, or a page naming us; one row per
             answer × page, with the answer text the page backs. Its figure: the share of answers with a source of
             those types that cite it.

Every list follows the filters (provider, engines, groups, window); the weekly functions take `by=("week",)` so
metrics.trend() can roll them. No Streamlit.
"""
import pandas as pd

from dashboard import stats
from dashboard.queries import analyses as qa
from dashboard.queries import frame
from dashboard.queries import metrics as m

ANSWER_COLS = ["response_id", "run_date", "week", "engine", "number", "prompt"]


def _answers(con, f, branded=0):
    ans = m.answers(con, f, branded=branded)
    prompts = frame(con, "SELECT id AS prompt_id, text AS prompt FROM prompts")
    return ans.merge(prompts, on="prompt_id")


# ---- Brands ---------------------------------------------------------------------------------------------------------

BRAND_CONDITIONS = {"named": "names it", "first": "names it first", "not_named": "doesn't name it"}


def brand_answers(con, f, brand, condition="named", branded=0):
    """Answers (answered, of the base set) meeting the condition for a brand (or m.US): the answer columns, the
    brands in order of first mention, the brand's position, and the text around its first match."""
    ans, h = _answers(con, f, branded), m.hits(con, f, branded)
    hb = h[h["brand"] == brand]
    pos = hb.groupby("response_id")["first_pos"].min()
    named = ans["response_id"].isin(pos.index)
    keep = {"named": named, "first": ans["response_id"].map(pos).eq(1), "not_named": ~named}[condition]
    out = ans[keep].copy()
    if out.empty:
        return pd.DataFrame(columns=[*ANSWER_COLS, "position", "brands", "snippet"])
    ids = out["response_id"].tolist()
    ment = frame(con, "SELECT m.response_id, b.name, b.kind, m.first_pos, m.snippet FROM mentions m "
                      f"JOIN brands b ON b.id = m.brand_id WHERE m.response_id IN ({','.join('?' * len(ids))}) "
                      "ORDER BY m.response_id, m.first_pos", ids)
    order = ment.groupby("response_id")["name"].agg(" → ".join)
    mine = ment[ment["kind"] != "competitor"] if brand == m.US else ment[ment["name"] == brand]
    snippet = mine.groupby("response_id")["snippet"].first()
    out["position"] = out["response_id"].map(pos)
    out["brands"] = out["response_id"].map(order).fillna("")
    out["snippet"] = out["response_id"].map(snippet).fillna("")
    return out[[*ANSWER_COLS, "position", "brands", "snippet"]].sort_values(["run_date", "engine", "number"],
                                                                          ascending=[False, True, True])


# ---- LLM fields -----------------------------------------------------------------------------------------------------

def field_items(con, f, analysis, record, field, value, quote=None, item_type="answer", branded=0):
    """Items (ok results, in the window) where `record`/`field` has `value`, with the quote at `quote` (the same
    entry: same position in a list of objects). Answers: the answer columns; pages: page_id, url, domain, title.
    One row per item and quote."""
    sql, params = qa.items_sql(f, analysis, item_type, None, branded)
    rows = frame(con, f"SELECT i.item_id, af.position, af.field, af.value FROM ({sql}) i "
                      "JOIN analysis_fields af ON af.result_id = i.result_id WHERE af.record = ?", [*params, record])
    hit = rows[(rows["field"] == field) & (rows["value"] == value)][["item_id", "position"]].drop_duplicates()
    if quote:
        q = rows[rows["field"] == quote][["item_id", "position", "value"]].rename(columns={"value": "quote"})
        hit = hit.merge(q, on=["item_id", "position"], how="left")
    else:
        hit = hit.assign(quote="")
    hit["quote"] = hit["quote"].fillna("")
    if hit.empty:
        cols = [*ANSWER_COLS] if item_type == "answer" else ["page_id", "url", "domain", "title"]
        return pd.DataFrame(columns=[*cols, "item_id", "quote"])
    ids = sorted({int(i) for i in hit["item_id"]})
    if item_type == "answer":
        info = _answers(con, f, branded)[ANSWER_COLS]
        out = hit.merge(info, left_on="item_id", right_on="response_id")
        return out[[*ANSWER_COLS, "item_id", "quote"]].sort_values(["run_date", "engine", "number"],
                                                                 ascending=[False, True, True], ignore_index=True)
    info = frame(con, "SELECT v.id AS item_id, p.id AS page_id, p.url, p.domain, v.title FROM page_versions v "
                      f"JOIN pages p ON p.id = v.page_id WHERE v.id IN ({','.join('?' * len(ids))})", ids)
    return hit.merge(info, on="item_id")[["page_id", "url", "domain", "title", "item_id", "quote"]] \
        .sort_values("domain", ignore_index=True)


def field_weekly(con, f, analysis, record, field, value, by=("week",), branded=0):
    """Per week (and `by`): k = analysed answers with the value, n = analysed answers (ok)."""
    sql, params = qa.items_sql(f, analysis, "answer", None, branded)
    items = frame(con, f"SELECT i.item_id, MAX(CASE WHEN af.field = ? AND af.value = ? THEN 1 ELSE 0 END) AS hit "
                       f"FROM ({sql}) i LEFT JOIN analysis_fields af ON af.result_id = i.result_id AND af.record = ? "
                       "GROUP BY i.item_id", [field, value, *params, record])
    ans = _answers(con, f, branded)
    df = ans.merge(items, left_on="response_id", right_on="item_id")
    return m._count(df.assign(flag=df["hit"] == 1), "flag", by)


# ---- Citations ------------------------------------------------------------------------------------------------------

CITATION_SCOPES = {"ours": "our sites", "competitor": "competitors' sites", "domain": "a domain",
                   "page": "a page", "supporting": "pages naming us (any owner)"}


def _scope_sql(con, f, scope, value):
    """(condition on source_details d / page_facts pf, params). ours and supporting follow the perspective (as
    metrics.domain_citation_rate and brand_supporting_citation_rate do)."""
    if scope == "ours" and f.perspective:
        return "d.owner = 'ours' AND d.domain_brand = ?", [f.perspective]
    if scope in ("ours", "competitor"):
        return "d.owner = ?", [scope]
    if scope == "domain":
        return "(d.domain = ? OR d.domain LIKE ?)", [value, f"%.{value}"]
    if scope == "page":
        return "d.page_id = ?", [int(value)]
    if scope == "supporting":
        vids = sorted(m.versions_naming_us(con, f))
        return (f"pf.version_id IN ({','.join('?' * len(vids))})", vids) if vids else ("1 = 0", [])
    raise ValueError(f"unknown citation scope {scope!r}")


def citations(con, f, scope, value=None, types=("cited", "inline")):
    """One row per answer × page in scope used by an answered non-branded answer of the window: the answer columns,
    page_id, url, domain, owner, type_group, source_type, rank, and the answer text the page backs (`backs`)."""
    cond, args = _scope_sql(con, f, scope, value)
    sql, params = m.base_sql(f, 0)
    src = frame(con, "SELECT d.source_id, d.response_id, d.page_id, d.url, d.domain, d.owner, d.type_group, "
                     "d.source_type, d.rank FROM source_details d LEFT JOIN page_facts pf ON pf.page_id = d.page_id "
                     f"WHERE d.source_type IN ({','.join('?' * len(types))}) AND {cond} "
                     f"AND d.response_id IN (SELECT response_id FROM ({sql}) b)", [*types, *args, *params])
    if src.empty:
        return pd.DataFrame(columns=[*ANSWER_COLS, "page_id", "url", "domain", "owner", "type_group", "source_type",
                                     "rank", "backs"])
    sids = src["source_id"].tolist()
    q = frame(con, f"SELECT source_id, text FROM quotes WHERE kind = 'answer' AND source_id IN "
                   f"({','.join('?' * len(sids))}) ORDER BY source_id, position", sids)
    backs = q.groupby("source_id")["text"].agg(lambda t: " · ".join(t))
    src["backs"] = src["source_id"].map(backs).fillna("")
    out = src.merge(_answers(con, f)[ANSWER_COLS], on="response_id")
    return out[[*ANSWER_COLS, "page_id", "url", "domain", "owner", "type_group", "source_type", "rank", "backs"]] \
        .sort_values(["run_date", "engine", "number", "rank"], ascending=[False, True, True, True], ignore_index=True)


def citation_weekly(con, f, scope, value=None, types=("cited", "inline"), by=("week",)):
    """Per week (and `by`): k = answers with a source in scope, n = answers with any source of those types."""
    cond, args = _scope_sql(con, f, scope, value)
    sql, params = m.base_sql(f, 0)
    t = ",".join("?" * len(types))
    df = frame(con, f"SELECT b.*, CASE WHEN EXISTS (SELECT 1 FROM source_details d LEFT JOIN page_facts pf "
                    f"ON pf.page_id = d.page_id WHERE d.response_id = b.response_id AND d.source_type IN ({t}) "
                    f"AND {cond}) THEN 1 ELSE 0 END AS hit FROM ({sql}) b WHERE EXISTS (SELECT 1 FROM sources s "
                    f"WHERE s.response_id = b.response_id AND s.source_type IN ({t}))",
               [*types, *args, *params, *types])
    df["week"] = [stats.week_start(d).isoformat() for d in df["run_date"]] if len(df) else pd.Series(dtype=str)
    return m._count(df.assign(flag=df["hit"] == 1), "flag", by)


def brand_weekly(con, f, brand, condition="named", by=("week",), branded=0):
    """Per week (and `by`): k = answers meeting the brand condition, n = answered answers."""
    ans, h = m.answers(con, f, branded=branded), m.hits(con, f, branded)
    hb = h[h["brand"] == brand]
    pos = hb.groupby("response_id")["first_pos"].min()
    named = ans["response_id"].isin(pos.index)
    flag = {"named": named, "first": ans["response_id"].map(pos).eq(1), "not_named": ~named}[condition]
    return m._count(ans.assign(flag=flag), "flag", by)
