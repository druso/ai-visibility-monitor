"""What was read once stays as it was read: an edit of the brands, labels, site types, page words or rules is for new
records, a deleted brand stays in the past ones, a confirmed false match changes its own record only, and
`redo.py light` reads them all again (docs/database.md, "Light analysis"). On SQLite and Postgres."""
import json
import re
import sys
import threading
from collections import Counter
from dataclasses import replace

import builders
import pytest
from conftest import DATABASES, database

import config
import tick
from analysis import light
from collection import reading
from common import light_rules, urls
from extraction import store
from figures import basis, evidence, metrics, seo, sources, windows
from figures import answers as qans
from operations import quality
from operations import setup as qc
from storage import config_tables as ct
from storage import db, false_matches

ED = "tester"
HALL, ROSE, HIDDEN = "Orchard Hall", "Rosewood Gardens", "Hidden Garden"
F = basis.Filters("oxylabs", "2026-11-08", 4)
# What the light analysis writes, and the row each table's rows belong to.
KEPT = {"answer_light": "answer_id", "mentions": "answer_id", "question_brands": "answer_id", "answer_sites": "answer_id",
        "source_light": "source_id", "text_light": "text_id", "page_mentions": "text_id"}
TEXT = f"{HALL}, {ROSE} and the {HIDDEN}. Foo Garden too."
GUIDE = "guide.example/gardens"


@pytest.fixture(params=DATABASES)
def con(request, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", None)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")   # where tick.main() connects
    with database(request.param, tmp_path / "t.db") as c:
        db.seed(c)
        yield c


def ask(con, collection_id, text=TEXT, cites=(GUIDE,), prompt=1):
    """A reply that names and cites these, read as the tick reads it; the answer's id."""
    raw = {"results": [{"json": {"markdown_text": text, "response_text": text, "citations": [
        {"url": f"https://{u}", "title": "A page", "text": text} for u in cites]}}]}
    reply_id = builders.received(con, collection_id, raw, prompt, "gemini")
    assert reading.read_received(con) == {"read": 1}
    return con.execute("SELECT answer_id FROM replies WHERE id = ?", (reply_id,)).fetchone()[0]


def rows(con, table, item=None):
    where = f" WHERE {KEPT[table]} = {int(item)}" if item else ""
    return sorted((tuple(r) for r in con.execute(f"SELECT * FROM {table}{where}")), key=repr)


def everything(con):
    return {t: rows(con, t) for t in KEPT}


def named(con, answer_id):
    """The brands an answer names, in order."""
    return [r[0] for r in con.execute("SELECT b.name FROM mentions m JOIN brands b ON b.id = m.brand_id "
                                      "WHERE m.answer_id = ? ORDER BY m.first_pos", (answer_id,))]


def on_page(con, text_id):
    return [r[0] for r in con.execute("SELECT b.name FROM page_mentions m JOIN brands b ON b.id = m.brand_id "
                                      "WHERE m.text_id = ? ORDER BY m.first_pos", (text_id,))]


def today(con):
    return ct.light_settings(*ct.light_tables(con))


def edit(con, name, kind=None, patterns=None):
    """Save a tracked brand with another kind or other patterns."""
    b = next(b for b in ct.brands(con) if b["name"] == name)
    ct.save_brand(con, ED, name, kind or b["kind"], patterns or b["patterns"], name)


def version_of(con, answer_id):
    return con.execute("SELECT light_version FROM answer_light WHERE answer_id = ?", (answer_id,)).fetchone()[0]


# ---- An edit is for new records --------------------------------------------------------------------------------------

