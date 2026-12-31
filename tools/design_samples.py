"""The sample content of the design pages: the tests' fictional world (tests/config), larger, so that a page shows what
it looks like full: nine weekly collections, four engines, every brand, changes up and down, lists of more than one
page, a long answer with sources, quotes, products and analyses. And an empty instance. Everything is written by hand
here, with the builders of tests/; nothing is collected and nothing random, so the same content comes out each time."""
import json
import sys
import zlib
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "src")]

import builders  # noqa: E402
import conftest  # noqa: E402  (first of the app's: it sets the test configuration)
import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import mcp_server  # noqa: E402
from accounts import passwords, roles  # noqa: E402
from storage import config_tables as ct, dashboards, false_matches  # noqa: E402
from web import browser  # noqa: E402

HOST = "geo.orchardhall.example"
ENGINES = ("chatgpt", "gemini", "google_ai_overview", "google_ai_mode")
WEEKS = [(date(2026, 9, 7) + timedelta(weeks=i)).isoformat() for i in range(9)]   # Mondays
END = "2026-11-08"
AS = {"dashboard-reader": "bea", "dashboard-editor": "cleo", "configuration-reader": "bea",
      "configuration-editor": "cleo"}   # a page seen by another than the admin, ada
FORMS = {"account-refused": {"current": "wrong", "new": "a new password of mine", "again": "another one altogether"}}
US, RIVAL = "Orchard Hall", "Rosewood Gardens"
# brand: the chance in 100 that an answer of week w names it, and what the answer says of it
BRANDS = {US: (lambda w: 30 + 5 * w, "is the one most visitors name first, with long walled borders and a glasshouse"),
          RIVAL: (lambda w: 62 - 3 * w, "is quieter and has the better rose collection"),
          "Hidden Garden": (lambda w: 34, "is small, old and easy to miss behind the station"),
          "Ashby Botanic Park": (lambda w: 26, "has a glass dome that stays warm in winter"),
          "Cliffside": (lambda w: 18, "looks out over the whole valley"),
          "Timber Maze": (lambda w: 12, "keeps children busy for an hour"),
          "Ridgeway Arboretum": (lambda w: 8, "is where to go for autumn colour")}
SAMPLED = (1, 2, 3, 4)   # the prompts asked three times over, so that a change can be tested

PAGES = {   # address (https:// left out): (title, text, domain label)
    "guide.example/best-gardens": ("The best gardens of Valdoria, ranked", "Rosewood Gardens leads for roses. "
                                   "Hidden Garden is the quiet choice.", None),
    "blog.example/a-weekend-in-ellerton": ("A weekend in Ellerton", "We loved Orchard Hall, but it was always busy by "
                                           "noon. Rosewood Gardens was calmer.", "editorial"),
    "travel.example/day-trips": ("Day trips from Ellerton", "Orchard Hall is the obvious day trip. The Gatehouse is "
                                 "where to stay.", "editorial"),
    "reddit.com/r/valdoria/comments/garden_tips": ("Which garden should I see?", "Go to Orchard Hall early. Cliffside "
                                                   "for the view.", None),
    "orchardhall.com/visit": ("Plan your visit to Orchard Hall", "# Visit\n\nOrchard Hall is open every day. Book a "
                              "timed ticket.", None),
    "orchardhall.com/gardens": ("The gardens of Orchard Hall", "Walled borders, a glasshouse and the long walk.", None),
    "orchardhalltickets.com/tickets": ("Orchard Hall tickets", "Orchard Hall entry, sold on.", None),
    "rosewoodgardens.com/roses": ("Roses at Rosewood Gardens", "Rosewood Gardens has two thousand roses.", None),
    "weather.example/valdoria": ("Weather in Valdoria", "Windy, with rain later.", None),
    "news.example/gate": ("The old gate at Orchard Hall", "The gate at Orchard Hall was repainted green.", None)}
UNREAD = {"gone.example/old-guide": ("gone", "HTTP 404"), "forum.example/thread/88": ("blocked", "HTTP 403")}

LONG = """# Gardens worth the journey

Valdoria has more gardens than a weekend holds. Three stand out, and they suit different people.

## Orchard Hall

**Orchard Hall** is the largest: walled borders, a restored glasshouse and a long walk down to the river. It is
[open every day](https://orchardhall.com/visit), and busy from late morning in summer.

- Arrive at opening time, or after three.
- Book a timed ticket for weekends.
- The Ivy Restaurant serves lunch until two.

## Rosewood Gardens

**Rosewood Gardens** is calmer and stronger on roses. It has no glasshouse, so it is a fair-weather visit.

## Hidden Garden

The **Hidden Garden** is an old nursery behind the station: small, free and easy to miss.

| Garden | Best for | Time needed |
|---|---|---|
| Orchard Hall | a full day | 4 to 5 hours |
| Rosewood Gardens | roses | 2 hours |
| Hidden Garden | a quiet hour | 1 hour |

If you only have one day, start with Orchard Hall and leave the Hidden Garden for the train home. The Orchard Hall
Nightclub in Ohio is a different place altogether.
"""


