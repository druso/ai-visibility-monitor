"""Light analyses: cheap, deterministic facts per page, answer and source (no LLM, no fetch), derived from stored
data and rebuildable at any time. Written where the data arrives (page(): after a fetch; answer(): after
extraction) and in full by `python src/rebuild.py light` (after a rule change here: bump VERSION; brand and label
edits are rebuilt by analysis.apply_config()). Definitions: docs/database.md ("Light analyses", "Domain types")."""
import json
from datetime import date, datetime, timezone

from analysis import domains, pages, text
from common.brands import brand_mentions, load_brands
from common.urls import domain as url_domain
from storage import config_tables

VERSION = 3   # bump when a rule changes (here, in pages.py, text.py or domains.py): version() then changes

PAGE_COLS = ("version_id", "page_type", "type_rule", "is_home", "path_depth", *text.FIELDS, "n_brands",
             "first_brand_id", "names_ours", "ours_first", "links_to_ours")
BATCH = 200


def version(con):
    """The rules' version and a hash of what they read (config_tables.matching_hash()): a full rebuild is due
    when this changes."""
    return f"{VERSION}.{config_tables.matching_hash(con)}"


def _in(ids):
    return ",".join("?" * len(ids))


def _upsert(con, table, key, cols, rows):
    """rows: [(key value, {col: value})]."""
    if not rows:
        return
    sets = ", ".join(f"{c} = excluded.{c}" for c in cols)
    con.executemany(f"INSERT INTO {table} ({key}, {', '.join(cols)}) VALUES ({_in([0] * (len(cols) + 1))}) "
                    f"ON CONFLICT ({key}) DO UPDATE SET {sets}", [(k, *(r[c] for c in cols)) for k, r in rows])


class Owners:
    """Whether a domain is one of our own sites, from the labels file and the brands' kinds (cached per run)."""
    def __init__(self, con):
        self.kinds = {r["name"]: r["kind"] for r in con.execute("SELECT name, kind FROM brands")}
        self.labels = domains.load_labels(con)
        self.cache = {}

    def owner(self, domain):
        if domain not in self.cache:
            t, b, _ = domains.classify(domain, self.labels, self.kinds)
            self.cache[domain] = domains.owner(t, self.kinds.get(b))
        return self.cache[domain]


def _brand_order(hits, kinds):
    """n_brands, first_brand_id, names_ours, ours_first from [(brand_id, first_pos)] and {brand_id: kind}."""
    if not hits:
        return {"n_brands": 0, "first_brand_id": None, "names_ours": 0, "ours_first": None}
    first = min(hits, key=lambda h: h[1])[0]
    return {"n_brands": len(hits), "first_brand_id": first,
            "names_ours": int(any(kinds[b] in domains.OWN_KINDS for b, _ in hits)),
            "ours_first": int(kinds[first] in domains.OWN_KINDS)}


# ---- Pages ---------------------------------------------------------------------------------------------------------

def page_facts(con, page_ids=None, owners=None):
    """(Re)write page_facts for these pages, or all. The caller commits. Returns the number of pages."""
    owners = owners or Owners(con)
    kinds = {r["id"]: r["kind"] for r in con.execute("SELECT id, kind FROM brands")}
    brands = load_brands(con)
    ids = list(page_ids) if page_ids is not None else [r[0] for r in con.execute("SELECT id FROM pages ORDER BY id")]
    for i in range(0, len(ids), BATCH):
        chunk = ids[i:i + BATCH]
        rows = con.execute(
            "SELECT p.id, p.url, d.type AS domain_type, t.current_version_id AS version_id FROM pages p "
            "JOIN pages t ON t.id = COALESCE(p.alias_of, p.id) LEFT JOIN domains d ON d.domain = p.domain "
            f"WHERE p.id IN ({_in(chunk)})", chunk).fetchall()
        vids = [r["version_id"] for r in rows if r["version_id"]]
        versions, hits = {}, {}
        if vids:
            versions = {v["id"]: v for v in con.execute(
                "SELECT id, title, meta_types, published, text_md, links FROM page_versions "
                f"WHERE id IN ({_in(vids)})", vids)}
            for m in con.execute(f"SELECT version_id, brand_id, first_pos FROM page_mentions "
                                 f"WHERE version_id IN ({_in(vids)})", vids):
                hits.setdefault(m["version_id"], []).append((m["brand_id"], m["first_pos"]))
        out = []
        for r in rows:
            f = {"version_id": r["version_id"], "is_home": int(pages.is_home(r["url"])),
                 "path_depth": pages.path_depth(r["url"])}
            v = versions.get(r["version_id"])
            if v is None:
                f.update({c: None for c in (*text.FIELDS, "n_brands", "first_brand_id", "names_ours", "ours_first",
                                            "links_to_ours")})
                f["page_type"], f["type_rule"] = pages.page_type(r["url"], r["domain_type"])
            else:
                f.update(text.text_facts(v["text_md"]))
                f.update(_brand_order(hits.get(v["id"], []), kinds))
                links = json.loads(v["links"] or "[]")
                f["links_to_ours"] = sum(owners.owner(url_domain(l["url"])) == "ours" for l in links)
                f["page_type"], f["type_rule"] = pages.page_type(r["url"], r["domain_type"], {
                    "title": v["title"], "meta_types": json.loads(v["meta_types"] or "[]"),
                    "published": v["published"], "words": f["words"],
                    "heading_brands": len(brand_mentions(text.heading_text(v["text_md"]), brands))})
            out.append((r["id"], f))
        _upsert(con, "page_facts", "page_id", PAGE_COLS, out)
    return len(ids)


