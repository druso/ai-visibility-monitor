"""The light analysis: cheap, deterministic facts of each answer, citation and page text (no LLM, no fetch): the brands
each names, what its sites were, page types, ages and counts. Made when a record arrives (answers(): after extraction;
page(): after a fetch) and kept with it, with the version of the rules and the configuration it was made with
(`light_versions`): a later edit of a brand, a label or a rule reads new records only. Past ones are made again for a
request (src/past.py). Each pass ends with the marks of its records: which LLM analyses they need (storage/marks.py).
docs/database.md, "Light analysis", "Domain types"."""
import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

import config
from analysis import domains, mentions, pages, quotes, text
from common import light_rules
from common.brands import brand_mentions, compiled
from common.urls import most_specific
from storage import config_tables, false_matches, marks

BATCH = 200


@dataclass
class Setup:
    """Today's rules and configuration, read once for a pass over many records (load())."""
    version: str
    rules: str
    config: str               # config_tables.light_settings()
    brands: list              # common.brands.compiled(), by id
    kinds: dict               # {brand id: kind}
    ids: dict                 # {brand name: id}
    labels: dict              # {domain: (type, brand name or None)}
    roles: dict               # {site type: role or None}
    words: dict               # config_tables.page_words()
    sites: dict = field(default_factory=dict)       # {domain: site()}
    contents: dict = field(default_factory=dict)    # {page text id: what pages.page_type() reads of it}
    texts_read: int = 0       # page texts analysed in this pass

    def site(self, domain):
        """(type, role, brand id, brand kind) of a domain today."""
        if domain not in self.sites:
            type_, brand, _ = domains.classify(domain, self.labels, self.ids)
            brand_id = self.ids.get(brand)
            self.sites[domain] = (type_, self.roles.get(type_), brand_id, self.kinds.get(brand_id))
        return self.sites[domain]


def load(con):
    """The Setup of today's rules and configuration."""
    brands, labels, roles, words = config_tables.light_tables(con)
    settings = config_tables.light_settings(brands, labels, roles, words)
    names = {id_: name for id_, name, _, _ in brands}
    return Setup(light_rules.version(settings), light_rules.rules(), settings,
                 compiled((id_, name, patterns) for id_, name, _, patterns in brands),
                 {id_: kind for id_, _, kind, _ in brands}, {name: id_ for id_, name in names.items()},
                 {domain: (type_, names.get(brand_id)) for domain, type_, brand_id in labels}, roles, words)


def version(con):
    """The version records are analysed with today: a hash of the rules' versions and of the configuration they read."""
    return load(con).version


def _use(con, setup):
    """Record the version, at its first use: before any row that names it, in the same transaction."""
    con.execute("INSERT INTO light_versions (version, rules, config, first_used) VALUES (?,?,?,?) "
                "ON CONFLICT (version) DO NOTHING", (setup.version, setup.rules, setup.config, config_tables.now()))


def _in(ids):
    return ",".join("?" * len(ids)) or "NULL"


def _batches(ids):
    ids = list(ids)
    return [ids[i:i + BATCH] for i in range(0, len(ids), BATCH)]


def _upsert(con, table, key, cols, rows):
    """rows: [(key value, *cols' values)]."""
    con.executemany(f"INSERT INTO {table} ({key}, {', '.join(cols)}) VALUES ({_in([0] * (len(cols) + 1))}) "
                    f"ON CONFLICT ({key}) DO UPDATE SET {', '.join(f'{c} = excluded.{c}' for c in cols)}", rows)


# ---- Page texts ----------------------------------------------------------------------------------------------------

def texts(con, text_ids, setup, request=None):
    """(Re)make the light analysis of these page texts: the brands they name, their counts and their site's type.
    request: marks.mark()'s. The caller commits."""
    _use(con, setup)
    for ids in _batches(text_ids):
        rows = con.execute("SELECT v.id, v.text_md, p.domain FROM page_texts v JOIN pages p ON p.id = v.page_id "
                           f"WHERE v.id IN ({_in(ids)})", ids).fetchall()
        mentions.mentions(con, "page", [(r["id"], r["id"], r["text_md"]) for r in rows], setup)
        facts = {r["id"]: text.text_facts(r["text_md"]) for r in rows}
        _upsert(con, "text_light", "text_id", ("light_version", *text.FIELDS, "site_type"),
                [(r["id"], setup.version, *(facts[r["id"]][f] for f in text.FIELDS), setup.site(r["domain"])[0])
                 for r in rows])
        marks.mark(con, "page", ids, request=request)
        setup.texts_read += len(ids)