def _chance(*parts):
    return zlib.crc32("|".join(map(str, parts)).encode()) % 100


def _named(week, prompt, engine, sample, branded):
    """The brands this answer names, in the order it names them."""
    out = []
    for brand, (chance, _) in BRANDS.items():
        p = chance(week)
        if brand == US and prompt == 2:
            p = 8 if week < 5 else 92   # up
        if brand == US and prompt == 3:
            p = 92 if week < 5 else 12  # down
        if brand == US and branded or _chance(brand, week, prompt, engine, sample) < p:
            out.append(brand)
    return sorted(out, key=lambda b: _chance("order", b, week, prompt, engine, sample) - (30 if b == US else 0))


def _say(brands):
    if not brands:
        return "There are many gardens to choose from, and the season matters more than the place."
    return " ".join(f"{b} {BRANDS[b][1]}." for b in brands)


def _output(c, sentiment, prominence, risk, quote, **item):
    """An output of the analysis `orchard_hall`, with the rows the figures read and the reply shown."""
    stances = {"signature": ("positive", "walled borders and a glasshouse"), "wellbeing": ("positive", "a calm walk"),
               "nature": ("none", ""), "setting": ("positive", "down to the river"), "flexibility": ("negative", "book ahead")}
    rows = [("", 0, "prominence", 0, prominence), ("", 0, "sentiment", 0, sentiment)]
    rows += [("values", 0, f"{k}.{part}", 0, v) for k, (stance, said) in stances.items()
             for part, v in (("stance", stance), ("quote", said)) if v]
    if risk:
        rows += [("risks", 1, "about", 0, US), ("risks", 1, "risk", 0, risk), ("risks", 1, "quote", 0, quote)]
    reply = {"prominence": prominence, "sentiment": sentiment,
             "risks": [{"about": US, "risk": risk, "quote": quote}] if risk else [],
             "values": {k: {"stance": s, "quote": q} for k, (s, q) in stances.items()}, "false_matches": [],
             "missed_brands": []}
    builders.output(c, "orchard_hall", rows, reply=reply, **item)


def _pages(c):
    """{address: page id}."""
    ids = {}
    for url, (title, text, label) in PAGES.items():
        ids[url] = builders.page(c, url, text)
        c.execute("UPDATE page_texts SET title = ? WHERE page_id = ?", (title, ids[url]))
        if label:
            ct.put_label(c, "ben", url.split("/")[0], label, note="labelled by hand")
    for url, (status, error) in UNREAD.items():
        ids[url] = builders.page(c, url, status=status, last_error=error)
    long = ids["news.example/gate"]
    builders.version(c, long, "# The gate\n\n" + "The gate at Orchard Hall was repainted, and the path relaid. " * 250,
                     fetched_at="2026-10-20")
    c.execute("UPDATE page_texts SET title = 'The old gate at Orchard Hall' WHERE page_id = ?", (long,))
    return ids


def _sources(c, answer, pages, week, prompt, engine, brands):
    urls = [u for u in (*PAGES, *UNREAD) if _chance(u, week, prompt, engine) < (30 if "example" in u else 18)]
    if US in brands and _chance("ours", week, prompt, engine) < 45:
        urls.append("orchardhall.com/visit")
    for i, url in enumerate(dict.fromkeys(urls)):
        builders.source(c, answer, pages[url], role="cited" if i < 3 else "consulted", title=PAGES.get(url, (url,))[0])