# ---- Answers -------------------------------------------------------------------------------------------------------

ANSWER_COLS = (*text.FIELDS, "n_brands", "first_brand_id", "names_ours", "ours_first", "n_cited", "n_linked",
               "n_listed", "n_cited_domains", "cited_ours", "cited_competitor", "cited_third_party",
               "cited_unclassified", "cites_ours", "links_ours")


def answer_facts(con, response_ids=None):
    """(Re)write answer_facts for these answers, or all; answers not `done` get no row. The caller commits."""
    kinds = {r["id"]: r["kind"] for r in con.execute("SELECT id, kind FROM brands")}
    if response_ids is None:
        con.execute("DELETE FROM answer_facts")
        ids = [r[0] for r in con.execute("SELECT id FROM responses WHERE status = 'done' ORDER BY id")]
    else:
        ids = list(response_ids)
        if ids:
            con.execute(f"DELETE FROM answer_facts WHERE response_id IN ({_in(ids)})", ids)
    n = 0
    for i in range(0, len(ids), BATCH):
        chunk = ids[i:i + BATCH]
        answers = con.execute(f"SELECT id, answer_md FROM responses WHERE status = 'done' AND id IN ({_in(chunk)})",
                              chunk).fetchall()
        hits, srcs = {}, {}
        for m in con.execute(f"SELECT response_id, brand_id, first_pos FROM mentions "
                             f"WHERE response_id IN ({_in(chunk)})", chunk):
            hits.setdefault(m["response_id"], []).append((m["brand_id"], m["first_pos"]))
        for s in con.execute(
                "SELECT s.response_id, s.role, s.linked, p.domain, COALESCE(d.type, 'unclassified') AS type, b.kind "
                "FROM sources s JOIN pages p ON p.id = s.page_id LEFT JOIN domains d ON d.domain = p.domain "
                f"LEFT JOIN brands b ON b.id = d.brand_id WHERE s.response_id IN ({_in(chunk)})", chunk):
            srcs.setdefault(s["response_id"], []).append(s)
        out = []
        for a in answers:
            f = text.text_facts(a["answer_md"])
            f.update(_brand_order(hits.get(a["id"], []), kinds))
            rows = srcs.get(a["id"], [])
            cited = [s for s in rows if s["role"] == "cited"]
            # Sites (domains) count once per answer, however many of their pages it cites.
            sites = {s["domain"]: (domains.owner(s["type"], s["kind"]), s["type"]) for s in cited}
            owners = [o for o, _ in sites.values()]
            linked = [s for s in cited if s["linked"]]
            f.update({
                "n_cited": len(cited), "n_linked": len(linked),
                "n_listed": sum(s["role"] == "listed" for s in rows),
                "n_cited_domains": len(sites),
                "cited_ours": owners.count("ours"), "cited_competitor": owners.count("competitor"),
                "cited_third_party": owners.count("third_party"),
                "cited_unclassified": sum(t == "unclassified" for _, t in sites.values()),
                "cites_ours": int("ours" in owners),
                "links_ours": int(any(domains.owner(s["type"], s["kind"]) == "ours" for s in linked)),
            })
            out.append((a["id"], f))
        _upsert(con, "answer_facts", "response_id", ANSWER_COLS, out)
        n += len(out)
    return n


# ---- Sources -------------------------------------------------------------------------------------------------------

