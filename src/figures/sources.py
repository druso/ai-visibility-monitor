"""Sources: who supplies the answers. Owner split and domain type groups per engine, top domains and pages, the gap
matrix (top cited third-party pages × tracked brands named on them), one page in detail. Window answers are the
answered non-branded answers of the filters; owners are basis.site_owner(). No Streamlit."""
import json
import re
from collections import defaultdict
from dataclasses import replace

import pandas as pd

from common import urls
from common.words import parse
from figures import basis, frame, metrics
from figures.answers import outputs
from storage import config_tables, schedule

OWNED = {"official": "untracked brand site", "reseller": "reseller"}   # a role's group in mix(), whatever its type's


def _sources(con, f, roles=("cited",)):
    """Source rows of the window's answers, the latest answer's first: source_details joined with the base set, with the
    page each resolves to (`main_id`: itself, or an alias's target)."""
    sql, params = basis.base_sql(f)
    s = frame(con, "SELECT d.answer_id, d.engine, d.domain, d.domain_role, d.domain_brand, d.type_group, d.owner, "
                   "d.age_days, COALESCE(p.alias_of, p.id) AS main_id FROM source_details d "
                   f"JOIN ({sql}) b ON b.answer_id = d.answer_id JOIN pages p ON p.id = d.page_id "
                   f"WHERE d.role IN ({','.join('?' * len(roles))}) "
                   "ORDER BY b.due_at DESC, d.answer_id DESC, d.source_id", [*params, *roles])
    return s.assign(owner=basis.site_owner(f, s["owner"], s["domain_brand"]))


def mix(con, f, roles=("cited",)):
    """Per engine, the share of cited sites (a site once per answer) by owner (ours, competitor, third_party and,
    under a brand, our_other_brands) and, for third parties, by type group: engine, owner, group, sites, share."""
    s = _sources(con, f, roles).drop_duplicates(["answer_id", "domain"])
    if s.empty:
        return pd.DataFrame(columns=["engine", "owner", "group", "sites", "share"])
    s["group"] = s["type_group"].where(s["owner"] == "third_party", s["owner"])
    # A third party's own site (official site of an untracked brand, or a reseller of ours): not "ours".
    s.loc[(s["owner"] == "third_party") & s["domain_role"].isin(list(OWNED)), "group"] = s["domain_role"].map(OWNED)
    out = s.groupby(["engine", "owner", "group"]).size().rename("sites").reset_index()
    out["share"] = out["sites"] / out.groupby("engine")["sites"].transform("sum")
    return out


def fetched(con, f):
    """{'pages': pages cited in the window, each under its main address, 'fetched': of them with a text that a citation
    of the window was read with}."""
    sql, params = basis.base_sql(f)
    row = con.execute(
        "SELECT COUNT(DISTINCT t.id), COUNT(DISTINCT CASE WHEN l.text_id IS NOT NULL THEN t.id END) "
        "FROM sources s JOIN source_light l ON l.source_id = s.id "
        "JOIN pages p ON p.id = s.page_id JOIN pages t ON t.id = COALESCE(p.alias_of, p.id) "
        f"WHERE s.role = 'cited' AND s.answer_id IN (SELECT answer_id FROM ({sql}) b)",
        params).fetchone()
    return {"pages": row[0], "fetched": row[1]}


def top_domains(con, f, limit=30, roles=("cited",)):
    """Domains, as cited, by answers using them: domain, owner and group (as for the latest of these answers), answers,
    share (of the answers with a source in these roles: basis.answers_citing()), engines.
    attrs["total"]: how many there are before the cut to `limit`."""
    s = _sources(con, f, roles)
    if s.empty:
        return pd.DataFrame(columns=["domain", "owner", "group", "answers", "share", "engines"])
    g = s.groupby("domain").agg(
        owner=("owner", "first"), type_group=("type_group", "first"), answers=("answer_id", "nunique"),
        engines=("engine", lambda e: ", ".join(sorted(set(e))))).reset_index()
    g = g.rename(columns={"type_group": "group"})
    g["share"] = g["answers"] / len(basis.answers_citing(con, f, roles))
    out = g.sort_values(["answers", "domain"], ascending=[False, True]).head(limit).reset_index(drop=True)
    out.attrs["total"] = len(g)
    return out