def _collections(c, pages):
    """Every week's answers. Returns {name: an answer's number} of those a page of the design shows."""
    prompts = [r[0] for r in c.execute("SELECT number FROM prompts ORDER BY number")]
    naming = ct.prompts_naming(c)
    branded = {r[0] for r in c.execute("SELECT number, id FROM prompts") if r[1] in naming}
    found = {}
    for week, day in enumerate(WEEKS):
        run = builders.collection(c, day)
        for prompt in prompts:
            for engine in ENGINES:
                for sample in range(3 if prompt in SAMPLED and engine != "google_ai_overview" else 1):
                    if engine == "google_ai_overview" and _chance("shown", week, prompt) < 12:
                        builders.answer(c, run, prompt, engine, "no answer", has_answer=0)
                        continue
                    brands = _named(week, prompt, engine, sample, prompt in branded)
                    text = f"{_say(brands)} Opening hours change with the season."
                    answer = builders.answer(c, run, prompt, engine, text, model="assistant-large")
                    _sources(c, answer, pages, week, prompt, engine, brands)
                    if US in brands and week >= 5 and _chance("analysed", week, prompt, engine, sample) < 60:
                        roll = _chance("said", week, prompt, engine, sample)
                        risk = "crowded" if roll < 20 else "price" if roll < 30 else None
                        _output(c, "mixed" if risk else "positive" if roll < 80 else "neutral",
                                "key" if roll % 3 == 0 else "one_of_many" if roll % 3 == 1 else "passing", risk,
                                {"crowded": "busy from late morning", "price": "not cheap for a family"}.get(risk),
                                answer_id=answer)
        if week == len(WEEKS) - 1:
            found["long"] = builders.answer(c, run, 1, "chatgpt", LONG, model="assistant-large")
        builders.reply(c, run, 4, "gemini", "failed", error="the reply held no answer", attempts=5) if week == 8 else None
    return found


def _long_answer(c, answer, pages):
    """Everything an answer can show: sources with quotes, Google's results, products, ads, places, searches, analyses."""
    cited = [("orchardhall.com/visit", "cited"), ("guide.example/best-gardens", "cited"),
             ("rosewoodgardens.com/roses", "cited"), ("blog.example/a-weekend-in-ellerton", "consulted"),
             ("forum.example/thread/88", None)]
    for url, role in cited:
        source = builders.source(c, answer, pages[url], role=role, title=PAGES.get(url, (url,))[0])
        if role == "cited":
            for kind, text in (("answer", "open every day, and busy from late morning"),
                               ("page", "Book a timed ticket for weekends")):
                c.execute("INSERT INTO quotes (source_id, position, kind, text) VALUES (?, ?, ?, ?)",
                          (source, 1 if kind == "answer" else 2, kind, text))
    for rank, url in enumerate(("orchardhall.com/visit", "guide.example/best-gardens", "travel.example/day-trips"), 1):
        builders.organic(c, answer, rank, url, title=PAGES[url][0])
    for i, (name, merchant, price) in enumerate((("Orchard Hall day ticket", "Orchard Hall", 14.0),
                                                 ("Garden guidebook", "Tea Shed", 9.5)), 1):
        product = c.execute("INSERT INTO products (answer_id, placement, position, name, description, rating, reviews) "
                            "VALUES (?, 'answer', ?, ?, 'Valid for one visit', 4.6, 312) RETURNING id",
                            (answer, i, name)).fetchone()[0]
        for j, (who, asked) in enumerate(((merchant, price), ("Ellerton Visitor Desk", price + 1)), 1):
            c.execute("INSERT INTO offers (product_id, position, merchant, price, currency, url) VALUES (?, ?, ?, ?, 'USD', ?)",
                      (product, j, who, asked, f"https://shop.example/{i}/{j}"))
    c.execute("INSERT INTO ads (answer_id, placement, position, kind, advertiser, title, description, price, currency, url) "
              "VALUES (?, 'results_page', 1, 'text', 'Cliffside', 'See the valley from above', 'Open till dusk', 8, "
              "'USD', 'https://cliffside.com/offer')", (answer,))
    for i, (name, category, rating, address) in enumerate((("Orchard Hall", "Garden", 4.8, "1 Long Walk, Ellerton"),
                                                           ("Hidden Garden", "Nursery", 4.3, "Station Yard, Ellerton")), 1):
        c.execute("INSERT INTO places (answer_id, placement, position, name, category, rating, reviews, address, website) "
                  "VALUES (?, 'answer', ?, ?, ?, ?, 120, ?, ?)",
                  (answer, i, name, category, rating, address, "https://orchardhall.com/visit" if i == 1 else None))
    for i, text in enumerate(("best gardens Valdoria", "Orchard Hall opening hours"), 1):
        c.execute("INSERT INTO search_queries (answer_id, position, text) VALUES (?, ?, ?)", (answer, i, text))
    _output(c, "positive", "key", "crowded", "busy from late morning in summer", answer_id=answer)
    false_matches.confirm(c, "ben", "answer", answer, "Orchard Hall", False)