def load_contents(con, text_ids, setup):
    """setup.contents of these texts."""
    for ids in _batches(set(text_ids) - setup.contents.keys()):
        for v in con.execute(f"SELECT id, title, meta_types, published, text_md FROM page_texts WHERE id IN ({_in(ids)})",
                             ids):
            setup.contents[v["id"]] = {
                "title": v["title"], "meta_types": json.loads(v["meta_types"] or "[]"), "published": v["published"],
                "words": text.words(v["text_md"]),
                "heading_brands": len(brand_mentions(text.heading_text(v["text_md"]), setup.brands))}


# ---- Citations -----------------------------------------------------------------------------------------------------

def _days(collected_on, published):
    try:
        d = (date.fromisoformat(collected_on[:10]) - date.fromisoformat(published[:10])).days
    except (TypeError, ValueError):
        return None
    return d if d >= 0 else None     # a page dated after the answer tells nothing about its age then


# Of an answer a: its reply was read before.
READ_AGAIN = "EXISTS (SELECT 1 FROM answers e WHERE e.reply_id = a.reply_id AND e.id < a.id)"


def _before(con, citations):
    """What the earlier readings of their replies made of these citations' pages, through whichever of a page's
    addresses: ({citation: the text the latest one that has one read the page with, through its own address first}, {the
    citations whose page a reading made as the reply came in cited}). In small steps: Postgres without statistics takes
    seconds for one query over them."""
    texts_before, cited_before = {}, set()
    for ids in _batches(citations):
        rows = con.execute("SELECT s.id, s.page_id, s.answer_id, a.reply_id, COALESCE(p.alias_of, p.id) AS main "
                           "FROM sources s JOIN answers a ON a.id = s.answer_id JOIN pages p ON p.id = s.page_id "
                           f"WHERE s.id IN ({_in(ids)})", ids).fetchall()
        replies = {r["reply_id"] for r in rows}
        earlier = defaultdict(list)
        for e in con.execute(
                "SELECT e.id, e.reply_id, e.request_id, o.page_id, o.role, COALESCE(q.alias_of, q.id) AS main, "
                "(SELECT l.text_id FROM source_light l WHERE l.source_id = o.id) AS text_id FROM answers e "
                "JOIN sources o ON o.answer_id = e.id JOIN pages q ON q.id = o.page_id "
                f"WHERE e.reply_id IN ({_in(replies)}) ORDER BY e.id DESC, o.id", list(replies)):
            earlier[e["reply_id"], e["main"]].append(e)
        for r in rows:
            of_page = [e for e in earlier[r["reply_id"], r["main"]] if e["id"] < r["answer_id"]]
            if read := [e for e in of_page if e["text_id"]]:
                texts_before[r["id"]] = min(read, key=lambda e: (-e["id"], e["page_id"] != r["page_id"]))["text_id"]
            if any(e["role"] == "cited" and e["request_id"] is None for e in of_page):
                cited_before.add(r["id"])
    return texts_before, cited_before


def refetch_after(domain):
    """The days after which a cited page of this domain is fetched again (config.SCRAPER), or None: never."""
    own = config.SCRAPER["refetch_domains"]
    name = most_specific(domain, own)
    return config.refetch_after(own[name] if name else config.SCRAPER["refetch_days"])


def awaited(con, page_ids):
    """Of these pages, those that a new citation has fetched again: they have a text, their last fetch that gave one is
    as old as refetch_after() says, and an answer that counts cites them, itself or through an alias, that has no text
    yet and whose collection started after the page was last tried, or that has a fetch planned (made due by hand, and
    its retries). Such a citation waits for the fetch; whatever comes of it, the page has been tried, so without a retry
    to come the citations take the text there is (page()). One that only a request about the past brought doesn't
    count."""
    own = config.SCRAPER["refetch_domains"]
    if not any(config.refetch_after(v) for v in (config.SCRAPER["refetch_days"], *own.values())):
        return set()
    today, tried, main, without = datetime.now(timezone.utc).date(), {}, {}, []   # tried: the last time; "": still to
    for ids in _batches(page_ids):
        due = {r["id"]: "" if (r["next_fetch"] or "") > r["last_fetched"] else r["last_fetched"] for r in con.execute(
            "SELECT id, domain, checked_at, last_fetched, next_fetch FROM pages WHERE current_text_id IS NOT NULL "
            f"AND alias_of IS NULL AND checked_at IS NOT NULL AND last_fetched IS NOT NULL AND id IN ({_in(ids)})", ids)
            if (days := refetch_after(r["domain"]))
            and date.fromisoformat(r["checked_at"][:10]) <= today - timedelta(days=days)}
        addresses = {r["id"]: r["alias_of"] or r["id"] for r in due and con.execute(
            f"SELECT id, alias_of FROM pages WHERE id IN ({_in(due)}) OR alias_of IN ({_in(due)})", [*due] * 2)}
        tried |= due
        main |= addresses
        without += [r for some in _batches(addresses) for r in con.execute(
            f"SELECT s.id, s.page_id, s.answer_id FROM sources s WHERE s.page_id IN ({_in(some)}) AND s.role = 'cited' "
            "AND (SELECT l.text_id FROM source_light l WHERE l.source_id = s.id) IS NULL", some)]
    started = _started(con, without)
    return {main[r["page_id"]] for r in without if started.get(r["id"], "") > tried[main[r["page_id"]]]}