def _pages(con, f, roles=("cited",)):
    """Every page used by the window's answers, once, under its main address (an alias counts for its target), the most
    used first: page_id, url, domain, owner, group, page_type, text_id (basis.page_sites()), age_days (latest answer),
    answers, prompts, engines. The same columns when there are none."""
    s = _sources(con, f, roles)
    cols = ["page_id", "url", "domain", "owner", "group", "page_type", "text_id", "age_days", "answers", "prompts",
            "engines"]
    if s.empty:
        return pd.DataFrame(columns=cols)
    s = s.merge(basis.answers(con, f)[["answer_id", "prompt_id"]], on="answer_id")
    g = s.groupby("main_id").agg(
        age_days=("age_days", "min"), answers=("answer_id", "nunique"), prompts=("prompt_id", "nunique"),
        engines=("engine", lambda e: ", ".join(sorted(set(e))))).reset_index()
    g = g.merge(basis.page_sites(con, f, roles).rename(columns={"type_group": "group"}), left_on="main_id",
                right_on="page_id")[cols]
    return g.sort_values(["answers", "url"], ascending=[False, True], ignore_index=True)


def _named(con, f, text_ids):
    """Per page version (of these, the fetched ones): text_id, tracked_brands (how many it names), names_us, us_first
    (the first one named is us; None when it names none)."""
    vids = sorted({int(v) for v in text_ids if pd.notna(v)})
    named, naming = basis.page_mentions(con, vids), basis.versions_naming_us(con, f, vids)
    first = named.drop_duplicates("text_id").set_index("text_id")   # ordered by position
    ours = dict(zip(first.index, basis.is_ours(f, first["brand"], first["kind"]))) if len(first) else {}
    counts = named["text_id"].value_counts()
    return pd.DataFrame([{"text_id": v, "tracked_brands": int(counts.get(v, 0)), "names_us": v in naming,
                          "us_first": bool(ours[v]) if v in ours else None} for v in vids],
                        columns=["text_id", "tracked_brands", "names_us", "us_first"]).astype({"us_first": object})


def top_pages(con, f, limit=50, roles=("cited",), analysis=None):
    """The first `limit` of _pages(), with tracked_brands, names_us, us_first (_named(), of its text_id; None without
    one), and the analysis's headline field on that version (`headline`, when an analysis is given and has one).
    attrs["total"]: how many pages there are before the cut to `limit`."""
    g = _pages(con, f, roles)
    total, g = len(g), g.head(limit)
    if g.empty:
        return g.assign(tracked_brands=None, names_us=None, us_first=None)
    g = g.merge(_named(con, f, g["text_id"]), on="text_id", how="left")
    head = (metrics.report(con, analysis) or {}).get("headline") if analysis else None
    if head and len(g):
        vids = [int(v) for v in g["text_id"].dropna()]
        vals = frame(con, "SELECT o.text_id, af.value AS headline FROM current_outputs o "
                          "JOIN analysis_fields af ON af.output_id = o.output_id WHERE o.analysis = ? "
                          "AND af.record = '' AND af.field = ? "
                          f"AND o.text_id IN ({','.join('?' * len(vids)) or 'NULL'})",
                     [analysis, head["field"], *vids])
        g = g.merge(vals, on="text_id", how="left")
    g = g.reset_index(drop=True)
    g.attrs["total"] = total
    return g


def gap_matrix(con, f, limit=20):
    """The top cited third-party pages (fetched) × tracked brands named on their text (_pages()): page_id, url,
    answers, brand, kind (today's), first_pos (None = not named). Brands named on none of these pages are left out.
    `limit` counts pages, and so does attrs["total"], how many there are before the cut."""
    pages = _pages(con, f)
    pages = pages[(pages["owner"] == "third_party") & pages["text_id"].notna()]
    total, pages = len(pages), pages.head(limit)
    if pages.empty:
        return pd.DataFrame(columns=["page_id", "url", "answers", "brand", "kind", "first_pos"])
    vids = [int(v) for v in pages["text_id"]]
    named = basis.page_mentions(con, vids)
    grid = pages[["page_id", "url", "answers", "text_id"]].merge(
        pd.DataFrame({"brand": named["brand"].unique()}), how="cross") if len(named) else pages.iloc[0:0]
    grid = grid.merge(named, on=["text_id", "brand"], how="left")
    grid["kind"] = grid["brand"].map(config_tables.brand_kinds(con))
    grid = grid[["page_id", "url", "answers", "brand", "kind", "first_pos"]]
    grid.attrs["total"] = total
    return grid


