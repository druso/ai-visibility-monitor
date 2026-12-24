"""Extraction: a raw reply -> the answer text, its sources (one per page), their URL variants and quotes, Google organic
results, products with their offers, ads, places and search queries, stored: what extraction/model.py holds, whoever the
provider. Runs once when an answer arrives, and again only when a parser changes (extractor versions,
extraction/__init__.py): rows are then updated in place on their natural key, so their ids, which the analyses point at,
survive. `pages` is only added to, except by remap_pages() after url_key()'s rules change. Writes only extracted tables
and pages (source_redirects: only new rows).
"""
import gzip
import hashlib
import json
import traceback
from collections import Counter
from dataclasses import asdict, replace

from common.urls import clean_url, domain, url_key
from extraction import declared, extractor_version, parsers
from extraction.model import CITED, LISTED
from extraction.parsers import common, google
from storage import db


STRONGEST = (CITED, LISTED, None)   # the role of a page the reply uses in several ways


def _any(values):
    """1 or 0 as any of them says; None when none does."""
    told = [v for v in values if v is not None]
    return int(any(told)) if told else None


def by_page(sources):
    """The sources merged per page (url_key): its strongest role, marked and linked if any of them is, every distinct
    URL as given, the first non-empty title, name and description; every distinct page and answer quote. Ranked within
    each role in order of first appearance, pages that are only linked after the others."""
    pages = {}
    for x in sources:
        pages.setdefault(url_key(x.url), []).append(x)
    out = []
    for key, uses in pages.items():
        role = next(r for r in STRONGEST if any(x.role == r for x in uses))
        p = {"url_key": key, "role": role,
             "marked": _any(x.marked for x in uses), "linked": _any(x.linked for x in uses),
             "urls": list(dict.fromkeys(x.url for x in uses))}
        for f in ("title", "source_name", "description"):
            p[f] = next((v for x in uses if (v := getattr(x, f))), "")
        for f in ("page_quotes", "answer_quotes"):
            p[f] = list(dict.fromkeys(q for x in uses for q in getattr(x, f)))
        out.append(p)
    ranked = []
    for role in STRONGEST:
        ps = sorted((p for p in out if p["role"] == role), key=lambda p: p["marked"] == 0 and p["linked"] == 1)
        ranked += [{**p, "rank": i} for i, p in enumerate(ps, 1)]
    return ranked


