"""Reads for the dashboard (one module per page area; this one holds the shared helpers): pure SQL to pandas, no
Streamlit, so notebooks and the MCP server can use them. Each function takes a connection: views open one per
call (Streamlit reruns on other threads)."""
import json
from collections import defaultdict

import pandas as pd

from common import urls
from storage import config_tables


def frame(con, sql, params=()):
    """A query's result as a DataFrame (SQLite or Postgres, through db's connection)."""
    cur = con.execute(sql, params)
    return pd.DataFrame([tuple(r) for r in cur.fetchall()], columns=[c[0] for c in cur.description])


def page_context(con, version_id):
    """A page version with everything that explains why it was scraped: the page, its versions, brands found,
    links to our sites (config_tables.our_domains), and every source row of it or of its aliases (answer, prompt,
    engine, date, source type, first URL as given, quotes). For each, `version_id` is the version that applies (the
    last fetched on or before the run's date, else the first after, flagged `fetched_after_answer`). Each page quote
    has `found` (on this version) and `found_at_answer` (on the version that applied), from quote_checks; None = not
    checked yet."""
    v = con.execute("SELECT * FROM page_versions WHERE id = ?", (version_id,)).fetchone()
    page = con.execute("SELECT * FROM pages WHERE id = ?", (v["page_id"],)).fetchone()
    versions = con.execute("SELECT id, fetched_at, content_hash, word_count FROM page_versions WHERE page_id = ? "
                           "ORDER BY fetched_at", (page["id"],)).fetchall()
    ids = [page["id"]] + [r["id"] for r in con.execute("SELECT id FROM pages WHERE alias_of = ?", (page["id"],))]
    rows = con.execute(
        "SELECT s.id, s.response_id, s.source_type, s.rank, su.url, r.engine, u.run_date, u.provider, "
        "p.number AS prompt_number, p.text AS prompt, p.branded "
        "FROM sources s JOIN source_urls su ON su.source_id = s.id AND su.position = 1 "
        "JOIN responses r ON r.id = s.response_id JOIN runs u ON u.id = r.run_id "
        f"JOIN prompts p ON p.id = r.prompt_id WHERE s.page_id IN ({','.join('?' * len(ids))}) "
        "ORDER BY u.run_date, r.engine", ids).fetchall()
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
            **{k: c[k] for k in ("id", "response_id", "source_type", "rank", "engine", "run_date", "provider",
                                 "prompt_number", "prompt", "branded", "url")},
            "version_id": applies["id"], "fetched_after_answer": not before,
            "page_quotes": [{"id": q["id"], "quote": q["text"], "found": checks.get((q["id"], version_id)),
                             "found_at_answer": checks.get((q["id"], applies["id"]))}
                            for q in quotes[c["id"]] if q["kind"] == "page"],
            "answer_quotes": [q["text"] for q in quotes[c["id"]] if q["kind"] == "answer"]})
    links = json.loads(v["links"] or "[]")
    ours = config_tables.our_domains(con)
    return {"page": dict(page), "version": {k: v[k] for k in v.keys() if k != "html_gz"},
            "versions": [dict(x) for x in versions],
            "brands": [dict(r) for r in con.execute(
                "SELECT b.name, b.kind, m.first_pos, m.mention_count, m.snippet FROM page_mentions m "
                "JOIN brands b ON b.id = m.brand_id WHERE m.version_id = ? ORDER BY m.first_pos", (version_id,))],
            "links_to_us": [l for l in links if config_tables.is_ours(urls.domain(l["url"]), ours)],
            "sources": sources}
