"""Examples: the raw items behind a figure, for the Examples page and the MCP server's get_examples. Three kinds:

- brand:     answers naming a brand (or "us"), naming it first, or not naming it; with the brand order and the text
             around the first match. Its figure: visibility or first-mention rate.
- field:     answers or cited pages whose LLM analysis gave a field a value (prominence = key; risk = crowds; value
             `origin` with stance negative; a missed brand …), with the quote. Its figure: the share of analysed
             items with that value.
- citation:  answers citing our sites, a competitor's, a given domain (without its subdomains) or page (whichever of
             its addresses is cited), or a page naming us; one row per answer × address cited, with the answer text it
             backs. Its figure: the share of answers with a source in that role that cite it.

Every list follows the filters (provider, engines, groups, window). Its figure is metrics.brand_rate(), field_rate() or
citation_rate(). No Streamlit.
"""
import pandas as pd

from figures import basis, frame, metrics
from figures import analyses as qa
from storage import schedule

ANSWER_COLS = ["answer_id", "collected_on", "week", "engine", "number", "prompt"]


def _answers(con, f, branded=0):
    """The base set's answers with their prompt; `collected_on` as lists show it (schedule.shown())."""
    ans = basis.answers(con, f, branded=branded)
    ans["collected_on"] = ans["due_at"].map(schedule.shown(con))
    prompts = frame(con, "SELECT id AS prompt_id, text AS prompt FROM prompts")
    return ans.merge(prompts, on="prompt_id")


# ---- Brands ---------------------------------------------------------------------------------------------------------

BRAND_CONDITIONS = {"named": "names it", "first": "names it first", "not_named": "doesn't name it"}


def brand_answers(con, f, brand, condition="named", branded=0):
    """Answers (answered, of the base set) meeting the condition for a brand (or basis.US): the answer columns, the
    brands in order of first mention, the brand's position, and the text around its first match (both empty
    when it isn't named)."""
    ans, h = _answers(con, f, branded), basis.hits(con, f, branded)
    hb = h[h["brand"] == brand]
    pos = hb.groupby("answer_id")["first_pos"].min()
    out = ans[metrics.meets(ans, h, brand, condition)].copy()
    if out.empty:
        return pd.DataFrame(columns=[*ANSWER_COLS, "position", "brands", "snippet"])
    ids = out["answer_id"].tolist()
    ment = frame(con, "SELECT m.answer_id, b.name, m.first_pos, m.snippet FROM mentions m "
                      f"JOIN brands b ON b.id = m.brand_id WHERE m.answer_id IN ({','.join('?' * len(ids))}) "
                      "ORDER BY m.answer_id, m.first_pos", ids)
    order = ment.groupby("answer_id")["name"].agg(" → ".join)
    snippet = ment.merge(hb[["answer_id", "first_pos"]]).set_index("answer_id")["snippet"]
    out["position"] = out["answer_id"].map(pos)
    out["brands"] = out["answer_id"].map(order).fillna("")
    out["snippet"] = out["answer_id"].map(snippet).fillna("")
    return out[[*ANSWER_COLS, "position", "brands", "snippet"]].sort_values(["collected_on", "engine", "number"],
                                                                          ascending=[False, True, True])


# ---- LLM fields -----------------------------------------------------------------------------------------------------

def field_items(con, f, analysis, record, field, value, quote=None, item_type="answer", branded=0):
    """Items (with an output that counts, in the window) where `record`/`field` has `value`, with the quote at `quote`
    (the same entry: same position in a list of objects). Answers: the answer columns; pages: page_id, url, domain,
    title. One row per item and quote."""
    sql, params = qa.items_sql(f, analysis, item_type, None, branded)
    rows = frame(con, f"SELECT i.item_id, af.position, af.field, af.value FROM ({sql}) i "
                      "JOIN analysis_fields af ON af.output_id = i.output_id WHERE af.record = ?", [*params, record])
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
        out = hit.merge(info, left_on="item_id", right_on="answer_id")
        return out[[*ANSWER_COLS, "item_id", "quote"]].sort_values(["collected_on", "engine", "number"],
                                                                 ascending=[False, True, True], ignore_index=True)
    info = frame(con, "SELECT v.id AS item_id, p.id AS page_id, p.url, p.domain, v.title FROM page_texts v "
                      f"JOIN pages p ON p.id = v.page_id WHERE v.id IN ({','.join('?' * len(ids))})", ids)
    return hit.merge(info, on="item_id")[["page_id", "url", "domain", "title", "item_id", "quote"]] \
        .sort_values("domain", ignore_index=True)


# ---- Citations ------------------------------------------------------------------------------------------------------

CITATION_SCOPES = {"ours": "our sites", "competitor": "competitors' sites", "domain": "a domain",
                   "page": "a page", "supporting": "pages naming us (any owner)"}


def citations(con, f, scope, value=None, role="cited"):
    """One row per answer × address in scope used by an answered non-branded answer of the window: the answer columns,
    page_id, url, domain, owner, type_group, role, linked, rank, and the answer text the page backs (`backs`)."""
    src = basis.sources_in(con, f, scope, value, role)
    if src.empty:
        return pd.DataFrame(columns=[*ANSWER_COLS, "page_id", "url", "domain", "owner", "type_group", "role",
                                     "linked", "rank", "backs"])
    sids = src["source_id"].tolist()
    q = frame(con, f"SELECT source_id, text FROM quotes WHERE kind = 'answer' AND source_id IN "
                   f"({','.join('?' * len(sids))}) ORDER BY source_id, position", sids)
    backs = q.groupby("source_id")["text"].agg(lambda t: " · ".join(t))
    src = src.assign(backs=src["source_id"].map(backs).fillna(""))
    out = src.merge(_answers(con, f)[ANSWER_COLS], on="answer_id")
    return out[[*ANSWER_COLS, "page_id", "url", "domain", "owner", "type_group", "role", "linked", "rank", "backs"]] \
        .sort_values(["collected_on", "engine", "number", "rank"], ascending=[False, True, True, True], ignore_index=True)