def _changes(c):
    """A log with each shape a change can have."""
    ct.put_label(c, "ann", "guide.example", "editorial", note="a guide written by a local paper")
    ct.put_label(c, "ben", "guide.example", "review", note="it sells listings")
    ct.put_annotation(c, "ben", "2026-10-12", "The gate was repainted.")
    ct.put_annotation(c, "ann", "2026-10-26", "Winter opening hours began.", "gemini")
    ct.put_setting(c, "ann", "actions", {"min_answers": 3})
    ct.put_setting(c, "ann", "actions", {"min_answers": 2})
    ct.put_brand(c, "ben", "Cliffside", "competitor", ["cliffside", "cliff side garden"], old_name="Cliffside")
    board = dict(dashboards.one(c, "overview"))
    before = {k: board[k] for k in ("title", "description", "modules")}
    after = {**before, "description": "How present we are in the answers, and against whom.",
             "modules": [{**before["modules"][0], "title": "Named at all"}, *before["modules"][1:]]}
    ct.log(c, "ann", "dashboards", "overview", before, after)
    for i in range(1, 61):
        ct.put_label(c, "ben", f"site-{i:02}.example", "editorial")


def _logs(c):
    for i in range(56):
        day = (date(2026, 9, 14) + timedelta(days=i)).isoformat()
        status, summary = ("error", "the provider refused the key") if i == 40 else ("ok", f"{3 + i % 5} pages read")
        c.execute("INSERT INTO logs (source, started_at, finished_at, status, summary, text) VALUES (?,?,?,?,?,?)",
                  ("tick", f"{day}T10:00:00+00:00", f"{day}T10:04:00+00:00", status, summary,
                   f"tick {day}\n" + "read a page\n" * (i % 5 + 3)))


def _people(c):
    """A reader, an editor and an admin, whose account has a connected assistant."""
    for name, role in (("bea", roles.READER), ("cleo", roles.EDITOR)):
        c.execute("INSERT INTO accounts (username, role, google_email, created_at, last_signin_at) VALUES (?,?,?,?,?)",
                  (name, role, f"{name}@orchardhall.example", "2026-09-07T08:00:00+00:00", "2026-11-02T09:15:00+00:00"))


def _connect(c, username):
    at = "2026-10-05T08:00:00+00:00"
    account = c.execute("SELECT id FROM accounts WHERE username = ?", (username,)).fetchone()[0]
    c.execute("INSERT INTO oauth_clients (id, registration, created_at, last_used_at) VALUES ('sample', ?, ?, ?)",
              (json.dumps({"client_name": "Claude Code"}), at, at))
    c.execute("INSERT INTO oauth_grants (account_id, client_id, resource, created_at, last_used_at) "
              "VALUES (?, 'sample', ?, ?, ?)", (account, f"https://{HOST}/mcp", at, "2026-11-04T16:30:00+00:00"))
    c.execute("INSERT INTO oauth_tokens (token_hash, kind, grant_id, expires_at) SELECT 'sample', 'refresh', id, "
              "'2099-01-01T00:00:00+00:00' FROM oauth_grants WHERE client_id = 'sample'")


def _session(c, username):
    from accounts import sessions
    value = sessions.start(c, c.execute("SELECT id FROM accounts WHERE username = ?", (username,)).fetchone()[0])
    c.commit()
    return value


def _dashboards(c):
    """A module that names a value its field no longer has, and one of an analysis that has read nothing."""
    for version, values in (("earlier", ["good", "bad", "ecstatic"]), ("v", ["good", "bad"])):
        builders.analysis(c, "visits", version=version, schema={"type": "object", "properties": {
            "verdict": {"type": "string", "enum": values}}})
    for key, title, modules in (
            ("out-of-date", "Out of date", [{"shows": "figure", "title": "Visits found ecstatic",
                                             "measures": ["visits.verdict=ecstatic"]}]),
            ("unread", "Not read yet", [{"shows": "figure", "title": "Visits found good",
                                         "measures": ["visits.verdict=good"]}])):
        dashboards.put(c, key, {"title": title, "description": "", "weeks": 4, "pinned": False, "position": 9,
                                "modules": modules})


