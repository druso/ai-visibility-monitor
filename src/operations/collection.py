"""How one collection went, for whoever checks a first one or one after a provider changed its replies: what came back per
engine, the questions without an answer, the brands named, what the answers cite, and the state of the cited pages.
side_by_side() sets one against another. Only counts: one collection gives no rates to read as findings. No Streamlit."""
from collections import Counter

import config
from figures import basis, frame
from storage import health, schedule

SHORT = 200   # characters: an answer under it is worth opening (a refusal, an answer cut off)
KEYS = {"engines": ("engine",), "brands": ("brand", "kind"), "cited": ("owner", "site_type"), "page_types": ("page_type",),
        "pages": ("status", "reason"), "without_an_answer": ("prompt_id", "engine")}   # what each row of a table is about


def pick(con, collection_id=None):
    """A collection's row, or the one that ended last (none ended: the one started last); None when there is none."""
    if collection_id is None:
        return con.execute("SELECT * FROM collections ORDER BY CASE WHEN ended_at IS NULL THEN 1 ELSE 0 END, due_at DESC, "
                           "id DESC LIMIT 1").fetchone()
    return con.execute("SELECT * FROM collections WHERE id = ?", (collection_id,)).fetchone()


def report(con, f, row):
    """{'collection': what it is, 'asked', 'received', and the tables of KEYS as lists of dicts} of a pick()ed collection.
    f: whose view it is, which says which prompts name us."""
    asked = frame(con, f"SELECT q.*, r.received_at, LENGTH(a.answer_md) AS length FROM ({health.QUESTIONS}) q "
                       "JOIN replies r ON r.id = q.reply_id LEFT JOIN answers a ON a.id = q.answer_id "
                       "WHERE q.collection_id = ?", (row["id"],))
    return {"collection": {"id": row["id"], "of": schedule.minute(row["due_at"]), "provider": row["provider"],
                           "kind": row["kind"], "started_at": row["started_at"], "ended_at": row["ended_at"]},
            "asked": len(asked), "received": int(asked["received_at"].notna().sum()),
            "engines": _engines(con, row["id"], asked), "brands": _brands(con, f, row["id"]), **_cited(con, row["id"]),
            "pages": _pages(con, row["id"]),
            "without_an_answer": [
                {"prompt_id": int(r["prompt_id"]), "engine": r["engine"], "outcome": r["outcome"], "error": r["error"]}
                for r in asked[asked["outcome"] != "answered"].sort_values(["prompt_id", "engine"]).to_dict("records")]}


def _engines(con, id_, asked):
    """Per engine, what became of its questions, and its sources against what it usually has (storage/health.py: ended
    collections only)."""
    sources = {r["engine"]: r for r in health.history(con) if r["collection_id"] == id_}
    out = []
    for engine, g in asked.groupby("engine"):
        n, s = Counter(g["outcome"]), sources.get(engine)
        out.append({"engine": engine, "asked": len(g), **{k: n[k] for k in ("answered", "no_answer", "unreadable", "failed")},
                    "still_open": len(g) - sum(n[k] for k in ("answered", "no_answer", "unreadable", "failed")),
                    "short_answers": int((g[g["outcome"] == "answered"]["length"].fillna(0) < SHORT).sum()),
                    **({"citing_a_source": s["share"], "sources_per_answer": s["per_answer"], "sources": s["state"],
                        "unusually_low": s["low"] or None} if s else {})})
    return out


def _brands(con, f, id_):
    """Per brand, the answers naming it, to prompts that name us and to the others."""
    names_us, params = basis.branded_sql(f)
    df = frame(con, f"SELECT b.name AS brand, m.kind, x.branded, COUNT(*) AS n FROM (SELECT a.answer_id, {names_us} AS branded "
                    "FROM current_answers a WHERE a.collection_id = ? AND a.has_answer = 1) x "
                    "JOIN mentions m ON m.answer_id = x.answer_id JOIN brands b ON b.id = m.brand_id "
                    "GROUP BY b.name, m.kind, x.branded", [*params, id_])
    out = {}
    for r in df.to_dict("records"):
        row = out.setdefault(r["brand"], {"brand": r["brand"], "kind": r["kind"], "non_branded": 0, "branded": 0})
        row["branded" if r["branded"] else "non_branded"] = int(r["n"])
    return sorted(out.values(), key=lambda r: (-r["non_branded"], -r["branded"], r["brand"]))


def _cited(con, id_):
    """The citations by whose site it is and its type, and by type of page; the share on sites without a label."""
    df = frame(con, "SELECT d.owner, d.domain_type AS site_type, d.page_type FROM source_details d "
                    "JOIN current_answers a ON a.answer_id = d.answer_id WHERE a.collection_id = ? AND d.role = 'cited'", (id_,))
    df = df.fillna(config.UNCLASSIFIED)
    count = lambda *by: [{**dict(zip(by, k)), "citations": n} for k, n in Counter(   # noqa: E731
        df[list(by)].itertuples(index=False, name=None)).most_common()]
    return {"citations": len(df), "share_without_a_label": float((df["site_type"] == config.UNCLASSIFIED).mean()) if len(df)
            else None, "cited": count("owner", "site_type"), "page_types": count("page_type")}


def _pages(con, id_):
    """The pages its answers cite by state, with the reason for those that couldn't be read and, of those read, the ones
    under the words a page needs (config.SCRAPER["min_words"])."""
    rows = con.execute(
        "SELECT DISTINCT t.id, t.status, t.last_error, v.word_count FROM sources s JOIN current_answers a "
        "ON a.answer_id = s.answer_id JOIN pages p ON p.id = s.page_id JOIN pages t ON t.id = COALESCE(p.alias_of, p.id) "
        "LEFT JOIN page_texts v ON v.id = t.current_text_id WHERE a.collection_id = ? AND s.role = 'cited'", (id_,)).fetchall()

    def state(r):
        if r["status"] == "ok":
            thin = (r["word_count"] or 0) < config.SCRAPER["min_words"]
            return "read", f"under {config.SCRAPER['min_words']} words" if thin else None
        return r["status"] or "not fetched yet", (r["last_error"] or "")[:100] or None
    return [{"status": s, "reason": why, "pages": n} for (s, why), n in Counter(map(state, rows)).most_common()]


def side_by_side(report_, other):
    """The report with, in each row of its tables, the same row of the other collection under `other`; a row that only the
    other has comes last."""
    out = {**report_, "other": {k: v for k, v in other.items() if k not in KEYS}}
    for table, keys in KEYS.items():
        there = {tuple(r[k] for k in keys): {x: v for x, v in r.items() if x not in keys} for r in other[table]}
        rows = [{**r, "other": there.pop(tuple(r[k] for k in keys), None) or "none"} for r in report_[table]]
        out[table] = rows + [{**dict(zip(keys, k)), "other": r} for k, r in there.items()]
    return out