def _started(con, citations):
    """{citation: the start of its collection}, of the citations that can have their page fetched again: of answers that
    count, on the scrape list, and not brought by a request alone. In small steps: Postgres without statistics takes
    seconds for one query over them."""
    out, again, of = {}, [], defaultdict(list)
    for r in citations:
        of[r["answer_id"]].append(r["id"])
    for ids in _batches(of):
        for a in con.execute(
                f"SELECT a.id, c.started_at, a.request_id IS NOT NULL OR {READ_AGAIN} AS again FROM answers a "
                "JOIN replies r ON r.id = a.reply_id JOIN collections c ON c.id = r.collection_id "
                f"WHERE a.id IN ({_in(ids)}) AND r.answer_id = a.id AND substr(c.due_at, 1, 10) >= ?",
                [*ids, config.SCRAPER["since"]]):
            out |= dict.fromkeys(of[a["id"]], a["started_at"])
            again += of[a["id"]] if a["again"] else []
    read_before, cited_before = _before(con, again)
    for i in set(again) - (cited_before - read_before.keys()):   # that reading is still owed its text
        del out[i]
    return out


def without_text(con):
    """The pages that have a text and a citation without one: it waits, or takes the text there is (page())."""
    return [r[0] for r in con.execute(
        "SELECT DISTINCT t.id FROM source_light l JOIN sources s ON s.id = l.source_id "
        "JOIN pages p ON p.id = s.page_id JOIN pages t ON t.id = COALESCE(p.alias_of, p.id) "
        "WHERE l.text_id IS NULL AND t.current_text_id IS NOT NULL ORDER BY t.id")]


def _newest(con, text_ids):
    """{text id: the text it is now}, of those that newer rules read as another one (page_texts.replaced_by)."""
    now, ask = {}, {t: [t] for t in text_ids if t}
    while ask:
        after = defaultdict(list)
        for r in con.execute("SELECT id, replaced_by FROM page_texts WHERE replaced_by IS NOT NULL "
                             f"AND id IN ({_in(ask)})", list(ask)):
            for t in ask[r["id"]]:
                now[t] = r["replaced_by"]
                after[r["replaced_by"]].append(t)
        ask = after
    return now


