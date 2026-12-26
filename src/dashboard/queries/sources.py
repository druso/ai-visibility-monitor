"""Sources: who supplies the answers. Owner split and domain type groups per engine, top domains and pages, the gap
matrix (top cited third-party pages × tracked brands named on them), one page in detail. Window answers are the
answered non-branded answers of the filters. No Streamlit."""
import json

import pandas as pd

from dashboard.queries import frame, page_context
from dashboard.queries import metrics as m


OWNED = {"official": "untracked brand site", "reseller": "reseller"}   # a role's group in mix(), whatever its type's


def _sources(con, f, roles=("cited",)):
    """Source rows of the window's answers: source_details joined with the base set."""
    sql, params = m.base_sql(f, 0)
    return frame(con, "SELECT d.response_id, d.engine, d.role, d.page_id, d.url, d.domain, d.domain_role, "
                      "d.type_group, d.owner, d.page_type, d.age_days FROM source_details d "
                      f"WHERE d.role IN ({','.join('?' * len(roles))}) "
                      f"AND d.response_id IN (SELECT response_id FROM ({sql}) b)", [*roles, *params])


def mix(con, f, roles=("cited",)):
    """Per engine, the share of cited sites (a site once per answer) by owner (ours / competitor / third party) and,
    for third parties, by type group: engine, owner, group, sites, share."""
    s = _sources(con, f, roles).drop_duplicates(["response_id", "domain"])
    if s.empty:
        return pd.DataFrame(columns=["engine", "owner", "group", "sites", "share"])
    s["group"] = s["type_group"].where(s["owner"] == "third_party", s["owner"])
    # A third party's own site (official site of an untracked brand, or a reseller of ours): not "ours".
    s.loc[(s["owner"] == "third_party") & s["domain_role"].isin(list(OWNED)), "group"] = s["domain_role"].map(OWNED)
    out = s.groupby(["engine", "owner", "group"]).size().rename("sites").reset_index()
    out["share"] = out["sites"] / out.groupby("engine")["sites"].transform("sum")
    return out


def fetched(con, f):
    """{'pages': pages cited in the window, 'fetched': of them with a fetched version (or alias of one)}."""
    sql, params = m.base_sql(f, 0)
    row = con.execute(
        "SELECT COUNT(DISTINCT p.id), COUNT(DISTINCT CASE WHEN t.current_version_id IS NOT NULL THEN p.id END) "
        "FROM sources s JOIN pages p ON p.id = s.page_id JOIN pages t ON t.id = COALESCE(p.alias_of, p.id) "
        f"WHERE s.role = 'cited' AND s.response_id IN (SELECT response_id FROM ({sql}) b)",
        params).fetchone()
    return {"pages": row[0], "fetched": row[1]}


def top_domains(con, f, limit=30, roles=("cited",)):
    """Domains by answers using them: domain, owner, group, answers, share (of window answers), engines.
    attrs["total"]: how many there are before the cut to `limit`."""
    s = _sources(con, f, roles)
    n = len(m.answers(con, f))
    if s.empty:
        return pd.DataFrame(columns=["domain", "owner", "group", "answers", "share", "engines"])
    g = s.groupby(["domain", "owner", "type_group"]).agg(
        answers=("response_id", "nunique"), engines=("engine", lambda e: ", ".join(sorted(set(e))))).reset_index()
    g = g.rename(columns={"type_group": "group"})
    g["share"] = g["answers"] / n if n else None
    out = g.sort_values(["answers", "domain"], ascending=[False, True]).head(limit).reset_index(drop=True)
    out.attrs["total"] = len(g)
    return out


def _pages(con, f, roles=("cited",)):
    """Every page used by the window's answers, the most used first: page_id, url, domain, owner, group, page_type,
    age_days (latest answer), answers, prompts, engines. The same columns when there are none."""
    s = _sources(con, f, roles)
    if s.empty:
        return pd.DataFrame(columns=["page_id", "url", "domain", "owner", "group", "page_type", "age_days", "answers",
                                     "prompts", "engines"])
    s = s.merge(m.answers(con, f)[["response_id", "prompt_id"]], on="response_id")
    g = s.groupby("page_id").agg(
        url=("url", "first"), domain=("domain", "first"), owner=("owner", "first"), group=("type_group", "first"),
        page_type=("page_type", "first"), age_days=("age_days", "min"), answers=("response_id", "nunique"),
        prompts=("prompt_id", "nunique"), engines=("engine", lambda e: ", ".join(sorted(set(e))))).reset_index()
    return g.sort_values(["answers", "url"], ascending=[False, True], ignore_index=True)


