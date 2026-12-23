"""Extraction: a raw reply -> the answer text, its sources (one per page and source type), their URL variants and
quotes, and Google organic results, stored. Runs once when an answer arrives, and again only when a parser changes
(extractor versions, extraction/__init__.py): rows are then updated in place on their natural key, so their ids,
which the analyses point at, survive. `pages` is only added to, except by remap_pages() after url_key()'s rules
change. Writes only extracted tables and pages (source_redirects: only new rows).
"""
import gzip
import hashlib
import json
import traceback
from collections import Counter

from common.urls import clean_url, domain, url_key
from extraction import extractor_version, parsers
from extraction.parsers import common
from storage import db


def by_page(sources):
    """Merge one list's sources per page (url_key), in order of first appearance: every distinct URL as cited, the
    first non-empty title, name and description; every distinct page and answer quote."""
    pages = {}
    for x in sources:
        p = pages.setdefault(url_key(x["url"]), {"url_key": url_key(x["url"]), "urls": [], "title": "",
                                                 "source_name": "", "description": "", "page_quotes": [],
                                                 "answer_quotes": []})
        if x["url"] not in p["urls"]:
            p["urls"].append(x["url"])
        for f in ("title", "source_name", "description"):
            p[f] = p[f] or x[f]
        for f in ("page_quotes", "answer_quotes"):
            p[f] += [q for q in x[f] if q not in p[f]]
    return list(pages.values())


def extraction(norm):
    """What extract() stores for one answer, and a hash of it: the same hash means nothing to rewrite."""
    out = {k: norm[k] for k in ("answer_md", "answer_text", "model", "has_answer", "organic")}
    out["sources"] = {t: by_page(norm[t]) for t in common.SOURCE_TYPES}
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


def is_page(url):
    """The URL can be a source's page: readable, http(s), not Google's own."""
    return bool(url) and not common.is_redirect(url) and bool(common.usable([common.source(url)]))


def _follow_redirects(con, response_id, norm):
    """The parser's output with Google's redirects swapped for the pages they lead to, as far as they are resolved.
    New ones are recorded as pending: collection/redirects.py looks them up, then the answer is extracted again."""
    redirects = dict.fromkeys(x["url"] for t in common.SOURCE_TYPES for x in norm[t] if common.is_redirect(x["url"]))
    if not redirects:
        return norm
    con.executemany("INSERT INTO source_redirects (response_id, url) VALUES (?,?) ON CONFLICT (response_id, url) "
                    "DO NOTHING", [(response_id, u) for u in redirects])
    targets = dict(con.execute("SELECT url, target FROM source_redirects WHERE response_id = ? "
                               "AND status = 'resolved'", (response_id,)).fetchall())
    return {**norm, **{t: common.follow(norm[t], targets) for t in common.SOURCE_TYPES}}