def _citations(con, column, ids, setup, new=False, request=None, wait=True):
    """(Re)make the light analysis of the citations of these answers ("s.answer_id") or read with these texts
    ("l.text_id"), or of these ("s.id"), each with its text, in its newest reading. The page is its main address: that
    of the page it is an alias of. A page text newly cited (not only listed) is analysed again if its version isn't
    today's, and with a request every text. A citation that waits for its page to be fetched again (awaited()) gets no
    text, as if the page had never been read; wait=False: none of these waits. The text is the one the citation has;
    else the one an earlier reading of the reply read that page with (a reply read again is no new citation); else the
    page's current one.

    new: a citation that takes a text here is a new one of it (marks.mark()). One that only a later reading of its reply
    found is that reading's request's, and so is that of a reply no one could read before: an earlier reading that cited
    the page as it came in is still owed its text. request: all of them are made again for it. The caller commits."""
    rows = con.execute(
        "SELECT s.id, s.role, substr(c.due_at, 1, 10) AS collected_on, t.id AS page_id, t.url, t.domain, "
        f"t.current_text_id, l.text_id AS had, a.request_id, {READ_AGAIN} AS read_again FROM sources s "
        "JOIN answers a ON a.id = s.answer_id JOIN replies r ON r.id = a.reply_id "
        "JOIN collections c ON c.id = r.collection_id "
        "JOIN pages p ON p.id = s.page_id JOIN pages t ON t.id = COALESCE(p.alias_of, p.id) "
        f"LEFT JOIN source_light l ON l.source_id = s.id WHERE {column} IN ({_in(ids)})", list(ids)).fetchall()
    read_before, cited_before = _before(con, [r["id"] for r in rows if r["read_again"]])
    new_ones = {r["id"] for r in rows if r["id"] in cited_before or not (r["read_again"] or r["request_id"])}
    may_wait = {r["id"]: r["page_id"] for r in rows if wait and r["role"] == "cited" and r["current_text_id"]
                and not (r["had"] or r["id"] in read_before) and r["id"] in new_ones}
    pages_awaited = awaited(con, set(may_wait.values()))
    read_with = {r["id"]: None if may_wait.get(r["id"]) in pages_awaited
                 else r["had"] or read_before.get(r["id"]) or r["current_text_id"] for r in rows}
    newest = _newest(con, set(read_with.values()))
    read_with = {i: newest.get(t, t) for i, t in read_with.items()}
    cited = {read_with[r["id"]] for r in rows if r["role"] == "cited" and not (r["had"] or r["read_again"])}
    text_ids = sorted({t for t in read_with.values() if t})
    made = {r["text_id"]: r["light_version"] for r in con.execute(
        f"SELECT text_id, light_version FROM text_light WHERE text_id IN ({_in(text_ids)})", text_ids)}
    texts(con, [t for t in text_ids if t not in made
                or (request is not None or t in cited) and made[t] != setup.version], setup, request)
    load_contents(con, text_ids, setup)
    out = []
    for r in rows:
        content = setup.contents.get(read_with[r["id"]])
        out.append((r["id"], setup.version, read_with[r["id"]],
                    pages.page_type(r["url"], setup.site(r["domain"])[1], setup.words, content)[0],
                    _days(r["collected_on"], content and content["published"])))
    _upsert(con, "source_light", "source_id", ("light_version", "text_id", "page_type", "age_days"), out)
    took = defaultdict(dict)   # {the request they are for, or None: {citation: its text}}
    for r in rows:
        text_id = read_with[r["id"]]
        if r["role"] != "cited" or not text_id:
            continue
        if request is not None and r["id"] not in may_wait:
            took[request][r["id"]] = text_id
        elif (new or request is not None) and not r["had"]:   # with a request: one that waited till now, still new
            if r["id"] in new_ones:
                took[None][r["id"]] = text_id
            elif r["request_id"]:
                took[r["request_id"]][r["id"]] = text_id
    for asker in sorted(took, key=lambda q: q or 0):   # new citations first: what they ask for waits for no request
        false_matches.lock(con, "page", took[asker].values())
        marks.mark(con, "page", [], new=took[asker], request=asker)


# ---- Answers -------------------------------------------------------------------------------------------------------

SITES = """
    SELECT s.answer_id, p.domain FROM sources s JOIN pages p ON p.id = s.page_id WHERE s.answer_id IN ({ids})
    UNION SELECT s.answer_id, t.domain FROM sources s JOIN pages p ON p.id = s.page_id
        JOIN pages t ON t.id = p.alias_of WHERE s.answer_id IN ({ids})
    UNION SELECT answer_id, domain FROM organic_results WHERE answer_id IN ({ids})
    UNION SELECT p.answer_id, o.domain FROM offers o JOIN products p ON p.id = o.product_id WHERE p.answer_id IN ({ids})
    UNION SELECT answer_id, domain FROM ads WHERE answer_id IN ({ids})
    UNION SELECT answer_id, domain FROM places WHERE answer_id IN ({ids})"""


def _sites(con, rows, setup):
    """Add what each site is today: rows of (answer id, domain). A site an answer has already stays."""
    con.executemany("INSERT INTO answer_sites (answer_id, domain, site_type, site_role, brand_id, brand_kind) "
                    "VALUES (?,?,?,?,?,?) ON CONFLICT (answer_id, domain) DO NOTHING",
                    [(a, d, *setup.site(d)) for a, d in rows])