def gaps(con, f):
    """The cited third-party pages with a text, the most used first, and the tracked brands each names, in order: page_id,
    url, site_type, text_id, answers, names_us, brands."""
    pages = _pages(con, f)
    pages = pages[(pages["owner"] == "third_party") & pages["text_id"].notna()].reset_index(drop=True)
    named = basis.page_mentions(con, pages["text_id"])
    brands, naming = named.groupby("text_id")["brand"].agg(list), basis.versions_naming_us(con, f, pages["text_id"])
    pages = pages.rename(columns={"group": "site_type"})
    pages["brands"] = [brands.get(i, []) for i in pages["text_id"]]
    pages["names_us"] = pages["text_id"].isin(naming)
    return pages[["page_id", "url", "site_type", "text_id", "answers", "names_us", "brands"]]


READ, NOT_READ = "read", "not_read"


def listed(con, f, words=None, status=None):
    """The pages the answers cite, the most used first, under their main addresses: page_id, url, domain, owner, site_type,
    text_id (as the latest citation read it), answers, non_branded, branded (the answers by whether their prompt names us)
    and, for one without a text, state and error. Here the filters say something else of a page: sites are its own, and
    fields what an analysis found on the page itself. words: those its title and text have (with_words()). status: only
    those with a text (READ) or without (NOT_READ). attrs["looked_in"]: the texts the fields were looked for in."""
    asked, f = f, replace(f, fields=None)
    pages = _pages(con, f).rename(columns={"group": "site_type"})
    for name, branded in (("non_branded", 0), ("branded", 1)):
        same = f.branded == branded
        n = pages if same else _pages(con, replace(f, branded=branded)) if f.branded is None else pages.iloc[0:0]
        pages[name] = pages["page_id"].map(n.set_index("page_id")["answers"]).fillna(0).astype(int)
    if f.sites is not None:
        pages = pages[pages["domain"].isin(f.sites)]
    if f.pages is not None:
        main = {r[0] for r in con.execute("SELECT COALESCE(alias_of, id) FROM pages WHERE id IN "
                                          f"({','.join('?' * len(f.pages))})", list(f.pages))}
        pages = pages[pages["page_id"].isin(main)]
    if status:
        pages = pages[pages["text_id"].notna() == (status == READ)]
    if words:
        pages = pages[pages["text_id"].isin(with_words(con, pages["text_id"].dropna(), words))]
    texts = pages["text_id"].dropna().tolist()
    for c in asked.fields or ():
        said, params = c.sql("t.id", "page")
        pages = pages[pages["text_id"].isin({r[0] for r in con.execute(f"SELECT t.id FROM page_texts t WHERE {said}", params)})]
    states = {r[0]: (r[1], r[2]) for r in con.execute("SELECT id, status, last_error FROM pages WHERE current_text_id IS NULL")}
    unread = pages["text_id"].isna()
    pages["state"] = [(states.get(i, (None,))[0] or "not fetched") if u else None for i, u in zip(pages["page_id"], unread)]
    pages["error"] = [states.get(i, (None, None))[1] if u else None for i, u in zip(pages["page_id"], unread)]
    pages = pages[["page_id", "url", "domain", "owner", "site_type", "text_id", "answers", "non_branded", "branded", "state",
                   "error"]].reset_index(drop=True)
    pages.attrs["looked_in"] = texts
    return pages


