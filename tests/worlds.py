"""The two test worlds (docs/testing.md, "Test data"): their configuration folders, whose analyses have different
shapes, and one hand-made database on which every action rule fires once, built in either."""
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest

import analysis
import config
from storage import db
from tasks import analyse


@dataclass(frozen=True)
class World:
    folder: Path
    analysis: str           # its LLM analysis, about `us`
    us: str
    sister: str             # another brand of ours, which the analysis is not about
    rival: str
    our_site: str
    reseller: str
    rival_site: str
    institution: str
    headline: tuple         # (field, the headline value, a weak one)
    risks: tuple            # the rows of a page with risks: (record, position, field, value)
    risks_said: str         # how "Counter a risk" says them
    stances: tuple          # the rows of a page of ours, with one weak value
    missing: str            # how "Strengthen our page" says it


HALL = World(
    folder=config.CONFIG_DIR, analysis="orchard_hall", us="Orchard Hall", sister="The Gatehouse",
    rival="Rosewood Gardens", our_site="orchardhall.com", reseller="orchardhalltickets.com",
    rival_site="rosewoodgardens.com", institution="weather.example", headline=("prominence", "key", "passing"),
    risks=(("risks", 1, "risk", "crowded"), ("risks", 1, "quote", "always busy")),
    risks_said="crowded: “always busy”",
    stances=(("values", 0, "nature.stance", "none"), ("values", 0, "wellbeing.stance", "positive")),
    missing="nature (none)")
BICYCLES = World(
    folder=Path(__file__).parent / "config_bicycles", analysis="pedalwick", us="Pedalwick", sister="Treadlow",
    rival="Cogsworthy", our_site="pedalwick.example", reseller="pedalwick-sale.example",
    rival_site="cogsworthy.example", institution="federation.example", headline=("mention", "main", "brief"),
    risks=(("points", 1, "point", "weight"), ("points", 2, "point", "price")), risks_said="price; weight",
    stances=(("traits", 0, "comfort.rating", "absent"), ("traits", 0, "durability.rating", "strong")),
    missing="comfort (absent)")
WORLDS = [pytest.param(HALL, id="hall"), pytest.param(BICYCLES, id="bicycles")]


def declare(monkeypatch, settings_file):
    """The site types and words of this settings.yaml, for as long as the patch."""
    target = {**{n: getattr(config, n) for n in config.OVERRIDABLE}, "DOMAIN_TYPES": config.ROLE_TYPES,
              "PAGE_WORDS": {k: [] for k in config.PAGE_WORDS}}
    assert not config.apply_settings(settings_file, target)
    for name in ("DOMAIN_TYPES", "PAGE_WORDS"):
        monkeypatch.setattr(config, name, target[name])


def configure(monkeypatch, folder):
    """The configuration folder every reader uses, for as long as the patch."""
    declare(monkeypatch, folder / "settings.yaml")
    for name in ("BRANDS_FILE", "PROMPTS_FILE", "DOMAIN_TYPES_FILE", "ANALYSES_DIR"):
        monkeypatch.setattr(config, name, folder / getattr(config, name).name)


@contextmanager
def living_in(world):
    with pytest.MonkeyPatch.context() as mp:
        configure(mp, world.folder)
        yield world


# One run (2026-11-02), prompts 1, 2 and 3 (not branded). Pages and what they test:
#   guide.example/rival     third party, used by 2 answers, names the rival only      -> get_onto_page (gap 1.1)
#   guide.example/once      third party, used by 1 answer, names no brand of ours     -> near miss (min_answers)
#   <institution>/x         used by 2 answers                                         -> skipped
#   blog.example/weak       names us, analysis: a weak headline value, risks          -> lift_on_page, counter_risk
#   blog.example/key        names us, analysis: the headline value, no risk           -> neither
#   <rival site>/visit      cited by 2 answers naming the rival first, not us         -> displace_competitor
#   <our site>/gone         fetch status gone                                         -> fix_broken_page
#   <our site>/about        fetched, no question headings, one weak stance            -> strengthen_page
#   <reseller>/x            resells us                                                -> reseller_cited
# Prompt 2 on chatgpt: 2 answers naming us, citing none of our sites -> own_the_source; on gemini: 1 -> near miss.
# Prompt 3 on AI Overview: 2 searches with our site ranked 3rd, not cited -> seo_gap.

