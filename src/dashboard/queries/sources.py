"""Sources: who supplies the answers. Owner split and domain type groups per engine, top domains and pages, the gap
matrix (top cited third-party pages × tracked brands named on them), one page in detail. Window answers are the
answered non-branded answers of the filters; owners are metrics.site_owner(). No Streamlit."""
import json
from collections import defaultdict

import pandas as pd

from common import urls
from dashboard.queries import frame
from dashboard.queries import metrics as m


OWNED = {"official": "untracked brand site", "reseller": "reseller"}   # a role's group in mix(), whatever its type's


def _sources(con, f, roles=("cited",)):
    """Source rows of the window's answers: source_details joined with the base set, with the page each resolves to
    (`main_id`: itself, or an alias's target)."""
    sql, params = m.base_sql(f, 0)
    s = frame(con, "SELECT d.response_id, d.engine, d.domain, d.domain_role, d.domain_brand, d.type_group, d.owner, "
                   "d.age_days, COALESCE(p.alias_of, p.id) AS main_id FROM source_details d "
                   f"JOIN pages p ON p.id = d.page_id WHERE d.role IN ({','.join('?' * len(roles))}) "
                   f"AND d.response_id IN (SELECT response_id FROM ({sql}) b)", [*roles, *params])
    return s.assign(owner=m.site_owner(f, s["owner"], s["domain_brand"]))


def mix(con, f, roles=("cited",)):
    """Per engine, the share of cited sites (a site once per answer) by owner (ours, competitor, third_party and,
    under a brand, our_other_brands) and, for third parties, by type group: engine, owner, group, sites, share."""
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
    """{'pages': pages cited in the window, each under its main address, 'fetched': of them with a fetched version}."""
    sql, params = m.base_sql(f, 0)
    row = con.execute(
        "SELECT COUNT(DISTINCT t.id), COUNT(DISTINCT CASE WHEN t.current_version_id IS NOT NULL THEN t.id END) "
        "FROM sources s JOIN pages p ON p.id = s.page_id JOIN pages t ON t.id = COALESCE(p.alias_of, p.id) "
        f"WHERE s.role = 'cited' AND s.response_id IN (SELECT response_id FROM ({sql}) b)",
        params).fetchone()
    return {"pages": row[0], "fetched": row[1]}


def top_domains(con, f, limit=30, roles=("cited",)):
    """Domains, as cited, by answers using them: domain, owner, group, answers, share (of the answers with a source in
    these roles: metrics.answers_citing()), engines.
    attrs["total"]: how many there are before the cut to `limit`."""
    s = _sources(con, f, roles)
    if s.empty:
        return pd.DataFrame(columns=["domain", "owner", "group", "answers", "share", "engines"])
    g = s.groupby(["domain", "owner", "type_group"]).agg(
        answers=("response_id", "nunique"), engines=("engine", lambda e: ", ".join(sorted(set(e))))).reset_index()
    g = g.rename(columns={"type_group": "group"})
    g["share"] = g["answers"] / len(m.answers_citing(con, f, roles))
    out = g.sort_values(["answers", "domain"], ascending=[False, True]).head(limit).reset_index(drop=True)
    out.attrs["total"] = len(g)
    return out


def _pages(con, f, roles=("cited",)):
    """Every page used by the window's answers, once, under its main address (an alias counts for its target), the most
    used first: page_id, url, domain, owner, group, page_type, age_days (latest answer), answers, prompts, engines. The
    same columns when there are none."""
    s = _sources(con, f, roles)
    cols = ["page_id", "url", "domain", "owner", "group", "page_type", "age_days", "answers", "prompts", "engines"]
    if s.empty:
        return pd.DataFrame(columns=cols)
    s = s.merge(m.answers(con, f)[["response_id", "prompt_id"]], on="response_id")
    g = s.groupby("main_id").agg(
        age_days=("age_days", "min"), answers=("response_id", "nunique"), prompts=("prompt_id", "nunique"),
        engines=("engine", lambda e: ", ".join(sorted(set(e))))).reset_index()
    g = g.merge(m.page_sites(con, f, g["main_id"]), left_on="main_id", right_on="page_id")[cols]
    return g.sort_values(["answers", "url"], ascending=[False, True], ignore_index=True)


def _named(con, f, version_ids):
    """Per page version (of these, the fetched ones): version_id, tracked_brands (how many it names), names_us, us_first
    (the first one named is us; None when it names none). Confirmed false matches left out."""
    vids = sorted({int(v) for v in version_ids if pd.notna(v)})
    named, naming = m.page_mentions(con, vids), m.versions_naming_us(con, f, vids)
    first = named.drop_duplicates("version_id").set_index("version_id")   # ordered by position
    ours = dict(zip(first.index, m.is_ours(f, first["brand"], first["kind"]))) if len(first) else {}
    counts = named["version_id"].value_counts()
    return pd.DataFrame([{"version_id": v, "tracked_brands": int(counts.get(v, 0)), "names_us": v in naming,
                          "us_first": bool(ours[v]) if v in ours else None} for v in vids],
                        columns=["version_id", "tracked_brands", "names_us", "us_first"]).astype({"us_first": object})


def top_pages(con, f, limit=50, roles=("cited",), analysis=None):
    """The first `limit` of _pages(), with version_id (the current version's, None if never fetched),
    tracked_brands, names_us, us_first (_named(); None without a version), and the analysis's headline field on the
    page's current version (`headline`, when an analysis is given and has one). attrs["total"]: how many
    pages there are before the cut to `limit`."""
    g = _pages(con, f, roles)
    total, g = len(g), g.head(limit)
    if g.empty:
        return g.assign(version_id=None, tracked_brands=None, names_us=None, us_first=None)
    ids = g["page_id"].tolist()
    facts = frame(con, "SELECT page_id, version_id FROM page_facts "
                       f"WHERE page_id IN ({','.join('?' * len(ids))})", ids)
    g = g.merge(facts, on="page_id", how="left")
    g = g.merge(_named(con, f, g["version_id"]), on="version_id", how="left")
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