EDITS = {
    "a brand's patterns": lambda con, mp: ct.save_brand(con, ED, ROSE, "competitor", ["nothing matches this"], ROSE),
    "a new brand": lambda con, mp: ct.save_brand(con, ED, "Foo Garden", "competitor", ["foo garden"]),
    "a brand's name": lambda con, mp: ct.save_brand(
        con, ED, "Rosewood", "competitor",
        next(b["patterns"] for b in ct.brands(con) if b["name"] == ROSE), ROSE),
    "a label": lambda con, mp: ct.save_label(con, ED, "guide.example", "official", ROSE),
    "a type's role": lambda con, mp: mp.setattr(config, "DOMAIN_TYPES", {
        **config.DOMAIN_TYPES, "blog": {**config.DOMAIN_TYPES["blog"], "role": "forum"}}),
    "a page word": lambda con, mp: mp.setattr(config, "PAGE_WORDS", {
        **config.PAGE_WORDS, next(iter(config.PAGE_WORDS)): ["newword"]}),
    "a rule": lambda con, mp: mp.setattr(light_rules, "VERSION", light_rules.VERSION + 1),
    "a rule for brands": lambda con, mp: mp.setattr(light_rules, "MENTIONS", light_rules.MENTIONS + 1),
}


@pytest.mark.parametrize("edit", EDITS)
def test_an_edit_changes_no_past_record_and_the_next_answer_has_its_version(con, monkeypatch, edit):
    page = builders.page(con, GUIDE, TEXT)
    old = ask(con, builders.collection(con))
    before, v1 = everything(con), version_of(con, old)
    assert v1 == light.version(con) and all(before[t] for t in before if t != "question_brands")
    EDITS[edit](con, monkeypatch)
    assert everything(con) == before and qc.earlier_settings(con)["answers"] == 1
    new = ask(con, builders.collection(con, "2026-11-04"), cites=())
    after = everything(con)
    assert all(set(before[t]) <= set(after[t]) for t in before)
    assert version_of(con, old) == v1 != version_of(con, new) == light.version(con)
    kept = dict(con.execute("SELECT version, config FROM light_versions").fetchall())
    assert kept[light.version(con)] == today(con) and set(kept) == {v1, light.version(con)}
    assert basis.light_versions(con, F) == 2 and builders.current(con, page)
    builders.light_again(con)   # on request
    assert basis.light_versions(con, F) == 1 and qc.earlier_settings(con)["answers"] == 0


def test_a_text_cited_again_is_read_again_and_one_only_listed_is_not(con):
    texts = {}
    for name in ("cited", "listed"):
        page = builders.page(con, f"{name}.example/a", TEXT)
        texts[name] = builders.current(con, page)
        builders.source(con, builders.answer(con, builders.collection(con)), page)
    v1 = light.version(con)
    citations = rows(con, "source_light")
    ct.save_brand(con, ED, "Foo Garden", "competitor", ["foo garden"])
    raw = {"results": [{"json": {"markdown_text": "x", "response_text": "x", "citations": [
        {"url": "https://cited.example/a", "title": "A", "text": "x"}], "additional_results": {"sources_results": [
            {"url": "https://listed.example/a", "title": "B"}]}}}]}
    builders.received(con, builders.collection(con, "2026-11-04"), raw, 1, "gemini")
    assert reading.read_received(con) == {"read": 1}
    assert dict(con.execute("SELECT text_id, light_version FROM text_light").fetchall()) == {
        texts["cited"]: light.version(con), texts["listed"]: v1}
    assert "Foo Garden" in on_page(con, texts["cited"]) and "Foo Garden" not in on_page(con, texts["listed"])
    assert set(citations) <= set(rows(con, "source_light"))   # the earlier citations stay as they were read


def test_a_reply_read_again_is_no_new_citation_of_its_pages(con):
    page = builders.page(con, GUIDE, TEXT)
    ask(con, builders.collection(con))
    text = builders.current(con, page)
    builders.version(con, page, f"{HIDDEN} only.")                      # fetched again since
    ct.save_brand(con, ED, "Foo Garden", "competitor", ["foo garden"])
    assert builders.read_again(con) == {"read": 1}
    assert {r[0] for r in con.execute("SELECT text_id FROM source_light")} == {text}
    assert con.execute("SELECT light_version FROM text_light WHERE text_id = ?", (text,)).fetchone()[0] == \
        light.version(con)                                               # but it is read with today's settings


