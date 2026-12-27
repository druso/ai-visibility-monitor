"""Extraction: a stored reply -> an answer: its text, its sources (one per page) and their quotes, Google organic
results, products with their offers, ads, places and search queries, stored: what extraction/model.py holds, whoever the
provider. An answer is written once and never changed: a reply read again gets a new one beside it, and
replies.answer_id says which counts. `pages` is only added to, except by remap_pages() after url_key()'s rules change.
Writes only the extracted tables, pages, a reply's state once it is read, and new rows of reply_redirects.
"""
import gzip
import json
from collections import Counter
from dataclasses import asdict, replace
from datetime import datetime, timezone

from common.urls import clean_url, domain, url_key
from extraction import declared, parser_version, read
from extraction.model import CITED, LISTED
from extraction.parsers import common, google
from storage import db


STRONGEST = (CITED, LISTED, None)   # the role of a page the reply uses in several ways


def _any(values):
    """1 or 0 as any of them says; None when none does."""
    told = [v for v in values if v is not None]
    return int(any(told)) if told else None


def by_page(sources):
    """The sources merged per page (url_key): its strongest role, marked and linked if any of them is, the first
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
             "url": uses[0].url}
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


def _in(ids):
    return ",".join("?" * len(ids))


def _insert(con, table, parent_col, parent_id, rows):
    """Insert rows (dicts) under one parent. Returns their ids."""
    return [con.execute(f"INSERT INTO {table} ({', '.join([parent_col, *r])}) VALUES ({_in([0, *r])}) RETURNING id",
                        [parent_id, *r.values()]).fetchone()[0] for r in rows]


def _site(url):
    """(url_key, domain) of an offer's, an ad's or a place's page, to compare with the pages answers use; it becomes no
    page itself. Both None without a URL, for one that can't be read and for Google's own links (its product viewer)."""
    if not url or not url.startswith("http") or not common.readable(url) or domain(url) == "google.com":
        return None, None
    return url_key(url), domain(url)


def _insert_cards(con, table, parent_col, parent_id, cards, url=None):
    """_insert() for objects whose fields are their table's columns: numbered in the reply's order, within their
    placement if they have one. url: the field that url_key and domain are of; the site an ad shows, if any, comes
    before its link's domain. Returns the ids."""
    seen, rows = Counter(), []
    for card in cards:
        seen[card.get("placement")] += 1
        row = {**card, "position": seen[card.get("placement")]}
        if url:
            shown = row.pop("site", None)
            row["url_key"], row["domain"] = _site(card[url])
            row["domain"] = shown or row["domain"]
        rows.append(row)
    return _insert(con, table, parent_col, parent_id, rows)


def is_page(url):
    """The URL can be a source's page: readable, http(s), not Google's own."""
    return bool(url) and not google.is_redirect(url) and bool(common.usable([common.source(url, common.UNKNOWN)]))


def _follow_redirects(con, reply_id, answer, request):
    """The answer with Google's redirects swapped for the pages they lead to; None while one is still to be looked up
    (collection/redirects.py). New ones are recorded as pending, for the request if there is one. One that found no
    page leaves its source out; when
    every page the reply cites is such a redirect, the reply doesn't tell which pages it cites."""
    redirects = dict.fromkeys(x.url for x in answer.sources if google.is_redirect(x.url))
    if not redirects:
        return answer
    con.executemany("INSERT INTO reply_redirects (reply_id, url, request_id) VALUES (?,?,?) "
                    "ON CONFLICT (reply_id, url) DO NOTHING", [(reply_id, u, request) for u in redirects])
    found = {r["url"]: r for r in con.execute("SELECT url, target, status FROM reply_redirects WHERE reply_id = ?",
                                              (reply_id,)) if r["url"] in redirects}
    if any(r["status"] == "pending" for r in found.values()):
        return None
    sources = google.follow(answer.sources, {u: r["target"] for u, r in found.items() if r["status"] == "resolved"})
    lost = any(x.role == CITED for x in answer.sources) and not any(x.role == CITED for x in sources)
    return replace(answer, sources=sources,
                   not_told=[*answer.not_told, CITED] if lost and CITED not in answer.not_told else answer.not_told)