def with_words(con, text_ids, words):
    """Of these page texts, those whose title or text has the words (common/words.py), as spelled, whatever their case
    and also inside a longer word. Every text is read once, whatever the number of words: under half a second for 3,000
    texts, so there is no index."""
    ids = [int(i) for i in text_ids]
    if not ids:
        return set()
    tests, params = [], []
    for t in parse(words):
        tests.append(("NOT " if t.without else "") + "(" + " OR ".join(["x LIKE ? ESCAPE '!'"] * len(t.any)) + ")")
        params += ["%" + re.sub(r"([!%_])", r"!\1", w.lower()) + "%" for w in t.any]
    return {r[0] for r in con.execute(
        "WITH s AS MATERIALIZED (SELECT id, lower(COALESCE(title, '') || ' ' || COALESCE(text_md, '')) AS x FROM page_texts "
        f"WHERE id IN ({','.join('?' * len(ids))})) SELECT id FROM s WHERE {' AND '.join(tests)}", [*ids, *params])}


def snippets(con, text_ids, words, around=120):
    """{text id: the first place in the text where one of the words stands, with `around` characters on each side}."""
    ids = [int(i) for i in text_ids]
    wanted = "|".join(re.escape(w) for t in parse(words) if not t.without for w in t.any)
    out = {}
    for i, text in con.execute(f"SELECT id, text_md FROM page_texts WHERE id IN ({','.join('?' * len(ids)) or 'NULL'})", ids):
        if m := re.search(wanted, text or "", re.I):
            start, end = max(0, m.start() - around), m.end() + around
            out[i] = ("…" if start else "") + " ".join(
                f"{text[start:m.start()]}**{m[0]}**{text[m.end():end]}".split()) + ("…" if end < len(text) else "")
    return out


def page_context(con, f, text_id):
    """A page version with everything that explains why it was scraped: the page, its versions (its own, and any other
    page's that a citation of it was read with: `url` says whose; the oldest first), brands found, links to our sites
    (basis.our_sites()), and every source row of it or of its aliases (answer, prompt, engine, date, role, first URL
    as given, quotes). For each, `text_id` is the version the citation was read with (None: none yet),
    `fetched_after_answer` whether that one was fetched after the answer's date. Each page quote has `found_at_answer`:
    whether it is on that version (quote_checks; None without one)."""
    v = con.execute("SELECT * FROM page_texts WHERE id = ?", (text_id,)).fetchone()
    page = con.execute("SELECT * FROM pages WHERE id = ?", (v["page_id"],)).fetchone()
    names_us, us = basis.branded_sql(f)
    ids = [page["id"]] + [r["id"] for r in con.execute("SELECT id FROM pages WHERE alias_of = ?", (page["id"],))]
    rows = con.execute(
        "SELECT s.id, s.answer_id, s.role, s.linked, s.rank, s.url, l.text_id, t.fetched_at, a.engine, a.due_at, "
        "a.collected_on, a.provider, "
        f"p.number AS prompt_number, p.text AS prompt, {names_us} AS branded "
        "FROM sources s JOIN current_answers a ON a.answer_id = s.answer_id "
        "JOIN source_light l ON l.source_id = s.id LEFT JOIN page_texts t ON t.id = l.text_id "
        f"JOIN prompts p ON p.id = a.prompt_id WHERE s.page_id IN ({','.join('?' * len(ids))}) "
        "ORDER BY a.due_at, a.engine", [*us, *ids]).fetchall()
    read = sorted({c["text_id"] for c in rows if c["text_id"]})
    versions = con.execute(
        "SELECT t.id, t.fetched_at, t.content_hash, t.word_count, p.url FROM page_texts t "
        "JOIN pages p ON p.id = t.page_id "
        f"WHERE t.page_id = ? AND t.replaced_by IS NULL OR t.id IN ({','.join('?' * len(read)) or 'NULL'}) "
        "ORDER BY t.fetched_at, t.id", [page["id"], *read]).fetchall()
    quotes = defaultdict(list)
    if rows:
        sids = [c["id"] for c in rows]
        for q in con.execute(f"SELECT id, source_id, kind, text FROM quotes WHERE source_id IN "
                             f"({','.join('?' * len(sids))}) ORDER BY source_id, kind, position", sids):
            quotes[q["source_id"]].append(q)
    checks = {(r["quote_id"], r["text_id"]): bool(r["found"]) for r in con.execute(
        "SELECT k.quote_id, k.text_id, k.found FROM quote_checks k JOIN quotes q ON q.id = k.quote_id "
        f"JOIN sources s ON s.id = q.source_id WHERE s.page_id IN ({','.join('?' * len(ids))})", ids)}
    shown = schedule.shown(con)
    sources = [{
        **{k: c[k] for k in ("id", "answer_id", "role", "linked", "rank", "engine", "provider", "prompt_number",
                             "prompt", "branded", "url", "text_id")}, "collected_on": shown(c["due_at"]),
        "fetched_after_answer": bool(c["text_id"]) and c["fetched_at"][:10] > c["collected_on"],
        "page_quotes": [{"id": q["id"], "quote": q["text"], "found_at_answer": checks.get((q["id"], c["text_id"]))}
                        for q in quotes[c["id"]] if q["kind"] == "page"],
        "answer_quotes": [q["text"] for q in quotes[c["id"]] if q["kind"] == "answer"]} for c in rows]
    links = [(l, urls.domain(l["url"])) for l in json.loads(v["links"] or "[]")]
    ours = basis.our_sites(con, f, [d for _, d in links])
    return {"page": dict(page), "version": {k: v[k] for k in v.keys() if k != "html_gz"},
            "versions": [dict(x) for x in versions],
            "brands": [dict(r) for r in con.execute(
                "SELECT b.name, m.kind, m.first_pos, m.mention_count, m.snippet FROM page_mentions m "
                "JOIN brands b ON b.id = m.brand_id WHERE m.text_id = ? ORDER BY m.first_pos", (text_id,))],
            "links_to_us": [l for l, d in links if d in ours],
            "sources": sources}