def test_a_citation_keeps_the_text_it_was_read_with(con):
    """Also through a redo. One made before the page had a text takes the first; one through an alias counts for the
    page it leads to."""
    page = builders.page(con, "new.example/a")
    alias = builders.page(con, "old.example/a", alias_of=page)
    collection_id = builders.collection(con)
    first, by_alias = (builders.source(con, builders.answer(con, collection_id), p) for p in (page, alias))

    def read_with():
        return dict(con.execute("SELECT source_id, text_id FROM source_light").fetchall())
    assert read_with() == {first: None, by_alias: None}
    text = builders.version(con, page, TEXT)
    assert read_with() == {first: text, by_alias: text}
    later = builders.version(con, page, f"{HIDDEN} only.")
    new = builders.source(con, builders.answer(con, builders.collection(con, "2026-11-04")), page)
    assert read_with() == {first: text, by_alias: text, new: later}
    builders.light_again(con)
    assert read_with() == {first: text, by_alias: text, new: later}


def test_an_alias_found_by_a_fetch_gives_its_answers_the_main_site(con):
    page, alias = builders.page(con, "new.example/a"), builders.page(con, "old.example/a")
    source = builders.source(con, builders.answer(con, builders.collection(con)), alias)

    def sites():
        return {r[0] for r in con.execute("SELECT domain FROM answer_sites")}
    assert sites() == {"old.example"}
    con.execute("UPDATE pages SET alias_of = ?, status = 'alias' WHERE id = ?", (page, alias))
    text = builders.version(con, page, TEXT)
    assert sites() == {"old.example", "new.example"}
    assert con.execute("SELECT text_id FROM source_light WHERE source_id = ?", (source,)).fetchone()[0] == text


def test_a_running_tick_makes_the_pages_keys_again_once_and_reads_nothing_again(con, monkeypatch):
    builders.page(con, GUIDE, TEXT)
    ask(con, builders.collection(con))
    ct.save_brand(con, ED, "Foo Garden", "competitor", ["foo garden"])
    before, made = everything(con), []
    monkeypatch.setattr(tick.replies, "authorize", lambda provider: False)   # no key: nothing is collected
    monkeypatch.setattr(tick.jobqueue, "TASKS", {})
    monkeypatch.setattr(store, "remap_pages", lambda con: made.append(1) or Counter())
    for changed in (False, False, True):
        if changed:
            monkeypatch.setattr(urls, "VERSION", urls.VERSION + 1)
        tick.tick(con, False)
    assert len(made) == 2 and everything(con) == before


def test_a_paused_tick_makes_the_pages_keys_again_once(con, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["tick.py"])
    made = []
    monkeypatch.setattr(store, "remap_pages", lambda con: made.append(1) or Counter())
    tick.main()
    tick.main()
    assert made == [1]


def test_a_version_says_the_same_on_every_database(con, tmp_path):
    """Whatever order a database sorts text in, or has its rows in."""
    domains = ["a-b.example", "ab.example", "a.c.example", "aa.example", "a_d.example", "z.example", "é.example"]
    other = db.connect_sqlite(tmp_path / "other.db")
    db.seed(other)
    for c, names in ((con, domains), (other, domains[::-1])):
        for d in names:
            ct.save_label(c, ED, d, "official", ROSE)
    assert today(con) == today(other) and light.version(con) == light.version(other)
    other.close()