def page_context(con, f, version_id):
    """A page version with everything that explains why it was scraped: the page, its versions, brands found
    (confirmed false matches left out), links to our sites (metrics.our_sites()), and every source row of it or of its
    aliases (answer, prompt, engine, date, role, first URL as given, quotes). For each, `version_id` is the version
    that applies (the last fetched on or before the run's date, else the first after, flagged `fetched_after_answer`).
    Each page quote has `found` (on this version) and `found_at_answer` (on the version that applied), from
    quote_checks; None = not checked yet."""
    v = con.execute("SELECT * FROM page_versions WHERE id = ?", (version_id,)).fetchone()
    page = con.execute("SELECT * FROM pages WHERE id = ?", (v["page_id"],)).fetchone()
    names_us, prompt_ids = m.branded_sql(f)
    versions = con.execute("SELECT id, fetched_at, content_hash, word_count FROM page_versions WHERE page_id = ? "
                           "ORDER BY fetched_at", (page["id"],)).fetchall()
    ids = [page["id"]] + [r["id"] for r in con.execute("SELECT id FROM pages WHERE alias_of = ?", (page["id"],))]
    rows = con.execute(
        "SELECT s.id, s.response_id, s.role, s.linked, s.rank, su.url, r.engine, u.run_date, u.provider, "
        f"p.number AS prompt_number, p.text AS prompt, {names_us} AS branded "
        "FROM sources s JOIN source_urls su ON su.source_id = s.id AND su.position = 1 "
        "JOIN responses r ON r.id = s.response_id JOIN runs u ON u.id = r.run_id "
        f"JOIN prompts p ON p.id = r.prompt_id WHERE s.page_id IN ({','.join('?' * len(ids))}) "
        "ORDER BY u.run_date, r.engine", [*prompt_ids, *ids]).fetchall()
    quotes = defaultdict(list)
    if rows:
        sids = [c["id"] for c in rows]
        for q in con.execute(f"SELECT id, source_id, kind, text FROM quotes WHERE source_id IN "
                             f"({','.join('?' * len(sids))}) ORDER BY source_id, kind, position", sids):
            quotes[q["source_id"]].append(q)
    checks = {(r["quote_id"], r["version_id"]): bool(r["found"]) for r in con.execute(
        "SELECT k.quote_id, k.version_id, k.found FROM quote_checks k JOIN page_versions v ON v.id = k.version_id "
        "WHERE v.page_id = ?", (page["id"],))}
    sources = []
    for c in rows:
        before = [x for x in versions if x["fetched_at"][:10] <= c["run_date"]]
        applies = before[-1] if before else versions[0]
        sources.append({
            **{k: c[k] for k in ("id", "response_id", "role", "linked", "rank", "engine", "run_date", "provider",
                                 "prompt_number", "prompt", "branded", "url")},
            "version_id": applies["id"], "fetched_after_answer": not before,
            "page_quotes": [{"id": q["id"], "quote": q["text"], "found": checks.get((q["id"], version_id)),
                             "found_at_answer": checks.get((q["id"], applies["id"]))}
                            for q in quotes[c["id"]] if q["kind"] == "page"],
            "answer_quotes": [q["text"] for q in quotes[c["id"]] if q["kind"] == "answer"]})
    links = [(l, urls.domain(l["url"])) for l in json.loads(v["links"] or "[]")]
    ours, false = m.our_sites(con, f, [d for _, d in links]), m.page_false_matches(con, [version_id])
    return {"page": dict(page), "version": {k: v[k] for k in v.keys() if k != "html_gz"},
            "versions": [dict(x) for x in versions],
            "brands": [dict(r) for r in con.execute(
                "SELECT b.name, b.kind, m.first_pos, m.mention_count, m.snippet FROM page_mentions m "
                "JOIN brands b ON b.id = m.brand_id WHERE m.version_id = ? ORDER BY m.first_pos", (version_id,))
                if (version_id, r["name"]) not in false],
            "links_to_us": [l for l, d in links if d in ours],
            "sources": sources}


# page_facts' columns that don't depend on whose figures "us" are.
FACTS = ("version_id", "page_type", "type_rule", "is_home", "path_depth", "words", "headings", "question_headings",
         "list_items", "tables", "md_links", "prices", "max_year")


def page(con, f, page_id):
    """A page in detail: page_context() of its current version (or None if never fetched: the page row only), plus
    its LLM results (analysis, status, output) and facts (FACTS, and _named()'s for its version)."""
    p = con.execute("SELECT * FROM pages WHERE id = ?", (page_id,)).fetchone()
    target = con.execute("SELECT current_version_id FROM pages WHERE id = ?",
                         (p["alias_of"] or p["id"],)).fetchone()[0]
    out = {"page": dict(zip(p.keys(), p)), "context": page_context(con, f, target) if target else None}
    facts = con.execute(f"SELECT {', '.join(FACTS)} FROM page_facts WHERE page_id = ?", (page_id,)).fetchone()
    named = _named(con, f, [target]).to_dict("records")
    out["facts"] = {**dict(zip(FACTS, facts)), **(named[0] if named else {})} if facts else None
    out["results"] = [{"analysis": r[0], "status": r[1], "output": json.loads(r[2])} for r in con.execute(
        "SELECT analysis, status, output FROM analysis_results WHERE item_type = 'page' AND version_id = ?",
        (target,))] if target else []
    return out