def top_pages(con, f, limit=50, roles=("cited",), analysis=None):
    """The first `limit` of _pages(), with version_id (the current version's, None if never fetched), names_ours,
    ours_first, n_brands, and the analysis's headline field on the page's current version (`headline`, when an analysis
    is given and has one). attrs["total"]: how many pages there are before the cut to `limit`."""
    g = _pages(con, f, roles)
    total, g = len(g), g.head(limit)
    if g.empty:
        return g.assign(version_id=None, names_ours=None, ours_first=None, n_brands=None)
    ids = g["page_id"].tolist()
    facts = frame(con, f"SELECT page_id, version_id, names_ours, ours_first, n_brands FROM page_facts "
                       f"WHERE page_id IN ({','.join('?' * len(ids))})", ids)
    g = g.merge(facts, on="page_id", how="left")
    naming = m.versions_naming_us(con, f, g["version_id"].dropna())   # the perspective's us, false matches left out
    g["names_ours"] = [None if pd.isna(v) else int(v in naming) for v in g["version_id"]]
    head = (m.report(con, analysis) or {}).get("headline") if analysis else None
    if head and len(g):
        vids = [int(v) for v in g["version_id"].dropna()]
        vals = frame(con, "SELECT ar.version_id, af.value AS headline FROM analysis_results ar "
                          "JOIN analysis_fields af ON af.result_id = ar.id WHERE ar.analysis = ? AND ar.status = 'ok' "
                          f"AND ar.item_type = 'page' AND af.record = '' AND af.field = ? "
                          f"AND ar.version_id IN ({','.join('?' * len(vids)) or 'NULL'})",
                     [analysis, head["field"], *vids])
        g = g.merge(vals, on="version_id", how="left")
    g = g.reset_index(drop=True)
    g.attrs["total"] = total
    return g


def gap_matrix(con, f, limit=20):
    """The top cited third-party pages (fetched) × tracked brands named on their current version: page_id, url,
    answers, brand, kind, first_pos (None = not named). Brands named on none of these pages are left out.
    `limit` counts pages, and so does attrs["total"], how many there are before the cut."""
    pages = _pages(con, f)
    pages = pages[pages["owner"] == "third_party"].merge(
        frame(con, "SELECT page_id, version_id FROM page_facts WHERE version_id IS NOT NULL"), on="page_id")
    total, pages = len(pages), pages.head(limit)
    if pages.empty:
        return pd.DataFrame(columns=["page_id", "url", "answers", "brand", "kind", "first_pos"])
    vids = [int(v) for v in pages["version_id"]]
    named = m.page_mentions(con, vids)   # confirmed false matches left out
    grid = pages[["page_id", "url", "answers", "version_id"]].merge(
        pd.DataFrame({"brand": named["brand"].unique()}), how="cross") if len(named) else pages.iloc[0:0]
    grid = grid.merge(named, on=["version_id", "brand"], how="left")
    kinds = named.drop_duplicates("brand").set_index("brand")["kind"]
    grid["kind"] = grid["brand"].map(kinds)
    grid = grid[["page_id", "url", "answers", "brand", "kind", "first_pos"]]
    grid.attrs["total"] = total
    return grid


def page(con, page_id):
    """A page in detail: page_context() of its current version (or None if never fetched: the page row only), plus
    its LLM results (analysis, status, output) and facts."""
    p = con.execute("SELECT * FROM pages WHERE id = ?", (page_id,)).fetchone()
    target = con.execute("SELECT current_version_id FROM pages WHERE id = ?",
                         (p["alias_of"] or p["id"],)).fetchone()[0]
    out = {"page": dict(zip(p.keys(), p)), "context": page_context(con, target) if target else None}
    facts = con.execute("SELECT * FROM page_facts WHERE page_id = ?", (page_id,)).fetchone()
    out["facts"] = dict(zip(facts.keys(), facts)) if facts else None
    out["results"] = [{"analysis": r[0], "status": r[1], "output": json.loads(r[2])} for r in con.execute(
        "SELECT analysis, status, output FROM analysis_results WHERE item_type = 'page' AND version_id = ?",
        (target,))] if target else []
    return out