def extraction(answer):
    """What extract() stores for one answer, and a hash of it: the same hash means nothing to rewrite."""
    out = {**asdict(answer), "has_answer": answer.has_answer, "sources": by_page(answer.sources)}
    blob = json.dumps(out, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return out, hashlib.sha1(blob.encode()).hexdigest()[:16]


def _in(ids):
    return ",".join("?" * len(ids))


def _sync(con, table, parent_col, parent_id, key_cols, rows, update_cols):
    """Upsert rows (dicts) on their natural key under one parent, then delete that parent's rows not written.
    Returns (ids written, number added, number removed)."""
    before = {r[0] for r in con.execute(f"SELECT id FROM {table} WHERE {parent_col} = ?", (parent_id,))}
    ids = []
    for r in rows:
        cols = [parent_col, *r]
        sets = ", ".join(f"{c} = excluded.{c}" for c in update_cols)
        ids.append(con.execute(
            f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({_in(cols)}) "
            f"ON CONFLICT ({parent_col}, {', '.join(key_cols)}) DO UPDATE SET {sets} RETURNING id",
            [parent_id, *r.values()]).fetchone()[0])
    gone = before - set(ids)
    if gone:
        con.execute(f"DELETE FROM {table} WHERE id IN ({_in(gone)})", list(gone))
    return ids, len(set(ids) - before), len(gone)


def _site(url):
    """(url_key, domain) of an offer's, an ad's or a place's page, to compare with the pages answers use; it becomes no
    page itself. Both None without a URL, for one that can't be read and for Google's own links (its product viewer)."""
    if not url or not url.startswith("http") or not common.readable(url) or domain(url) == "google.com":
        return None, None
    return url_key(url), domain(url)


def _sync_cards(con, table, parent_col, parent_id, cards, url=None):
    """_sync() for objects whose fields are their table's columns: numbered in the reply's order, within their placement
    if they have one. url: the field that url_key and domain are of; the site an ad shows, if any, comes before its
    link's domain. Returns the ids."""
    seen, rows = Counter(), []
    for card in cards:
        seen[card.get("placement")] += 1
        row = {**card, "position": seen[card.get("placement")]}
        if url:
            shown = row.pop("site", None)
            row["url_key"], row["domain"] = _site(card[url])
            row["domain"] = shown or row["domain"]
        rows.append(row)
    keys = [k for k in ("placement", "position") if rows and k in rows[0]]
    fields = [c for c in (rows[0] if rows else ()) if c not in keys]
    return _sync(con, table, parent_col, parent_id, keys, rows, fields)[0]


def is_page(url):
    """The URL can be a source's page: readable, http(s), not Google's own."""
    return bool(url) and not google.is_redirect(url) and bool(common.usable([common.source(url, common.UNKNOWN)]))


def _follow_redirects(con, response_id, answer):
    """The answer with Google's redirects swapped for the pages they lead to, as far as they are resolved.
    New ones are recorded as pending: collection/redirects.py looks them up, then the answer is extracted again."""
    redirects = dict.fromkeys(x.url for x in answer.sources if google.is_redirect(x.url))
    if not redirects:
        return answer
    con.executemany("INSERT INTO source_redirects (response_id, url) VALUES (?,?) ON CONFLICT (response_id, url) "
                    "DO NOTHING", [(response_id, u) for u in redirects])
    targets = dict(con.execute("SELECT url, target FROM source_redirects WHERE response_id = ? "
                               "AND status = 'resolved'", (response_id,)).fetchall())
    return replace(answer, sources=google.follow(answer.sources, targets))


def extract(con, response_id, engine, provider, raw):
    """Extract one answer from its raw reply and store it: answer text, sources (one per page), their URLs and
    quotes, organic results, products and offers, ads, places, search queries, what the reply couldn't tell, and any new
    page. Rows are updated in place on their natural key, so their ids survive a re-extraction; only rows the parser no
    longer produces are deleted (with what hangs off them). If the output's hash is unchanged nothing is rewritten. The
    caller commits. Returns {"result": "unchanged" | "changed", "new_text": whether answer_md changed, "added",
    "removed"} (sources)."""
    ext, h = extraction(_follow_redirects(con, response_id, parsers.parse(provider, engine, raw)))
    version = extractor_version(provider, engine)
    status = "done" if ext["has_answer"] else "no_answer"
    # status: only between done and no_answer (collection sets the others).
    set_status = "status = CASE WHEN status IN ('done', 'no_answer') THEN ? ELSE status END"
    before = con.execute("SELECT extracted_hash, answer_md FROM responses WHERE id = ?", (response_id,)).fetchone()
    if before["extracted_hash"] == h:
        con.execute(f"UPDATE responses SET extractor_version = ?, {set_status} WHERE id = ?",
                    (version, status, response_id))
        return {"result": "unchanged", "new_text": False, "added": 0, "removed": 0}
    con.execute(f"UPDATE responses SET answer_md = ?, answer_text = ?, model = ?, not_told = ?, "
                f"extracted_hash = ?, extractor_version = ?, {set_status} WHERE id = ?",
                (ext["answer_md"], ext["answer_text"], ext["model"], json.dumps(ext["not_told"]), h, version, status,
                 response_id))
    if not isinstance(con, db.PgConnection):   # On Postgres the search index follows responses.answer_md.
        con.execute("DELETE FROM answers_fts WHERE response_id = ?", (response_id,))
        if ext["answer_md"]:
            con.execute("INSERT INTO answers_fts (answer_md, response_id) VALUES (?,?)", (ext["answer_md"], response_id))

    used = ext["sources"]
    page_ids = {}
    if used:
        # pages are durable (the scraper's state hangs off them): only new ones are added, and first_seen can only
        # move earlier.
        run_date = con.execute("SELECT u.run_date FROM responses r JOIN runs u ON u.id = r.run_id WHERE r.id = ?",
                               (response_id,)).fetchone()[0]
        con.executemany(
            "INSERT INTO pages (url_key, url, domain, first_seen) VALUES (?,?,?,?) ON CONFLICT (url_key) DO UPDATE "
            "SET first_seen = excluded.first_seen WHERE excluded.first_seen < pages.first_seen",
            [(p["url_key"], clean_url(p["urls"][0]), domain(p["urls"][0]), run_date) for p in used])
        keys = list({p["url_key"] for p in used})
        page_ids = dict(con.execute(f"SELECT url_key, id FROM pages WHERE url_key IN ({_in(keys)})", keys).fetchall())
    source_ids, added, removed = _sync(
        con, "sources", "response_id", response_id, ["page_id"],
        [{"page_id": page_ids[p["url_key"]], "role": p["role"], "marked": p["marked"], "linked": p["linked"],
          "rank": p["rank"], "title": p["title"], "source_name": p["source_name"] or None,
          "description": p["description"] or None} for p in used],
        ["role", "marked", "linked", "rank", "title", "source_name", "description"])
    for sid, p in zip(source_ids, used):
        _sync(con, "source_urls", "source_id", sid, ["url"],
              [{"url": u, "position": i} for i, u in enumerate(p["urls"], 1)], ["position"])
        _sync(con, "quotes", "source_id", sid, ["kind", "text"],
              [{"kind": kind, "text": q, "position": i} for kind, field in (("page", "page_quotes"),
                                                                           ("answer", "answer_quotes"))
               for i, q in enumerate(p[field], 1)], ["position"])
    _sync(con, "organic_results", "response_id", response_id, ["rank"],
          [{"rank": i, "url": o["url"], "url_key": url_key(o["url"]), "domain": o["domain"], "title": o["title"]}
           for i, o in enumerate(ext["organic"], 1)], ["url", "url_key", "domain", "title"])
    product_ids = _sync_cards(con, "products", "response_id", response_id,
                              [{k: v for k, v in p.items() if k != "offers"} for p in ext["products"]])
    for pid, p in zip(product_ids, ext["products"]):
        _sync_cards(con, "offers", "product_id", pid, p["offers"], url="url")
    _sync_cards(con, "ads", "response_id", response_id, ext["ads"], url="url")
    _sync_cards(con, "places", "response_id", response_id, ext["places"], url="website")
    _sync_cards(con, "search_queries", "response_id", response_id, [{"text": q} for q in ext["search_queries"]])
    return {"result": "changed", "new_text": (before["answer_md"] or "") != ext["answer_md"], "added": added,
            "removed": removed}


def raw_reply(con, response_id):
    return json.loads(gzip.decompress(con.execute("SELECT raw_json FROM responses WHERE id = ?",
                                                  (response_id,)).fetchone()[0]))


def write_coverage(con):
    """The coverage table as the parsers declare it. The caller commits."""
    con.execute("DELETE FROM coverage")
    con.executemany("INSERT INTO coverage (provider, engine, object, since) VALUES (?,?,?,?)", declared())


def extract_all(con, force=False, dry_run=False):
    """Re-extract the answers written by an older extractor version (every answer with force), and write what the
    parsers declare (write_coverage()): every rebuild, restore and replay comes through here. dry_run rolls
    everything back: it shows what a parser change would change, and how many analysed answers it would send back
    to the LLM analysis. Returns the counts."""
    rows = con.execute("SELECT r.id, r.engine, u.provider, r.extractor_version, r.status, r.error FROM responses r "
                       "JOIN runs u ON u.id = r.run_id WHERE r.raw_json IS NOT NULL ORDER BY r.id").fetchall()
    todo = [r for r in rows if force or r["extractor_version"] != extractor_version(r["provider"], r["engine"])]
    analysed = {r[0] for r in con.execute("SELECT DISTINCT response_id FROM analysis_results "
                                         "WHERE response_id IS NOT NULL")}
    counts = Counter()
    write_coverage(con)
    for i, r in enumerate(todo, 1):
        # One answer that fails (a parser bug) is marked and skipped: the others are still re-extracted.
        try:
            with db.savepoint(con):
                if r["status"] == "failed" and (r["error"] or "").startswith(PARSE_ERROR):
                    # It failed to parse before: extract() settles done or no_answer from here.
                    con.execute("UPDATE responses SET status = 'done', error = NULL WHERE id = ?", (r["id"],))
                res = extract(con, r["id"], r["engine"], r["provider"], raw_reply(con, r["id"]))
        except Exception as e:
            traceback.print_exc()
            print(f"Response {r['id']}: parse failed ({type(e).__name__}).")
            counts["failed"] += 1
            con.execute("UPDATE responses SET status = 'failed', error = ? WHERE id = ?", (parse_error(e), r["id"]))
            continue
        counts[res["result"]] += 1
        counts["sources added"] += res["added"]
        counts["sources removed"] += res["removed"]
        if res["new_text"] and r["id"] in analysed:
            counts["analysed answers to analyse again"] += 1
        if not dry_run and i % 200 == 0:
            con.commit()
    con.rollback() if dry_run else con.commit()
    return counts


def remap_pages(con):
    """Bring pages.url_key (and pages.url, and the url_key of the tables that point at no page) to url_key()'s current
    rules, before re-extraction: a page whose key changes takes the new key in place; if a page already has it, the two
    are one page: the one with a fetched version keeps or takes the new key, the other becomes its alias (as a redirect
    would). Ids stay, so versions, analyses and sources keep pointing at them; nothing is fetched again. Idempotent.
    docs/database.md, "Tables", after `pages`. Returns counts."""
    pages = {r["id"]: dict(r) for r in con.execute(
        "SELECT id, url_key, url, first_seen, current_version_id, alias_of FROM pages ORDER BY id")}
    by_key = {p["url_key"]: p for p in pages.values()}
    counts = Counter()
    for page in list(pages.values()):
        url = clean_url(page["url"])
        if url != page["url"]:
            con.execute("UPDATE pages SET url = ? WHERE id = ?", (url, page["id"]))
            page["url"] = url
        new = url_key(page["url_key"])
        if new == page["url_key"]:
            continue
        other = by_key.get(new)
        if other is None:
            con.execute("UPDATE pages SET url_key = ? WHERE id = ?", (new, page["id"]))
            del by_key[page["url_key"]]
            page["url_key"] = new
            by_key[new] = page
            counts["pages re-keyed"] += 1
            continue
        if page["alias_of"] and page["alias_of"] == (other["alias_of"] or other["id"]):
            continue   # merged already (an earlier run, or the other side of a swap)
        keep, drop = other, page
        if (page["current_version_id"] and not other["current_version_id"]) or other["alias_of"] == page["id"]:
            # The fetched page (or the one the other already redirects to) takes the new key; the other one takes
            # its old key, and becomes the alias.
            old = page["url_key"]
            con.execute("UPDATE pages SET url_key = ? WHERE id = ?", (f"remap:{other['id']}", other["id"]))
            con.execute("UPDATE pages SET url_key = ? WHERE id = ?", (new, page["id"]))
            con.execute("UPDATE pages SET url_key = ? WHERE id = ?", (old, other["id"]))
            page["url_key"], other["url_key"] = new, old
            by_key[new], by_key[old] = page, other
            keep, drop = page, other
        target = keep["alias_of"] or keep["id"]
        con.execute("UPDATE pages SET status = 'alias', alias_of = ?, next_fetch = NULL WHERE id = ?",
                    (target, drop["id"]))
        con.execute("UPDATE pages SET alias_of = ? WHERE alias_of = ?", (target, drop["id"]))
        con.execute("UPDATE pages SET first_seen = ? WHERE id = ? AND first_seen > ?",
                    (drop["first_seen"], keep["id"], drop["first_seen"]))
        for p in pages.values():
            if p["alias_of"] == drop["id"]:
                p["alias_of"] = target
        drop["alias_of"] = target
        counts["pages merged"] += 1
    for table, url in (("organic_results", "url"), ("offers", "url"), ("ads", "url"), ("places", "website")):
        for r in con.execute(f"SELECT id, {url} AS url, url_key FROM {table} WHERE url_key IS NOT NULL").fetchall():
            key = url_key(r["url"])
            if key != r["url_key"]:
                con.execute(f"UPDATE {table} SET url_key = ? WHERE id = ?", (key, r["id"]))
                counts[f"{table} re-keyed"] += 1
    return counts


PARSE_ERROR = "parse: "   # starts responses.error when a stored reply couldn't be extracted


def parse_error(e):
    return f"{PARSE_ERROR}{type(e).__name__}: {e}"[:2000]