def _days(run_date, published):
    try:
        d = (date.fromisoformat(run_date[:10]) - date.fromisoformat(published[:10])).days
    except (TypeError, ValueError):
        return None
    return d if d >= 0 else None     # a page version dated after the answer tells nothing about its age then


def source_facts(con, response_ids=None, page_ids=None):
    """(Re)write source_facts for the sources of these answers, of these pages, or all. The caller commits."""
    where, args = "", []
    if response_ids is not None:
        args = list(response_ids)
        where = f"WHERE s.response_id IN ({_in(args)})"
    elif page_ids is not None:
        args = list(page_ids)
        where = f"WHERE s.page_id IN ({_in(args)})"
    if (response_ids is not None or page_ids is not None) and not args:
        return 0
    rows = con.execute(
        "SELECT s.id, s.response_id, r.engine, u.run_date, p.url_key, v.published FROM sources s "
        "JOIN responses r ON r.id = s.response_id JOIN runs u ON u.id = r.run_id JOIN pages p ON p.id = s.page_id "
        "JOIN pages t ON t.id = COALESCE(p.alias_of, p.id) LEFT JOIN page_versions v ON v.id = t.current_version_id "
        f"{where}", args).fetchall()
    aio = sorted({r["response_id"] for r in rows if r["engine"] == "google_ai_overview"})
    ranks = {}
    for i in range(0, len(aio), BATCH):
        chunk = aio[i:i + BATCH]
        for o in con.execute(f"SELECT response_id, url_key, MIN(rank) AS rank FROM organic_results "
                             f"WHERE response_id IN ({_in(chunk)}) GROUP BY response_id, url_key", chunk):
            ranks[(o["response_id"], o["url_key"])] = o["rank"]
    out = [(r["id"], {"age_days": _days(r["run_date"], r["published"]),
                      "organic_rank": ranks.get((r["response_id"], r["url_key"]))}) for r in rows]
    for i in range(0, len(out), 1000):
        _upsert(con, "source_facts", "source_id", ("age_days", "organic_rank"), out[i:i + 1000])
    return len(out)


# ---- Where the data arrives, and in full ---------------------------------------------------------------------------

def page(con, page_id):
    """After a fetch stored a page: its domain row, its facts and those of the pages that are aliases of it, and
    the source facts of their sources (the page's dates may have changed)."""
    ids = [page_id] + [r[0] for r in con.execute("SELECT id FROM pages WHERE alias_of = ?", (page_id,))]
    domains.sync(con, [r[0] for r in con.execute(f"SELECT domain FROM pages WHERE id IN ({_in(ids)})", ids)])
    page_facts(con, ids)
    source_facts(con, page_ids=ids)


def answer(con, response_id):
    """After an answer was extracted (and its mentions matched): the domains of its pages, organic results, offers, ads
    and places, facts for its pages that have none yet, its answer facts and its source facts. The caller commits."""
    page_ids = [r[0] for r in con.execute("SELECT DISTINCT page_id FROM sources WHERE response_id = ?", (response_id,))]
    domains.sync(con, [r[0] for r in con.execute(
        "SELECT p.domain FROM sources s JOIN pages p ON p.id = s.page_id WHERE s.response_id = ? "
        "UNION SELECT domain FROM organic_results WHERE response_id = ? "
        "UNION SELECT o.domain FROM offers o JOIN products p ON p.id = o.product_id WHERE p.response_id = ? "
        "UNION SELECT domain FROM ads WHERE response_id = ? UNION SELECT domain FROM places WHERE response_id = ?",
        (response_id,) * 5)])
    if page_ids:
        have = {r[0] for r in con.execute(f"SELECT page_id FROM page_facts WHERE page_id IN ({_in(page_ids)})",
                                          page_ids)}
        page_facts(con, [p for p in page_ids if p not in have])
    answer_facts(con, [response_id])
    source_facts(con, response_ids=[response_id])


def rebuild(con):
    """Every light analysis, from scratch, and the version it was built with. Commits. Returns counts."""
    counts = {"domains": domains.sync(con)}
    counts["pages"] = page_facts(con)
    counts["answers"] = answer_facts(con)
    con.execute("DELETE FROM source_facts")
    counts["sources"] = source_facts(con)
    con.execute("INSERT INTO scheduler_state (task, last_started, version) VALUES ('light', ?, ?) "
                "ON CONFLICT (task) DO UPDATE SET last_started = excluded.last_started, version = excluded.version",
                (datetime.now(timezone.utc).isoformat(timespec="seconds"), version(con)))
    con.commit()
    return counts