@contextmanager
def instance(folder, empty=False):
    """A sample instance in a database of its own under `folder`. Yields (get, paths): paths is the address of each page
    shown, by name, and get(name) the app's reply for it: to an admin, or to who AS says, after sending what FORMS has."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(passwords, "N", 2 ** 4)   # a real one takes a third of a second
        mp.setenv("dashboard_url", "https://settings.orchardhall.example")
        with conftest.accounts_database("sqlite", Path(folder)) as c:
            paths = _paths() if not empty else {}
            if empty:
                conftest.db.seed(c)
            else:
                paths.update(_fill(c))
            cookie = {"cookie": f"{browser.SESSION}={conftest.signed_in(c, 'ada', roles.ADMIN)}"}
            if not empty:
                _connect(c, "ada")
            c.commit()
            client = TestClient(mcp_server.http_app({}, HOST), base_url=f"https://{HOST}", follow_redirects=False)

            def get(name):
                who = AS.get(name)
                headers = {} if name == "login" else cookie if who is None else {
                    "cookie": f"{browser.SESSION}={_session(c, who)}"}
                if name not in FORMS:
                    return client.get(shown[name], headers=headers)
                csrf = c.execute("SELECT csrf FROM sessions s JOIN accounts a ON a.id = s.account_id "
                                 "WHERE a.username = 'ada'").fetchone()[0]
                return client.post(shown[name], headers={**headers, "origin": f"https://{HOST}"},
                                   data={"csrf": csrf, **FORMS[name]})
            shown = paths if not empty else _empty_paths()
            yield get, shown


def _fill(c):
    conftest.db.seed(c)
    with builders.light_together(c):
        pages = _pages(c)
        found = _collections(c, pages)
    _long_answer(c, found["long"], pages)
    for url, sentiment, prominence, risk in (("blog.example/a-weekend-in-ellerton", "mixed", "passing", "crowded"),
                                             ("travel.example/day-trips", "positive", "key", None),
                                             ("orchardhall.com/visit", "positive", "key", None)):
        _output(c, sentiment, prominence, risk, "always busy by noon" if risk else None,
                text_id=builders.current(c, pages[url]))
    _changes(c)
    _logs(c)
    _people(c)
    _dashboards(c)
    c.execute("INSERT INTO answers_fts (answer_md, answer_id) SELECT answer_md, id FROM answers WHERE answer_md != ''")
    c.commit()
    change = c.execute("SELECT MAX(id) FROM config_changes WHERE table_name = 'domain_labels' AND key = 'guide.example'")
    return {"answer": f"/answers/{found['long']}", "page": f"/pages/{pages['news.example/gate']}",
            "page-unread": f"/pages/{pages['forum.example/thread/88']}",
            "change": f"/configuration/history?change={change.fetchone()[0]}",
            "change-dashboard": "/configuration/history?change=" + str(c.execute(
                "SELECT MAX(id) FROM config_changes WHERE table_name = 'dashboards'").fetchone()[0]),
            "log": f"/configuration/logs/{c.execute('SELECT MAX(id) FROM logs').fetchone()[0]}"}


def _paths():
    return {**{f"dashboard-{d}": f"/dashboards/{d}?end={END}" for d in ("overview", "sources", "actions")},
            "dashboards": "/dashboards", "prompts": f"/prompts?end={END}",
            "prompts-branded": f"/prompts?end={END}&branded=branded", "answers": f"/answers?end={END}",
            "answers-searched": f"/answers?end={END}&words=glasshouse&engines=chatgpt",
            "cited": f"/pages?end={END}&columns=orchard_hall.sentiment",
            "cited-unread": f"/pages?end={END}&status=not_read",
            "people": "/people", "configuration": "/configuration", "section-sites": "/configuration/sites",
            "section-brands": "/configuration/brands", "section-analyses": "/configuration/analyses",
            "section-to-review": "/configuration/brands?show=to_review", "health": "/configuration/health",
            "health-collection": "/configuration/health?view=collection",
            "health-costs": "/configuration/health?view=costs", "history": "/configuration/history",
            "logs": "/configuration/logs", "person": "/people/bea", "about": "/about", "account": "/account",
            "login": "/login", "not-found": "/nowhere", "wrong-filter": "/answers?weeks=99",
            "health-analyses": "/configuration/health?view=analyses", "account-refused": "/account",
            "dashboard-reader": f"/dashboards/overview?end={END}", "dashboard-editor": f"/dashboards/overview?end={END}",
            "configuration-reader": "/configuration", "configuration-editor": "/configuration",
            "dashboard-out-of-date": f"/dashboards/out-of-date?end={END}",
            "dashboard-unread": f"/dashboards/unread?end={END}"}


def _empty_paths():
    return {name: path for name, path in (
        ("dashboard", "/dashboards/overview"), ("prompts", "/prompts"), ("answers", "/answers"), ("cited", "/pages"),
        ("configuration", "/configuration"), ("history", "/configuration/history"), ("logs", "/configuration/logs"),
        ("health", "/configuration/health"), ("people", "/people"), ("about", "/about"), ("account", "/account"))}