def extract(con, reply_id, engine, provider, raw, request=None):
    """Read one stored reply and write what it holds as a new answer, the one that counts from now on: text, sources
    (one per page) and their quotes, organic results, products and offers, ads, places, search queries, what the reply
    doesn't tell, and any new page. An answer read from it before stays as it is. Returns the new answer's id, or None
    while redirects are still to be looked up: nothing is then written but those redirects. Raises Unreadable when the
    reply can't be read (extraction.read()). request: the one the reply is read again for (redo_requests.id). The caller
    commits."""
    answer = _follow_redirects(con, reply_id, read(provider, engine, raw), request)
    if answer is None:
        return None
    ext, used = asdict(answer), by_page(answer.sources)
    answer_id = con.execute(
        "INSERT INTO answers (reply_id, parser_version, extracted_at, has_answer, answer_md, model, not_told, request_id) "
        "VALUES (?,?,?,?,?,?,?,?) RETURNING id",
        (reply_id, parser_version(provider, engine), datetime.now(timezone.utc).isoformat(timespec="seconds"),
         int(answer.has_answer), ext["answer_md"], ext["model"], json.dumps(ext["not_told"]), request)).fetchone()[0]
    con.execute("UPDATE replies SET status = 'read', error = NULL, answer_id = ? WHERE id = ?", (answer_id, reply_id))
    if ext["answer_md"] and not isinstance(con, db.PgConnection):   # Postgres's search index follows answers.answer_md
        con.execute("INSERT INTO answers_fts (answer_md, answer_id) VALUES (?,?)", (ext["answer_md"], answer_id))

    page_ids = {}
    if used:
        # pages are durable (the scraper's state hangs off them): only new ones are added.
        con.executemany("INSERT INTO pages (url_key, url, domain) VALUES (?,?,?) ON CONFLICT (url_key) DO NOTHING",
                        [(p["url_key"], clean_url(p["url"]), domain(p["url"])) for p in used])
        keys = list({p["url_key"] for p in used})
        page_ids = dict(con.execute(f"SELECT url_key, id FROM pages WHERE url_key IN ({_in(keys)})", keys).fetchall())
    source_ids = _insert(con, "sources", "answer_id", answer_id, [
        {"page_id": page_ids[p["url_key"]], "url": p["url"], "role": p["role"], "marked": p["marked"],
         "linked": p["linked"], "rank": p["rank"], "title": p["title"], "source_name": p["source_name"] or None,
         "description": p["description"] or None} for p in used])
    for source_id, p in zip(source_ids, used):
        _insert(con, "quotes", "source_id", source_id, [
            {"kind": kind, "text": q, "position": i}
            for kind, field in (("page", "page_quotes"), ("answer", "answer_quotes"))
            for i, q in enumerate(p[field], 1)])
    _insert(con, "organic_results", "answer_id", answer_id, [
        {"rank": i, "url": o["url"], "url_key": url_key(o["url"]), "domain": o["domain"], "title": o["title"]}
        for i, o in enumerate(ext["organic"], 1)])
    product_ids = _insert_cards(con, "products", "answer_id", answer_id,
                                [{k: v for k, v in p.items() if k != "offers"} for p in ext["products"]])
    for product_id, p in zip(product_ids, ext["products"]):
        _insert_cards(con, "offers", "product_id", product_id, p["offers"], url="url")
    _insert_cards(con, "ads", "answer_id", answer_id, ext["ads"], url="url")
    _insert_cards(con, "places", "answer_id", answer_id, ext["places"], url="website")
    _insert_cards(con, "search_queries", "answer_id", answer_id, [{"text": q} for q in ext["search_queries"]])
    return answer_id


def raw_reply(con, reply_id):
    return json.loads(gzip.decompress(con.execute("SELECT raw_json FROM replies WHERE id = ?",
                                                  (reply_id,)).fetchone()[0]))


def write_coverage(con):
    """Make the coverage table what the parsers declare, at every start. Writes only a difference. Commits."""
    stored = sorted(tuple(r) for r in con.execute("SELECT provider, engine, object, since FROM coverage"))
    if stored != declared():
        con.execute("DELETE FROM coverage")
        con.executemany("INSERT INTO coverage (provider, engine, object, since) VALUES (?,?,?,?)", declared())
    con.commit()


def remap_pages(con):
    """Bring pages.url_key (and pages.url, and the url_key of the tables that point at no page) to url_key()'s current
    rules: a page whose key changes takes the new key in place; if a page already has it, the two
    are one page: the one with a fetched text keeps or takes the new key, the other becomes its alias (as a redirect
    would). Ids stay, so texts, analyses and sources keep pointing at them; nothing is fetched again. Idempotent.
    docs/database.md, "Tables", after `pages`. Returns counts."""
    pages = {r["id"]: dict(r) for r in con.execute(
        "SELECT id, url_key, url, current_text_id, alias_of FROM pages ORDER BY id")}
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
        if (page["current_text_id"] and not other["current_text_id"]) or other["alias_of"] == page["id"]:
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