def test_an_edit_while_the_settings_are_read_is_in_all_of_them_or_in_none(con):
    class Edited:
        """The connection, with a brand and a label added by someone else after the first thing it reads."""
        def __init__(self):
            self.done = False

        def execute(self, *args):
            found = con.execute(*args).fetchall()
            con.commit()
            if not self.done:
                self.done, other = True, db.connect()
                ct.save_brand(other, ED, "Foo Garden", "competitor", ["foo garden"])
                ct.save_label(other, ED, "foo.example", "official", "Foo Garden")
                other.close()
            return Rows(found)

    class Rows(list):
        fetchall = list.copy
    setup = light.load(Edited())
    assert "Foo Garden" in ct.brand_names(con)
    kept = json.loads(setup.config)
    names = {b[1] for b in kept["brands"]}
    assert names == {name for _, name, _ in setup.brands} == set(setup.ids)
    assert {d for d, _, _ in kept["labels"]} == set(setup.labels) and {b[0] for b in kept["brands"]} == set(setup.kinds)
    assert ("Foo Garden" in names) == ("foo.example" in setup.labels)


def test_a_text_whose_id_was_rolled_back_is_read_as_it_is_now(con):
    """A pass keeps what it read of each text (Setup.contents)."""
    page = builders.page(con, "new.example/a")
    source = builders.source(con, builders.answer(con, builders.collection(con)), page)
    con.commit()
    setup = light.load(con)
    for meta in ('["Product"]', '["Article"]'):
        con.rollback()
        con.execute("INSERT INTO page_texts (id, page_id, fetched_at, content_hash, word_count, text_md, meta_types, links, "
                    "route) VALUES (900, ?, ?, 'h', 1, 'x', ?, '[]', 'direct')", (page, builders.FETCHED, meta))
        con.execute("UPDATE pages SET current_text_id = 900 WHERE id = ?", (page,))
        light.page(con, page, setup)
    assert con.execute("SELECT page_type FROM source_light WHERE source_id = ?", (source,)).fetchone()[0] == "article"


def test_two_addresses_that_are_one_page_now_share_its_text(con):
    main = builders.page(con, "shop.example/tin", TEXT)
    variant = builders.page(con, "shop.example/tin-old")
    source = builders.source(con, builders.answer(con, builders.collection(con)), variant)
    con.execute("UPDATE pages SET url_key = ? WHERE id = ?", ("https://shop.example/tin?variant=3", variant))
    assert reading.remap(con)["pages merged"] == 1
    assert con.execute("SELECT text_id FROM source_light WHERE source_id = ?",
                       (source,)).fetchone()[0] == builders.current(con, main)


def test_a_redo_checks_the_quotes_not_checked_yet(con):
    page = builders.page(con, GUIDE, TEXT)
    source = builders.source(con, builders.answer(con, builders.collection(con)), page)
    con.execute("INSERT INTO quotes (source_id, kind, text, position) VALUES (?, 'page', ?, 1)", (source, HIDDEN))
    builders.light_again(con)
    assert [tuple(r) for r in con.execute("SELECT text_id, found FROM quote_checks")] == [(builders.current(con, page), 1)]


# ---- A brand that changes sides, or goes ------------------------------------------------------------------------------

def visible(con, brand):
    v = metrics.visibility(con, F)
    r = v[v["brand"] == brand]
    return tuple(int(x) for x in r[["k", "n"]].iloc[0]) if len(r) else None


def test_a_competitor_that_becomes_ours_is_us_from_the_next_answer_on(con):
    text = f"{ROSE} is calm."
    old = ask(con, builders.collection(con), text, ())
    assert visible(con, basis.US) == (0, 1) and visible(con, ROSE) == (1, 1)
    before = everything(con)
    ct.save_brand(con, ED, ROSE, "own_property", next(b["patterns"] for b in ct.brands(con) if b["name"] == ROSE), ROSE)
    assert visible(con, basis.US) == (0, 1) and everything(con) == before
    new = ask(con, builders.collection(con, "2026-11-04"), text, ())
    assert visible(con, basis.US) == (1, 2) and visible(con, ROSE) == (2, 2)      # the brand itself is shown once
    us = {i: qans.answer(con, F, i)["brands"][0]["us"] for i in (old, new)}
    assert us == {old: False, new: True}
    found = quality.false_matches(con, F)
    assert found[["brand", "kind", "found"]].values.tolist() == [[ROSE, "own_property", 2]]
    builders.light_again(con)
    assert visible(con, basis.US) == (2, 2)