def extract(con, response_id, engine, provider, raw):
    """Extract one answer from its raw reply and store it: answer text, sources (one per page and source type),
    their URLs and quotes, organic results, and any new page. Rows are updated in place on their natural key, so
    their ids survive a re-extraction; only rows the parser no longer produces are deleted (with what hangs off
    them). If the output's hash is unchanged nothing is rewritten. The caller commits.
    Returns {"result": "unchanged" | "changed", "added", "removed"} (sources)."""
    norm = _follow_redirects(con, response_id, parsers.parse(provider, engine, raw))
    ext, h = extraction(norm)
    version = extractor_version(provider, engine)
    status = "done" if ext["has_answer"] else "no_answer"
    # status: only between done and no_answer (collection sets the others).
    set_status = "status = CASE WHEN status IN ('done', 'no_answer') THEN ? ELSE status END"
    if con.execute("SELECT extracted_hash FROM responses WHERE id = ?", (response_id,)).fetchone()[0] == h:
        con.execute(f"UPDATE responses SET extractor_version = ?, {set_status} WHERE id = ?",
                    (version, status, response_id))
        return {"result": "unchanged", "added": 0, "removed": 0}
    con.execute(f"UPDATE responses SET answer_md = ?, answer_text = ?, model = ?, extracted_hash = ?, "
                f"extractor_version = ?, {set_status} WHERE id = ?",
                (ext["answer_md"], ext["answer_text"], ext["model"], h, version, status, response_id))
    if not isinstance(con, db.PgConnection):   # On Postgres the search index follows responses.answer_md.
        con.execute("DELETE FROM answers_fts WHERE response_id = ?", (response_id,))
        if ext["answer_md"]:
            con.execute("INSERT INTO answers_fts (answer_md, response_id) VALUES (?,?)", (ext["answer_md"], response_id))

    used = [(t, rank, p) for t, ps in ext["sources"].items() for rank, p in enumerate(ps, 1)]
    page_ids = {}
    if used:
        # pages are durable (the scraper's state hangs off them): only new ones are added, and first_seen can only
        # move earlier.
        run_date = con.execute("SELECT u.run_date FROM responses r JOIN runs u ON u.id = r.run_id WHERE r.id = ?",
                               (response_id,)).fetchone()[0]
        con.executemany(
            "INSERT INTO pages (url_key, url, domain, first_seen) VALUES (?,?,?,?) ON CONFLICT (url_key) DO UPDATE "
            "SET first_seen = excluded.first_seen WHERE excluded.first_seen < pages.first_seen",
            [(p["url_key"], clean_url(p["urls"][0]), domain(p["urls"][0]), run_date) for _, _, p in used])
        keys = list({p["url_key"] for _, _, p in used})
        page_ids = dict(con.execute(f"SELECT url_key, id FROM pages WHERE url_key IN ({_in(keys)})", keys).fetchall())
    source_ids, added, removed = _sync(
        con, "sources", "response_id", response_id, ["source_type", "page_id"],
        [{"source_type": t, "page_id": page_ids[p["url_key"]], "rank": rank, "title": p["title"],
          "source_name": p["source_name"] or None, "description": p["description"] or None} for t, rank, p in used],
        ["rank", "title", "source_name", "description"])
    for sid, (_, _, p) in zip(source_ids, used):
        _sync(con, "source_urls", "source_id", sid, ["url"],
              [{"url": u, "position": i} for i, u in enumerate(p["urls"], 1)], ["position"])
        _sync(con, "quotes", "source_id", sid, ["kind", "text"],
              [{"kind": kind, "text": q, "position": i} for kind, field in (("page", "page_quotes"),
                                                                           ("answer", "answer_quotes"))
               for i, q in enumerate(p[field], 1)], ["position"])
    _sync(con, "organic_results", "response_id", response_id, ["rank"],
          [{"rank": i, "url": o["url"], "url_key": url_key(o["url"]), "domain": o["domain"], "title": o["title"]}
           for i, o in enumerate(ext["organic"], 1)], ["url", "url_key", "domain", "title"])
    return {"result": "changed", "added": added, "removed": removed}


def raw_reply(con, response_id):
    return json.loads(gzip.decompress(con.execute("SELECT raw_json FROM responses WHERE id = ?",
                                                  (response_id,)).fetchone()[0]))


def extract_all(con, force=False, dry_run=False):
    """Re-extract the answers written by an older extractor version (every answer with force). dry_run rolls
    everything back: it shows what a parser change would change, and how many analysed answers it would send back
    to the LLM analysis. Returns the counts."""
    rows = con.execute("SELECT r.id, r.engine, u.provider, r.extractor_version, r.status, r.error FROM responses r "
                       "JOIN runs u ON u.id = r.run_id WHERE r.raw_json IS NOT NULL ORDER BY r.id").fetchall()
    todo = [r for r in rows if force or r["extractor_version"] != extractor_version(r["provider"], r["engine"])]
    analysed = {r[0] for r in con.execute("SELECT DISTINCT response_id FROM analysis_results "
                                         "WHERE response_id IS NOT NULL")}
    counts = Counter()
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
        if res["result"] == "changed" and r["id"] in analysed:
            counts["analysed answers to analyse again"] += 1
        if not dry_run and i % 200 == 0:
            con.commit()
    con.rollback() if dry_run else con.commit()
    return counts


def remap_pages(con):
    """Bring pages.url_key (and pages.url, organic_results.url_key) to url_key()'s current rules, before
    re-extraction: a page whose key changes takes the new key in place; if a page already has it, the two are one
    page: the one with a fetched version keeps or takes the new key, the other becomes its alias (as a redirect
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
    for r in con.execute("SELECT id, url, url_key FROM organic_results").fetchall():
        key = url_key(r["url"])
        if key != r["url_key"]:
            con.execute("UPDATE organic_results SET url_key = ? WHERE id = ?", (key, r["id"]))
            counts["organic results re-keyed"] += 1
    return counts


PARSE_ERROR = "parse: "   # starts responses.error when a stored reply couldn't be extracted


def parse_error(e):
    return f"{PARSE_ERROR}{type(e).__name__}: {e}"[:2000]