def answers(con, answer_ids, setup, new=False, request=None):
    """(Re)make the light analysis of these answers, with a text or without: the brands they and their questions,
    products, ads and places name, their sites, their citations and counts. A citation keeps the page text it was read
    with; one without takes the page's current one, or waits for its page to be fetched again (awaited()). new: these
    answers are their replies' first (marks.mark()). request: they are made again, or read again, for it, with every
    text they were read with. The caller commits."""
    _use(con, setup)
    for ids in _batches(answer_ids):
        rows = con.execute(
            "SELECT a.id, a.reply_id, a.answer_md, p.text AS question, (SELECT COUNT(*) FROM sources s "
            "WHERE s.answer_id = a.id AND s.role = 'cited') AS n_cited FROM answers a "
            "JOIN replies r ON r.id = a.reply_id JOIN prompts p ON p.id = r.prompt_id "
            f"WHERE a.id IN ({_in(ids)})", ids).fetchall()
        mentions.mentions(con, "answer", [(r["id"], r["reply_id"], r["answer_md"]) for r in rows], setup)
        mentions.object_brands(con, ids, setup)
        mentions.question_brands(con, [(r["id"], r["question"]) for r in rows], setup)
        con.execute(f"DELETE FROM answer_sites WHERE answer_id IN ({_in(ids)})", ids)
        _sites(con, [tuple(r) for r in con.execute(SITES.format(ids=_in(ids)), ids * 6) if r["domain"]], setup)
        _citations(con, "s.answer_id", ids, setup, new, request)
        quotes.check_quotes(con, answer_ids=ids)
        _upsert(con, "answer_light", "answer_id", ("light_version", "words", "n_cited"),
                [(r["id"], setup.version, text.words(r["answer_md"]), r["n_cited"]) for r in rows])
        marks.mark(con, "answer", ids, new=ids if new or request is not None else (), request=request)


# ---- Pages ---------------------------------------------------------------------------------------------------------

def _addresses(con, page_id):
    """The page and its aliases."""
    return [page_id] + [r[0] for r in con.execute("SELECT id FROM pages WHERE alias_of = ?", (page_id,))]


def page(con, page_id, setup, new=False):
    """After a page was fetched, or another became an alias of it: its text is analysed, and the citations of the page
    and its aliases that had none take it, but for those that wait for a fetch still to come (awaited()); the others
    keep theirs. new: after a fetch, so those citations are new ones of the text (marks.mark()). The caller commits."""
    ids = _addresses(con, page_id)
    _use(con, setup)
    main, text_id = con.execute("SELECT domain, current_text_id FROM pages WHERE id = ?", (page_id,)).fetchone()
    setup.contents.pop(text_id, None)   # of a text rolled back, whose id this one has now
    if text_id and not con.execute("SELECT 1 FROM text_light WHERE text_id = ?", (text_id,)).fetchone():
        texts(con, [text_id], setup)
    of_page = f"FROM sources s JOIN source_light l ON l.source_id = s.id WHERE s.page_id IN ({_in(ids)})"
    _sites(con, [(r[0], main) for r in con.execute(
        f"SELECT DISTINCT s.answer_id {of_page} AND NOT EXISTS (SELECT 1 FROM answer_sites w "
        "WHERE w.answer_id = s.answer_id AND w.domain = ?)", [*ids, main]).fetchall()], setup)
    if text_id:
        for waiting in _batches(r[0] for r in con.execute(f"SELECT s.id {of_page} AND l.text_id IS NULL "
                                                          "ORDER BY s.id", ids).fetchall()):
            _citations(con, "s.id", waiting, setup, new)
        quotes.check_quotes(con, text_ids=[text_id])


def let_go(con, page_id, setup):
    """After an alias became a page of its own again: its citations let go of the text they were read with, the other
    page's, and take its own if it has one. Those that still waited for the other page are new ones of it
    (marks.mark()). The caller commits."""
    own = f"(SELECT id FROM sources WHERE page_id = {int(page_id)})"
    waited = {r[0] for r in con.execute("SELECT source_id FROM source_light WHERE text_id IS NULL "
                                        f"AND source_id IN {own}")}
    con.execute(f"DELETE FROM quote_checks WHERE quote_id IN (SELECT id FROM quotes WHERE source_id IN {own})")
    con.execute(f"DELETE FROM source_light WHERE source_id IN {own}")
    _use(con, setup)
    of_page = [r[0] for r in con.execute(f"{own[1:-1]} ORDER BY id").fetchall()]
    for new in (False, True):
        for ids in _batches(i for i in of_page if (i in waited) == new):
            _citations(con, "s.id", ids, setup, new, wait=new)
    page(con, page_id, setup)


def text_replaced(con, old, new, setup, request):
    """After newer rules read a stored page as another text (page_texts.replaced_by): the new text, with the false matches
    confirmed on the old one, and the citations that were read with it, which follow. The caller commits."""
    _use(con, setup)
    setup.contents.pop(new, None)
    false_matches.lock(con, "page", [old, new])
    false_matches.follow_text(con, old, new)
    marks.follow_text(con, old, new)
    texts(con, [new], setup, request)
    for ids in _batches(r[0] for r in con.execute("SELECT source_id FROM source_light WHERE text_id = ? "
                                                  "ORDER BY source_id", (old,)).fetchall()):
        _citations(con, "s.id", ids, setup, request=request)
    marks.mark(con, "page", [old])
    quotes.check_quotes(con, text_ids=[new])