def test_a_site_and_a_question_keep_the_side_of_the_day(con):
    con.execute("UPDATE prompts SET text = ? WHERE number = 1", (f"Is {ROSE} worth a visit?",))
    ct.save_label(con, ED, "rosewoodgardens.com", "official", ROSE)
    old = ask(con, builders.collection(con), "Yes.", ("rosewoodgardens.com/a",))
    ct.save_brand(con, ED, ROSE, "own_property", next(b["patterns"] for b in ct.brands(con) if b["name"] == ROSE), ROSE)
    new = ask(con, builders.collection(con, "2026-11-04"), "Yes.", ("rosewoodgardens.com/a",))
    assert dict(con.execute("SELECT answer_id, owner FROM source_details").fetchall()) == {old: "competitor", new: "ours"}
    assert list(basis.answers(con, F)["answer_id"]) == [old]
    assert list(basis.answers(con, replace(F, branded=1))["answer_id"]) == [new]


def test_a_site_that_changed_sides_is_ours_from_its_own_perspective(con):
    ct.save_label(con, ED, "rosewoodgardens.com", "official", ROSE)
    old = ask(con, builders.collection(con), "Yes.", ("rosewoodgardens.com/a",))
    edit(con, ROSE, "own_property")
    own = basis.with_perspective(con, F, ROSE)
    assert metrics.domain_citation_rate(con, own)["k"].tolist() == [1] and metrics.domain_citation_rate(con, F)["k"].tolist() == [0]
    assert basis.page_sites(con, own)["owner"].tolist() == ["ours"] and basis.page_sites(con, F)["owner"].tolist() == ["competitor"]
    assert evidence.citations(con, own, "competitor").empty
    assert evidence.citations(con, own, "ours")["answer_id"].tolist() == [old]


def test_a_domain_is_listed_once_as_its_latest_answer_has_it(con):
    ask(con, builders.collection(con))
    ct.save_label(con, ED, "guide.example", "official", ROSE)
    ask(con, builders.collection(con, "2026-11-04"))
    edit(con, ROSE, "own_property")
    ask(con, builders.collection(con, "2026-11-05"), cites=(GUIDE, "guide.example/b"))
    group = con.execute("SELECT type_group FROM domain_types WHERE type = 'official'").fetchone()[0]
    top = sources.top_domains(con, F)
    assert top[["domain", "owner", "group", "answers", "share"]].values.tolist() == [["guide.example", "ours", group, 3, 1]]
    assert top.attrs["total"] == 1
    assert sources.mix(con, F)["sites"].tolist() == [1, 1, 1]                   # each citation as it was


def test_a_page_text_keeps_the_side_its_brands_had(con):
    page = builders.page(con, GUIDE, f"{ROSE} is calm.")
    text = builders.current(con, page)
    ask(con, builders.collection(con))
    edit(con, ROSE, "own_property")
    shown = lambda: sources.top_pages(con, F)[["names_us", "us_first"]].astype(bool).values.tolist()   # noqa: E731
    assert basis.page_mentions(con, [text])["kind"].tolist() == ["competitor"] and shown() == [[False, False]]
    builders.light_again(con)
    assert basis.page_mentions(con, [text])["kind"].tolist() == ["own_property"] and shown() == [[True, True]]


def test_a_deleted_brands_name_is_not_for_another_brand(con):
    ct.delete_brand(con, ED, ROSE)
    with pytest.raises(ct.ConfigError, match="deleted brand"):
        ct.save_brand(con, ED, ROSE, "competitor", ["hidden garden"], HIDDEN)
    assert HIDDEN in ct.brand_names(con) and ROSE not in ct.brand_names(con)


