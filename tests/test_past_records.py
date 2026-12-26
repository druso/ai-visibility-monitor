"""What was read once stays as it was read: an edit of the brands, labels, site types, page words or rules is for new
records, a deleted brand stays in the past ones, a confirmed false match changes its own record only, and
`rebuild.py light` reads them all again (docs/database.md, "Light analysis"). On SQLite and Postgres."""
import json
import re
import sys
from collections import Counter

import builders
import pytest
from conftest import DATABASES, database

import config
import tick
from analysis import light, mentions
from collection import reading
from common import urls
from dashboard.queries import answers as qans
from dashboard.queries import configuration as qc
from dashboard.queries import metrics as m
from dashboard.queries import quality, seo
from extraction import store
from storage import config_tables as ct
from storage import db, false_matches

ED = "tester"
HALL, ROSE, HIDDEN = "Orchard Hall", "Rosewood Gardens", "Hidden Garden"
F = m.Filters("oxylabs", "2026-11-08", 4)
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
    "a rule": lambda con, mp: mp.setattr(light, "VERSION", light.VERSION + 1),
    "a rule for brands": lambda con, mp: mp.setattr(mentions, "VERSION", mentions.VERSION + 1),
}


@pytest.mark.parametrize("edit", EDITS)
def test_an_edit_changes_no_past_record_and_the_next_answer_has_its_version(con, monkeypatch, edit):
    page = builders.page(con, GUIDE, TEXT)
    old = ask(con, builders.collection(con))
    before, v1 = everything(con), version_of(con, old)
    assert v1 == light.version(con) and all(before[t] for t in before if t != "question_brands")
    EDITS[edit](con, monkeypatch)
    assert everything(con) == before and qc.earlier_settings(con) == int(not edit.startswith("a rule"))
    new = ask(con, builders.collection(con, "2026-11-04"), cites=())
    after = everything(con)
    assert all(set(before[t]) <= set(after[t]) for t in before)
    assert version_of(con, old) == v1 != version_of(con, new) == light.version(con)
    kept = dict(con.execute("SELECT version, config FROM light_versions").fetchall())
    assert kept[light.version(con)] == ct.light_settings(con) and set(kept) == {v1, light.version(con)}
    assert m.light_versions(con, F) == 2 and builders.current(con, page)
    light.rebuild(con)                                                                        # by hand
    assert m.light_versions(con, F) == 1 and qc.earlier_settings(con) == 0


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
    text, before = builders.current(con, page), rows(con, "text_light")
    builders.version(con, page, f"{HIDDEN} only.")                      # fetched again since
    ct.save_brand(con, ED, "Foo Garden", "competitor", ["foo garden"])
    assert reading.read_again(con, everything=True) == {"read": 1}
    assert {r[0] for r in con.execute("SELECT text_id FROM source_light")} == {text}
    assert set(before) <= set(rows(con, "text_light"))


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
    light.rebuild(con)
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
    monkeypatch.setattr(config, "PROVIDERS", [])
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


# ---- A brand that changes sides, or goes ------------------------------------------------------------------------------

def visible(con, brand):
    v = m.visibility(con, F)
    r = v[v["brand"] == brand]
    return tuple(int(x) for x in r[["k", "n"]].iloc[0]) if len(r) else None


def test_a_competitor_that_becomes_ours_is_us_from_the_next_answer_on(con):
    text = f"{ROSE} is calm."
    old = ask(con, builders.collection(con), text, ())
    assert visible(con, m.US) == (0, 1) and visible(con, ROSE) == (1, 1)
    before = everything(con)
    ct.save_brand(con, ED, ROSE, "own_property", next(b["patterns"] for b in ct.brands(con) if b["name"] == ROSE), ROSE)
    assert visible(con, m.US) == (0, 1) and everything(con) == before
    new = ask(con, builders.collection(con, "2026-11-04"), text, ())
    assert visible(con, m.US) == (1, 2) and visible(con, ROSE) == (2, 2)      # the brand itself is shown once
    us = {i: qans.answer(con, F, i)["brands"][0]["us"] for i in (old, new)}
    assert us == {old: False, new: True}
    found = quality.false_matches(con, F)
    assert found[["brand", "kind", "found"]].values.tolist() == [[ROSE, "own_property", 2]]
    light.rebuild(con)
    assert visible(con, m.US) == (2, 2)


def test_a_site_and_a_question_keep_the_side_of_the_day(con):
    con.execute("UPDATE prompts SET text = ? WHERE number = 1", (f"Is {ROSE} worth a visit?",))
    ct.save_label(con, ED, "rosewoodgardens.com", "official", ROSE)
    old = ask(con, builders.collection(con), "Yes.", ("rosewoodgardens.com/a",))
    ct.save_brand(con, ED, ROSE, "own_property", next(b["patterns"] for b in ct.brands(con) if b["name"] == ROSE), ROSE)
    new = ask(con, builders.collection(con, "2026-11-04"), "Yes.", ("rosewoodgardens.com/a",))
    assert dict(con.execute("SELECT answer_id, owner FROM source_details").fetchall()) == {old: "competitor", new: "ours"}
    assert list(m.answers(con, F)["answer_id"]) == [old]
    assert list(m.answers(con, F, branded=1)["answer_id"]) == [new]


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
    first = lambda brand: m.first_mention(con, F, brands=[brand])["k"].iloc[0]   # noqa: E731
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
    light.rebuild(con)
    assert named(con, one) == [ROSE, HIDDEN] and on_page(con, text) == [HALL, HIDDEN]
    assert reading.read_again(con, everything=True) == {"read": 1}
    again = con.execute("SELECT answer_id FROM replies").fetchone()[0]
    assert again != one and named(con, again) == [ROSE, HIDDEN]
    false_matches.confirm(con, ED, "answer", again, HALL, confirmed_=False)
    false_matches.confirm(con, ED, "page", text, ROSE, confirmed_=False)
    assert named(con, again) == before and rows(con, "page_mentions", text) == page_before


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
    light.rebuild(con)
    assert sorted(quadrants()[0]) == [[False, False], [False, True], [True, False], [True, True]]


def test_a_prompt_that_becomes_branded_moves_no_figure_until_a_redo(con):
    ask(con, builders.collection(con), f"{ROSE} is calm.", ())
    prompt_id, text = con.execute("SELECT id, text FROM prompts WHERE number = 1").fetchone()
    word = re.escape(max(text.rstrip("?").split(), key=len))
    figures = visible(con, ROSE), qans.prompt_grid(con, F)["branded"].tolist(), m.setup_changes(con, F, "visibility")
    ct.save_brand(con, ED, "Foo Garden", "own_property", [word])
    assert prompt_id in ct.prompts_naming(con)
    assert qans.prompts(con, F).set_index("number").loc[1, "branded"] == 1            # what is shown without an answer
    assert (visible(con, ROSE), qans.prompt_grid(con, F)["branded"].tolist()) == figures[:2] == ((1, 1), [0])
    own = m.with_perspective(con, F, "Foo Garden")
    assert len(m.answers(con, own)) == 1 and len(m.answers(con, own, branded=1)) == 0
    light.rebuild(con)
    assert visible(con, ROSE) is None and len(m.answers(con, own, branded=1)) == 1


def test_light_settings_are_json_of_what_the_reading_uses(con):
    settings = json.loads(ct.light_settings(con))
    assert set(settings) == {"brands", "labels", "types", "words"}
    assert {b[1] for b in settings["brands"]} == set(ct.brand_names(con))