def page_id(con, url):
    """The id of the page with this address, however it is written, or None."""
    row = con.execute("SELECT id FROM pages WHERE url_key = ?", (urls.url_key(url),)).fetchone()
    return row and row[0]


def versions_of(con, page):
    """The texts of a page (or of the page it is an alias of) that weren't replaced by a better reading, and those its
    citations were read with."""
    return [r[0] for r in con.execute(
        "SELECT t.id FROM page_texts t JOIN pages p ON t.page_id = COALESCE(p.alias_of, p.id) WHERE p.id = ? "
        "AND t.replaced_by IS NULL UNION SELECT l.text_id FROM sources s JOIN source_light l ON l.source_id = s.id "
        "JOIN pages a ON a.id = s.page_id JOIN pages p ON COALESCE(p.alias_of, p.id) = COALESCE(a.alias_of, a.id) "
        "WHERE p.id = ? AND l.text_id IS NOT NULL ORDER BY 1", (page, page))]


def site_of(con, f, page_id):
    """{owner, site_type} of a page's site, as for the latest answer that used it, or None when none that counts did."""
    s = frame(con, "SELECT d.owner, d.domain_brand, d.type_group FROM source_details d JOIN pages p ON p.id = d.page_id "
                   "WHERE p.id = ? OR p.alias_of = ? ORDER BY d.collected_on DESC, d.source_id DESC LIMIT 1",
              (page_id, page_id))
    return {"owner": basis.site_owner(f, s["owner"], s["domain_brand"]).iloc[0], "site_type": s["type_group"].iloc[0]} \
        if len(s) else None


def page(con, f, page_id, text_id=None):
    """A page in detail: page_context() of its current version, or of `text_id` (None if never fetched: the page row only), plus
    its LLM results (answers.outputs()) and facts (None if never fetched): its text's text_id, words and
    question_headings, page_type (as the latest citation read it), and _named()'s."""
    p = con.execute("SELECT * FROM pages WHERE id = ?", (page_id,)).fetchone()
    target = text_id or con.execute("SELECT current_text_id FROM pages WHERE id = ?",
                                    (p["alias_of"] or p["id"],)).fetchone()[0]
    out = {"page": dict(zip(p.keys(), p)), "context": page_context(con, f, target) if target else None}
    facts = con.execute(
        "SELECT text_id, words, question_headings, (SELECT s.page_type FROM source_light s WHERE s.text_id = l.text_id "
        "ORDER BY s.source_id DESC LIMIT 1) AS page_type FROM text_light l WHERE text_id = ?", (target,)).fetchone()
    out["facts"] = facts and {**dict(zip(facts.keys(), facts)), **_named(con, f, [target]).to_dict("records")[0]}
    out["results"] = outputs(con, "page", target) if target else []
    return out