def test_a_deleted_brand_stays_in_past_answers_and_comes_back_by_its_name(con):
    old = ask(con, builders.collection(con))
    everyone = [HALL, ROSE, HIDDEN]
    patterns = next(b["patterns"] for b in ct.brands(con) if b["name"] == ROSE)
    brand_id = con.execute("SELECT id FROM brands WHERE name = ?", (ROSE,)).fetchone()[0]
    ct.delete_brand(con, ED, ROSE)
    assert named(con, old) == everyone and visible(con, ROSE) == (1, 1)
    assert ROSE not in ct.brand_names(con) and ROSE not in set(qc.brands(con)["name"])
    assert not any(b == brand_id for _, _, b in con.execute("SELECT domain, type, brand_id FROM domain_labels"))
    new = ask(con, builders.collection(con, "2026-11-04"))
    assert named(con, new) == [HALL, HIDDEN] and named(con, old) == everyone
    ct.save_brand(con, ED, ROSE, "competitor", patterns)
    assert con.execute("SELECT id, deleted_at FROM brands WHERE name = ?", (ROSE,)).fetchone()[:] == (brand_id, None)
    assert named(con, ask(con, builders.collection(con, "2026-11-05"))) == everyone


# ---- False matches ----------------------------------------------------------------------------------------------------

def test_a_confirmed_false_match_leaves_its_record_and_the_later_brands_move_up(con):
    collection_id = builders.collection(con)
    one, other = ask(con, collection_id), ask(con, collection_id)
    before = rows(con, "mentions", one)
    untouched = rows(con, "mentions", other)
    first = lambda brand: metrics.first_mention(con, F, brands=[brand])["k"].iloc[0]   # noqa: E731
    assert (first(HALL), first(ROSE)) == (2, 0)
    assert false_matches.confirm(con, ED, "answer", one, HALL)
    assert named(con, one) == [ROSE, HIDDEN] and [r[3] for r in sorted(rows(con, "mentions", one),
                                                                      key=lambda r: r[3])] == [1, 2]
    assert (first(HALL), first(ROSE)) == (1, 1) and rows(con, "mentions", other) == untouched
    # A brand edited since: the withdrawal puts the record back, not today's reading of it.
    ct.save_brand(con, ED, HIDDEN, "competitor", ["nothing matches this"], HIDDEN)
    assert false_matches.confirm(con, ED, "answer", one, HALL, confirmed_=False)
    assert rows(con, "mentions", one) == before


def test_two_confirmations_withdrawn_in_any_order_put_the_record_back(con):
    one = ask(con, builders.collection(con))
    before = rows(con, "mentions", one)
    for back in ((HALL, ROSE), (ROSE, HALL)):
        for brand in (HALL, ROSE):
            false_matches.confirm(con, ED, "answer", one, brand)
        assert named(con, one) == [HIDDEN]
        for brand in back:
            false_matches.confirm(con, ED, "answer", one, brand, confirmed_=False)
        assert rows(con, "mentions", one) == before


def test_confirmations_hold_through_a_redo_and_a_reply_read_again(con):
    page = builders.page(con, GUIDE, TEXT)
    one, text = ask(con, builders.collection(con)), builders.current(con, page)
    before, page_before = named(con, one), rows(con, "page_mentions", text)
    false_matches.confirm(con, ED, "answer", one, HALL)
    false_matches.confirm(con, ED, "page", text, ROSE)
    builders.light_again(con)
    assert named(con, one) == [ROSE, HIDDEN] and on_page(con, text) == [HALL, HIDDEN]
    assert builders.read_again(con) == {"read": 1}
    again = con.execute("SELECT answer_id FROM replies").fetchone()[0]
    assert again != one and named(con, again) == [ROSE, HIDDEN]
    false_matches.confirm(con, ED, "answer", again, HALL, confirmed_=False)
    false_matches.confirm(con, ED, "page", text, ROSE, confirmed_=False)
    assert named(con, again) == before and rows(con, "page_mentions", text) == page_before