def build(c, w):
    """The database above in the empty, connected `c`, of a world living_in() is on."""
    db.seed(c)
    analyse.sync_definitions(c, w.folder / "analyses")
    p = {n: c.execute("SELECT id FROM prompts WHERE number = ?", (n,)).fetchone()[0] for n in (1, 2, 3)}
    assert not c.execute(f"SELECT SUM(branded) FROM prompts WHERE id IN ({p[1]}, {p[2]}, {p[3]})").fetchone()[0]
    run = c.execute("INSERT INTO runs (run_date, provider, started_at) VALUES ('2026-11-02', 'oxylabs', "
                    "'2026-11-02') RETURNING id").fetchone()[0]
    sample = iter(range(1, 100))

    def answer(prompt, engine, text):
        return c.execute("INSERT INTO responses (run_id, prompt_id, engine, location, sample_no, status, answer_md, "
                         "extracted_hash) VALUES (?,?,?,'US',?,'done',?,'h') RETURNING id",
                         (run, p[prompt], engine, next(sample), text)).fetchone()[0]

    def page(url, text=None, status="ok"):
        domain = url.split("/")[0]
        pid = c.execute("INSERT INTO pages (url_key, url, domain, first_seen, status) VALUES (?,?,?, '2026-11-02', ?) "
                        "RETURNING id", (url, "https://" + url, domain, status)).fetchone()[0]
        if text:
            vid = c.execute("INSERT INTO page_versions (page_id, fetched_at, content_hash, word_count, text_md, route) "
                            "VALUES (?, '2026-11-03', ?, 9, ?, 'direct') RETURNING id", (pid, url, text)).fetchone()[0]
            c.execute("UPDATE pages SET current_version_id = ? WHERE id = ?", (vid, pid))
        return pid

    def cite(resp, pid, rank=1):
        c.execute("INSERT INTO sources (response_id, role, page_id, rank) VALUES (?, 'cited', ?, ?)",
                  (resp, pid, rank))

    gone, about, visit = f"{w.our_site}/gone", f"{w.our_site}/about", f"{w.rival_site}/visit"
    pages = {u: page(u, t, s) for u, t, s in (
        ("guide.example/rival", f"# A guide\n\n{w.rival} is lovely.", "ok"),
        ("guide.example/once", "# A guide\n\nPlenty of choice.", "ok"),
        (f"{w.institution}/x", "# News\n\nWindy.", "ok"),
        ("blog.example/weak", f"# A blog\n\n{w.rival}. Also {w.us}.", "ok"),
        ("blog.example/key", f"# A blog\n\n{w.us} is the best.", "ok"),
        (visit, f"# Visit\n\n{w.rival}.", "ok"),
        (gone, None, "gone"),
        (about, f"# About\n\nAbout {w.us}.", "ok"),
        (f"{w.reseller}/x", f"# Sale\n\n{w.us} for less.", "ok"))}
    a = {
        "1c": answer(1, "chatgpt", f"{w.rival} first, then {w.us}."),
        "1g": answer(1, "gemini", f"{w.rival} is calm."),
        "1o": answer(1, "google_ai_mode", f"{w.rival} is good."),
        "2c1": answer(2, "chatgpt", f"{w.us} is famous."),
        "2c2": answer(2, "chatgpt", f"Try {w.us}."),
        "2g": answer(2, "gemini", f"{w.us} is near the station."),
        "3a1": answer(3, "google_ai_overview", "There are many."),
        "3a2": answer(3, "google_ai_overview", "They abound."),
    }
    for k in ("1c", "1g"):
        for rank, url in enumerate(("guide.example/rival", f"{w.institution}/x", "blog.example/weak",
                                    "blog.example/key", gone), 1):
            cite(a[k], pages[url], rank)
    cite(a["1o"], pages["guide.example/once"])
    for k in ("1g", "1o"):
        cite(a[k], pages[visit], 6)
    cite(a["1c"], pages[about], 7)
    cite(a["1c"], pages[f"{w.reseller}/x"], 8)
    cite(a["2g"], pages[about])        # our site cited for prompt 2 on another engine: refresh
    for k in ("3a1", "3a2"):
        c.execute("INSERT INTO organic_results (response_id, rank, url, url_key, domain) VALUES (?, 3, ?, ?, ?)",
                  (a[k], f"https://www.{w.our_site}/", f"{w.our_site}/", w.our_site))
    job = c.execute("INSERT INTO jobs (task, item_key, version) VALUES ('analyse_page', 'k', 'v') RETURNING id"
                    ).fetchone()[0]

    def result(column, item, rows):
        rid = c.execute(f"INSERT INTO analysis_results (analysis, version, item_type, {column}, job_id, model, "
                        "status, output) VALUES (?, 'v', ?, ?, ?, 'm', 'ok', '{}') RETURNING id",
                        (w.analysis, "page" if column == "version_id" else "answer", item, job)).fetchone()[0]
        c.executemany("INSERT INTO analysis_fields (result_id, record, position, field, n, value) VALUES "
                      "(?, ?, ?, ?, 0, ?)", [(rid, *row) for row in rows])

    def version(url):
        return c.execute("SELECT current_version_id FROM pages WHERE id = ?", (pages[url],)).fetchone()[0]

    field, good, weak = w.headline
    result("version_id", version("blog.example/weak"), [("", 0, field, weak), *w.risks])
    result("version_id", version("blog.example/key"), [("", 0, field, good)])
    result("version_id", version(about), [("", 0, field, good), *w.stances])
    result("response_id", a["2c1"], [("", 0, field, good), *w.risks, *w.stances])
    c.commit()
    analysis.apply_config(c)