def output(con, brands, **item):
    """An analysis's output about an answer or a page text, triggered by these brands."""
    if not con.execute("SELECT 1 FROM analyses WHERE name = 'about'").fetchone():
        builders.analysis(con, "about", {"trigger": {"brands": brands}})
    return builders.output(con, "about", **item)


def counts(con, output_id):
    """Whether it is read in the figures."""
    return bool(con.execute("SELECT 1 FROM current_outputs WHERE output_id = ?", (output_id,)).fetchone())


def records(con):
    """An answer and a page text long enough to be analysed: {item type: (the item's id, its column, what
    lists its brands)}."""
    text = builders.current(con, builders.page(con, GUIDE, TEXT + "\n\n" + "More words here. " * 20))
    return {"answer": (ask(con, builders.collection(con)), "answer_id", named), "page": (text, "text_id", on_page)}


@pytest.mark.parametrize("item_type", ["answer", "page"])
def test_an_output_about_a_false_match_stays_out_when_the_pattern_is_corrected(con, item_type):
    item, column, brands = records(con)[item_type]
    about = output(con, [HALL], **{column: item})
    false_matches.confirm(con, ED, item_type, item, HALL)
    assert not counts(con, about)
    edit(con, HALL, patterns=["nothing matches this"])
    builders.light_again(con)
    assert HALL not in brands(con, item) and not counts(con, about)
    # Withdrawn: the record names it again, as the light analysis it has says.
    false_matches.confirm(con, ED, item_type, item, HALL, confirmed_=False)
    assert counts(con, about) == (HALL in brands(con, item))


@pytest.mark.parametrize("item_type", ["answer", "page"])
def test_a_redo_that_finds_another_trigger_brand_brings_the_output_back(con, item_type):
    item, column, brands = records(con)[item_type]
    ct.save_brand(con, ED, "Foo Garden", "competitor", ["nothing matches this"])
    about = output(con, [HALL, "Foo Garden"], **{column: item})
    false_matches.confirm(con, ED, item_type, item, HALL)
    assert not counts(con, about)
    edit(con, "Foo Garden", patterns=["foo garden"])
    builders.light_again(con)
    assert "Foo Garden" in brands(con, item) and counts(con, about)


def meanwhile(work):
    """Run work(its own connection) in another thread, which must find something to wait for; returns what ends it."""
    failed = []

    def run():
        other = db.connect()
        try:
            work(other)
        except BaseException as e:
            failed.append(e)
        finally:
            other.close()
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(0.7)
    assert thread.is_alive()

    def end():
        thread.join(20)
        assert not thread.is_alive() and not failed
    return end


@pytest.mark.parametrize("item_type", ["answer", "page"])
def test_a_confirmation_and_a_redo_of_the_same_record_wait_for_each_other(con, item_type):
    item, _, brands = records(con)[item_type]
    con.commit()

    def redo(c):
        (light.answers if item_type == "answer" else light.texts)(c, [item], light.load(c))
    redo(con)                                                           # not committed yet
    end = meanwhile(lambda c: false_matches.confirm(c, ED, item_type, item, HALL))
    con.commit()
    end()
    assert brands(con, item) == [ROSE, HIDDEN]
    con.commit()
    key = con.execute("SELECT reply_id FROM answers WHERE id = ?", (item,)).fetchone()[0] if item_type == "answer" else item
    con.commit()
    false_matches.lock(con, item_type, [key])                           # a confirmation, half way
    con.execute(f"INSERT INTO false_matches ({false_matches.ITEMS[item_type][0]}, brand_id, editor, at) VALUES (?, "
                "(SELECT id FROM brands WHERE name = ?), ?, 'now')", (key, ROSE, ED))

    def redo_and_commit(c):
        redo(c)
        c.commit()
    end = meanwhile(redo_and_commit)
    con.commit()
    end()
    assert brands(con, item) == [HIDDEN]


# ---- The figures ------------------------------------------------------------------------------------------------------

def test_a_label_edit_does_not_move_a_past_search(con):
    collection_id = builders.collection(con)
    page = builders.page(con, "town.example/a")
    for cited, rank in ((True, 1), (True, None), (False, 2), (False, None)):
        answer = builders.answer(con, collection_id, 1, "google_ai_overview", "Gardens.")
        builders.source(con, answer, page if cited else builders.page(con, f"other.example/{rank}"))
        if rank:
            builders.organic(con, answer, rank, "town.example/a")

    def quadrants():
        s = seo.searches(con, F)
        return s[["in_top", "cited"]].astype(bool).values.tolist(), s["best_rank"].notna().sum()
    before = quadrants()
    assert before == ([[False, False]] * 4, 0)
    ct.save_label(con, ED, "town.example", "official", HALL)
    assert quadrants() == before
    builders.light_again(con)
    assert sorted(quadrants()[0]) == [[False, False], [False, True], [True, False], [True, True]]


def test_a_prompt_that_becomes_branded_moves_no_figure_until_a_redo(con):
    ask(con, builders.collection(con), f"{ROSE} is calm.", ())
    prompt_id, text = con.execute("SELECT id, text FROM prompts WHERE number = 1").fetchone()
    word = re.escape(max(text.rstrip("?").split(), key=len))
    figures = visible(con, ROSE), qans.prompt_grid(con, F)["branded"].tolist(), windows.setup_changes(con, F, "visibility")
    ct.save_brand(con, ED, "Foo Garden", "own_property", [word])
    assert prompt_id in ct.prompts_naming(con)
    assert qans.prompts(con, F).set_index("number").loc[1, "branded"] == 1            # what is shown without an answer
    assert (visible(con, ROSE), qans.prompt_grid(con, F)["branded"].tolist()) == figures[:2] == ((1, 1), [0])
    own = basis.with_perspective(con, F, "Foo Garden")
    assert len(basis.answers(con, own)) == 1 and len(basis.answers(con, replace(own, branded=1))) == 0
    builders.light_again(con)
    assert visible(con, ROSE) is None and len(basis.answers(con, replace(own, branded=1))) == 1


def test_a_window_counts_the_versions_of_its_citations_and_their_texts(con):
    page, old = builders.page(con, GUIDE, TEXT), builders.page(con, "old.example/a")
    ask(con, builders.collection(con))
    builders.source(con, builders.answer(con, builders.collection(con)), old)
    assert basis.light_versions(con, F) == 1
    ct.save_label(con, ED, "one.example", "official", ROSE)
    con.execute("UPDATE pages SET alias_of = ?, status = 'alias' WHERE id = ?", (page, old))
    light.page(con, page, light.load(con))                    # a citation gets a text that had been read before
    assert basis.light_versions(con, F) == 2
    ct.save_label(con, ED, "two.example", "official", ROSE)
    ask(con, builders.collection(con, "2026-11-10"))          # after the window: the text is read again
    assert basis.light_versions(con, F) == 3


def test_a_page_is_shown_as_the_latest_citation_with_a_text_read_it(con):
    page = builders.page(con, "new.example/products/a", TEXT)
    ask(con, builders.collection(con), cites=("new.example/products/a",))
    last = ask(con, builders.collection(con, "2026-11-04"), cites=("new.example/products/a",))
    con.execute("UPDATE source_light SET text_id = NULL, page_type = 'unknown' WHERE source_id IN "
                "(SELECT id FROM sources WHERE answer_id = ?)", (last,))
    assert basis.page_sites(con, F)[["text_id", "page_type"]].values.tolist() == [[builders.current(con, page), "product"]]


def test_light_settings_are_json_of_what_the_reading_uses(con):
    settings = json.loads(today(con))
    assert set(settings) == {"brands", "labels", "types", "words"}
    assert {b[1] for b in settings["brands"]} == set(ct.brand_names(con))
