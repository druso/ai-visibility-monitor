"""The dashboard's statistics (figures/stats.py) and metrics (figures/metrics.py) on the hand-made
database of tests/metrics_db.py, whose every numerator and denominator is counted there; and the definitions'
coverage. Run with: .venv/bin/pytest"""
import json
from dataclasses import replace

import builders
import metrics_db
from storage import db, false_matches
from conftest import DATABASES, database
import pytest
import worlds

from figures import basis, definitions, metrics, stats, windows

# ---- stats ---------------------------------------------------------------------------------------------------------


def test_wilson_known_values():
    p, lo, hi = stats.wilson(5, 10)
    assert (p, round(lo, 4), round(hi, 4)) == (0.5, 0.2366, 0.7634)
    assert [round(x, 4) for x in stats.wilson(0, 10)] == [0.0, 0.0, 0.2775]
    assert [round(x, 4) for x in stats.wilson(10, 10)] == [1.0, 0.7225, 1.0]
    assert stats.wilson(0, 0) == (None, None, None)
    with pytest.raises(ValueError):
        stats.wilson(3, 2)


def test_change_needs_significance_and_30_answers():
    assert round(stats.two_proportion_p(60, 100, 40, 100), 4) == 0.0047
    assert stats.change(stats.rate(60, 100), stats.rate(40, 100)) == "up"
    assert stats.change(stats.rate(40, 100), stats.rate(60, 100)) == "down"
    assert stats.change(stats.rate(52, 100), stats.rate(48, 100)) is None          # not significant
    assert stats.change(stats.rate(29, 29), stats.rate(0, 100)) is None            # n < 30
    assert stats.change(stats.rate(30, 30), None) is None
    assert stats.change(stats.rate(30, 30), stats.rate(30, 30)) is None            # no variance


def test_windows_are_whole_iso_weeks():
    w = stats.window("2026-11-04", 4)                  # a Wednesday
    assert (w.start, w.end) == ("2026-10-12", "2026-11-08")
    assert stats.previous(w) == stats.window("2026-10-11", 4)
    assert (stats.previous(w).start, stats.previous(w).end) == ("2026-09-14", "2026-10-11")
    assert stats.week_label("2026-11-08") == "2026-W45" and w.label == "4 wk to 2026-W45"


# ---- The fixture database (tests/metrics_db.py) -------------------------------------------------------------------

@pytest.fixture(scope="module", params=DATABASES)
def con(request, tmp_path_factory):
    """The fixture database; on Postgres, built in SQLite and copied there (as export.py to-postgres does)."""
    c = metrics_db.build(tmp_path_factory.mktemp("m") / "t.db")
    if request.param == "sqlite":
        yield c
        c.close()
        return
    with database("postgres", None) as pg:
        db.copy(c, pg)
        c.close()
        yield pg


F = basis.Filters("oxylabs", "2026-11-08", 4)


def row(df, **match):
    for k, v in match.items():
        df = df[df[k] == v]
    assert len(df) == 1, df
    return df.iloc[0]


def kn(r):
    return int(r["k"]), int(r["n"])


def test_ai_answer_rate_counts_done_of_done_and_no_answer_all_prompts(con):
    assert kn(metrics.ai_answer_rate(con, F).iloc[0]) == (5, 6)      # A1 A2 A3 A6 B1 of those + A4; A5 failed, X1 outside


def test_visibility_excludes_branded_prompts_and_false_matches(con):
    v = metrics.visibility(con, F)
    assert kn(row(v, brand=basis.US)) == (2, 4)                     # A1 A2 of A1 A2 A3 A6
    assert kn(row(v, brand="Orchard Hall")) == (2, 4)            # A6 is a false match
    assert kn(row(v, brand="Rosewood Gardens")) == (2, 4)
    assert kn(row(v, brand="Hidden Garden")) == (1, 4)
    by = metrics.visibility(con, F, by=("engine",), brands=[basis.US])
    assert kn(row(by, engine="chatgpt")) == (1, 2) and kn(row(by, engine="gemini")) == (1, 2)


def test_an_unconfirmed_flag_changes_no_figure(con):
    a6 = response(con, "The Orchard Hall Nightclub")
    assert false_matches.confirm(con, "test", "answer", a6, "Orchard Hall", confirmed_=False)
    try:
        assert kn(row(metrics.visibility(con, F), brand="Orchard Hall")) == (3, 4)     # A6 counts: the flag is an alert
        assert basis.flagged_false_matches(con, F)
    finally:   # the fixture is shared
        false_matches.confirm(con, "test", "answer", a6, "Orchard Hall")


def test_filters_narrow_the_base_set(con):
    f = basis.Filters("oxylabs", "2026-11-08", 4, engines=("gemini",))
    assert kn(row(metrics.visibility(con, f), brand=basis.US)) == (1, 2)
    assert metrics.visibility(con, basis.Filters("brightdata", "2026-11-08", 4), brands=[basis.US])["n"].sum() == 0
    nxt = basis.Filters("oxylabs", "2026-11-15", 1)                 # the week of X1 only
    assert kn(row(metrics.visibility(con, nxt), brand=basis.US)) == (1, 1)


def test_first_mention(con):
    fm = metrics.first_mention(con, F)
    assert kn(row(fm, brand=basis.US)) == (1, 4)                    # A1 (A6's first brand is a false match)
    assert kn(row(fm, brand="Rosewood Gardens")) == (1, 4)            # A2


def test_share_of_voice_counts_us_once(con):
    sov = metrics.share_of_voice(con, F)
    assert kn(row(sov, brand=basis.US)) == (2, 5)                   # units: us A1 A2, Rosewood A1 A2, Hidden A3
    assert kn(row(sov, brand="Rosewood Gardens")) == (2, 5)


def test_headline_rate_and_coverage(con):
    assert kn(metrics.headline_rate(con, F, "orchard_hall").iloc[0]) == (1, 2)    # A1 key, of A1 A2 (A6 not ok)
    assert metrics.coverage(con, F, "orchard_hall") == {
        "answers": 4, "needed": 2, "analysed": 2, "states": {"done": 2}, "declined_on": {},   # A1 A2 A3 A6 answered
        "other_version": 0, "out_of_step": 0}                                         # A6: confirmed false
    with pytest.raises(ValueError):
        metrics.headline_rate(con, F, "nope")


def test_citation_metrics(con):
    assert kn(metrics.domain_citation_rate(con, F).iloc[0]) == (1, 2)            # A1, of A1 A2
    assert kn(metrics.citation_share(con, F).iloc[0]) == (1, 3)                  # orchardhall.com of 3 sites
    assert kn(metrics.brand_supporting_citation_rate(con, F).iloc[0]) == (1, 2)  # A2's guide page names us


def test_compare_and_trend(con):
    c = windows.compare(metrics.visibility, con, F, key_cols=["brand"], brands=[basis.US])
    r = row(c, brand=basis.US)
    assert kn(r) == (2, 4) and r["prev_n"] == 0 and r["change"] is None and r["small"]
    t = windows.trend(metrics.visibility, con, basis.Filters("oxylabs", "2026-11-15", 2), brands=[basis.US])
    assert t[["week", "k", "n"]].values.tolist() == [["2026-11-02", 2, 4], ["2026-11-09", 3, 5]]


def test_the_trend_of_a_share_has_a_zero_for_a_brand_not_named_in_a_week(con):
    """Nor in a week without answers: Rosewood Gardens is named in the second of these three only. In the third it is 0
    of the brands named then."""
    weeks = ["2026-10-26", "2026-11-02", "2026-11-09"]
    t = windows.trend(metrics.share_of_voice, con, basis.Filters("oxylabs", "2026-11-15", 1), since=weeks[0])
    for brand, counts in (("Rosewood Gardens", [(0, 0), (2, 5), (0, 1)]), (basis.US, [(0, 0), (2, 5), (1, 1)])):
        assert t[t["brand"] == brand][["week", "k", "n"]].values.tolist() == [[w, *c] for w, c in zip(weeks, counts)]


def test_annotations_include_analysis_versions(con):
    con.execute("INSERT INTO annotations (date, engine, text) VALUES ('2026-11-04', 'chatgpt', 'model change')")
    a = windows.annotations(con)
    assert set(a["kind"]) == {"note", "analysis"} and "model change" in set(a["text"])


def test_every_metric_has_a_definition():
    assert set(metrics.METRICS) == set(definitions.METRICS)
    for d in definitions.METRICS.values():
        assert d.short and d.full and d.numerator and d.denominator and d.prompts
    assert definitions.tooltip("wilson")
    with pytest.raises(KeyError):
        definitions.tooltip("nope")


# ---- The page queries (figures/answers, analyses, sources, seo) on the same fixture ----------------------

from figures import analyses as qa   # noqa: E402
from figures import answers as qans  # noqa: E402
from llm import flatten   # noqa: E402
from figures import seo, sources as qs   # noqa: E402
from operations import quality   # noqa: E402


def response(con, text_start):
    return con.execute("SELECT id FROM answers WHERE answer_md LIKE ?", (text_start + "%",)).fetchone()[0]


def test_fields_follow_the_schema_shape():
    schema = json.loads((definitions_root() / "orchard_hall" / "schema.json").read_text())
    kinds = {f["name"]: f["kind"] for f in flatten.fields(schema)}
    assert kinds == {"prominence": "enum", "sentiment": "enum", "risks": "occurrence", "values": "stances",
                     "false_matches": "strings", "missed_brands": "strings"}
    risks = next(f for f in flatten.fields(schema) if f["name"] == "risks")
    assert (risks["enum"], risks["quote"]) == ("risk", "quote")


def definitions_root():
    import config
    return config.ANALYSES_DIR


def test_distribution_counts_ok_results_only(con):
    d = qa.distribution(con, F, "orchard_hall", "", "prominence", values=["key", "one_of_many", "passing"])
    assert d.set_index("value")[["k", "n"]].to_dict("index") == {
        "key": {"k": 1, "n": 2}, "one_of_many": {"k": 0, "n": 2}, "passing": {"k": 1, "n": 2}}
    assert qa.analysed(con, F, "orchard_hall") == 2
    assert qa.evaluated(con, "orchard_hall", "prominence") is None


def test_prompt_grid_and_answer(con):
    g = qans.prompt_grid(con, F)
    r = g[(g["number"] == 1) & (g["engine"] == "chatgpt")].iloc[0]
    assert (int(r["k"]), int(r["n"]), r["first_brand"]) == (1, 2, "Orchard Hall")   # A1 named, A3 not
    a = qans.answer(con, F, response(con, "The Orchard Hall Nightclub"))
    assert a["brands"] == [] and a["false_matches"] == ["Orchard Hall"]
    a1 = qans.answer(con, F, response(con, "Visit the Orchard Hall"))
    assert set(a1["sources"]["owner"]) == {"ours", "competitor"} and a1["previous_id"] is None



def test_search_finds_words_in_the_window(con):
    """FTS5 on SQLite, answer_tsv on Postgres: the same answers, matches in bold."""
    hits = qans.search(con, F, '"Rosewood Gardens"')
    assert sorted(hits["answer_id"]) == sorted([response(con, "Visit the Orchard Hall"), response(con, "Rosewood Gardens is")])
    assert all("**" in s for s in hits["snippet"])

    def found(words):
        return sorted(qans.search(con, F, words)["answer_id"])
    visit, rose, hidden, club = (response(con, t) for t in ("Visit the Orchard Hall", "Rosewood Gardens is",
                                                            "The Hidden Garden", "The Orchard Hall Nightclub"))
    assert found('"Nightclub Ohio"') == [] and found("Nightclub Ohio") == [club]      # a phrase, or two words
    assert found("Orchard -Rosewood") == [club] and found("Nightclub OR Hidden") == sorted([hidden, club])
    assert found("Orchard bigger OR visit -Ohio") == sorted([visit, rose])
    assert found("Marlow") == []                                                        # a branded prompt's answer


def test_sources_and_seo(con):
    mix = qs.mix(con, F)
    assert set(mix["group"]) == {"ours", "competitor", "other"} and abs(mix.groupby("engine")["share"].sum() - 1).max() < 1e-9
    pages = qs.top_pages(con, F, analysis="orchard_hall")
    assert pages.iloc[0]["answers"] == 1 and "headline" in pages.columns
    assert qs.fetched(con, F) == {"pages": 3, "fetched": 1}
    assert set(qs.gap_matrix(con, F)["brand"]) == {"Orchard Hall"}
    s = seo.searches(con, F)
    assert len(s) == 1 and not s.iloc[0]["cited"] and not s.iloc[0]["in_top"]   # A4: no AI Overview


# ---- Examples (figures/evidence.py) on the same fixture -----------------------------------------------------

from figures import evidence as ev   # noqa: E402


def test_brand_examples_match_the_metric(con):
    named = ev.brand_answers(con, F, basis.US, "named")
    assert sorted(named["answer_id"]) == sorted([response(con, "Visit the Orchard Hall"),
                                                    response(con, "Rosewood Gardens is calmer")])
    assert row(named, answer_id=response(con, "Visit the Orchard Hall"))["brands"] == "Orchard Hall → Rosewood Gardens"
    assert len(ev.brand_answers(con, F, basis.US, "not_named")) == 2              # A3, and A6 (a false match)
    assert list(ev.brand_answers(con, F, "Rosewood Gardens", "first")["number"]) == [1]
    assert kn(metrics.brand_rate(con, F, basis.US, by=()).iloc[0]) == kn(row(metrics.visibility(con, F), brand=basis.US))
    assert kn(metrics.brand_rate(con, F, basis.US, "first", by=()).iloc[0]) == (1, 4) == \
        kn(row(metrics.first_mention(con, F), brand=basis.US))


def test_field_examples_with_their_quotes(con):
    key = ev.field_items(con, F, "orchard_hall", "", "prominence", "key")
    assert list(key["answer_id"]) == [response(con, "Visit the Orchard Hall")]
    assert kn(metrics.field_rate(con, F, "orchard_hall", "", "prominence", "key", by=()).iloc[0]) == (1, 2)
    a1 = con.execute("SELECT output_id FROM current_outputs WHERE answer_id = ?",
                     (response(con, "Visit the Orchard Hall"),)).fetchone()[0]
    builders.fields(con, a1, [("risks", 1, "risk", 0, "crowds"), ("risks", 1, "quote", 0, "very busy"),
                              ("risks", 2, "risk", 0, "price"), ("risks", 2, "quote", 0, "pricey")])
    con.commit()
    crowds = ev.field_items(con, F, "orchard_hall", "risks", "risk", "crowds", "quote")
    assert list(crowds["quote"]) == ["very busy"]                             # the quote of the same entry
    assert ev.field_items(con, F, "orchard_hall", "risks", "risk", "crowds", "quote", item_type="page").empty


def test_an_answer_whose_roles_are_unknown_is_in_no_citation_figure(con):
    """Its pages count neither as cited nor as not cited: it leaves the numerator and the denominator."""
    from analysis import light
    rid = response(con, "Rosewood Gardens is calmer")   # A2: cites the guide that names us
    assert kn(metrics.domain_citation_rate(con, F).iloc[0]) == (1, 2)
    try:
        con.execute("UPDATE sources SET role = NULL WHERE answer_id = ?", (rid,))
        con.execute("UPDATE answers SET not_told = ? WHERE id = ?", ('["cited", "listed"]', rid))
        light.answers(con, [rid], light.load(con))
        assert kn(metrics.domain_citation_rate(con, F).iloc[0]) == (1, 1) and kn(metrics.citation_share(con, F).iloc[0]) == (1, 2)
        assert kn(metrics.brand_supporting_citation_rate(con, F).iloc[0]) == (0, 1)
        assert "guide.example" not in set(qs.top_domains(con, F)["domain"]) and ev.citations(con, F, "supporting").empty
        q = quality.answers_by_engine(con, F).set_index("engine")["no source"]
        assert (q["gemini"], q["chatgpt"]) == (1, 2)   # A6 and A3, B1 really have none; A2 isn't counted
    finally:   # the fixture is shared
        con.rollback()
    assert kn(metrics.domain_citation_rate(con, F).iloc[0]) == (1, 2)


def test_citation_examples(con):
    ours = ev.citations(con, F, "ours")
    assert list(ours["domain"]) == ["orchardhall.com"] and list(ours["number"]) == [1]
    assert kn(metrics.citation_rate(con, F, "ours", role="cited", by=()).iloc[0]) == \
           kn(metrics.domain_citation_rate(con, F).iloc[0])
    assert kn(metrics.citation_rate(con, F, "supporting").iloc[0]) == \
        kn(metrics.brand_supporting_citation_rate(con, F).iloc[0])
    assert set(ev.citations(con, F, "supporting")["domain"]) == {"guide.example"}
    assert ev.citations(con, F, "domain", "example").empty                    # a subdomain is a site of its own
    assert len(ev.citations(con, F, "domain", "guide.example")) == 1
    page = int(ours["page_id"].iloc[0])
    assert len(ev.citations(con, F, "page", page)) == 1
    t = windows.trend(metrics.citation_rate, con, F, scope="ours")
    assert t[["week", "k", "n"]].values.tolist()[-1] == ["2026-11-02", 1, 2]


# ---- A brand's perspective -------------------------------------------------------------------------------------------

def test_a_brands_perspective(con):
    own = basis.with_perspective(con, F, "Orchard Hall")
    assert basis.us(own) == "Orchard Hall" and basis.us(F) == basis.US
    assert kn(row(metrics.visibility(con, own), brand="Orchard Hall")) == (2, 4)        # A6 still a false match
    assert basis.US not in set(metrics.visibility(con, own)["brand"])
    # The Gatehouse: named nowhere; the prompts naming it (none here) are its branded ones, so B1's prompt (naming
    # Orchard Hall) joins the base set; share of voice: it against the competitors only (Orchard Hall left out).
    rt = basis.with_perspective(con, F, "The Gatehouse")
    assert kn(row(metrics.visibility(con, rt, brands=["The Gatehouse"]), brand="The Gatehouse")) == (0, 5)
    sov = metrics.share_of_voice(con, rt)
    assert set(sov["n"]) == {3}                                                  # Rosewood A1 A2, Hidden A3
    # Our other brands get no share of voice from a perspective (Orchard Hall is named in 4 of these answers).
    assert "Orchard Hall" not in set(sov["brand"])
    asked = metrics.share_of_voice(con, rt, brands=("The Gatehouse", "Orchard Hall", "Rosewood Gardens"))
    assert list(asked["brand"]) == ["Rosewood Gardens", "The Gatehouse"] and (asked["k"] <= asked["n"]).all()
    assert basis.answers(con, replace(rt, branded=1)).empty
    assert len(basis.answers(con, replace(own, branded=1))) == 1                      # B1
    assert metrics.coverage(con, own, "orchard_hall")["needed"] == 2                    # A6: confirmed false
    with pytest.raises(ValueError):
        basis.with_perspective(con, F, "Nope")


def test_the_perspective_selector_opens_on_the_default(con, monkeypatch):
    options, default = basis.perspective_options(con)
    assert default is None and options[:3] == [None, "Orchard Hall", "Ember Restaurant"]   # own first, then by name
    worlds.opens_on(monkeypatch, "River Cabins")
    options, default = basis.perspective_options(con)
    assert default == "River Cabins" and options[:3] == ["River Cabins", None, "Orchard Hall"]
    assert len(options) == len(set(options)) == 9
    worlds.opens_on(monkeypatch, "Rosewood Gardens")
    with pytest.raises(ValueError, match="the default perspective 'Rosewood Gardens' is a competitor"):
        basis.perspective_options(con)


def test_the_landing_page_counts(con):
    from operations import status as ops
    p = ops.project(con)
    assert p["ours"][0] == "Orchard Hall" and "Granary Restaurant" in p["ours"] and p["prompts"] == 20
    assert (p["collections"], p["answers"], p["fetched"]) == (2, 6, 1)


def test_the_flags_to_review_list_each_flag_with_its_confirmation(con):
    from operations import quality
    flags = quality.false_match_flags(con, F)
    assert list(flags[["item_type", "brand", "confirmed", "by"]].itertuples(index=False, name=None)) == \
        [("answer", "Orchard Hall", True, "test")]
    fm = quality.false_matches(con, F).set_index("brand")
    assert fm.loc["Orchard Hall", "flagged"] == 1 and fm.loc["Orchard Hall", "confirmed"] == 1


# ---- Dashboard correctness: LLM figures per perspective, coverage ----------------------------------------------------

NEXT = basis.Filters("oxylabs", "2026-11-15", 1)   # the week of X1 ("The Orchard Hall."); previous: A1 A2 A3 A6's week


def test_a_significant_drop_reads_negative():
    """Streamlit colours a delta red only when its text starts with '-'."""
    from dashboard.views import common as c
    assert c.delta_text({"change": "down", "rate": 0.40, "prev_rate": 0.45}).startswith("-5 pts")
    assert c.delta_text({"change": "up", "rate": 0.50, "prev_rate": 0.45}).startswith("+5 pts")
    assert c.delta_text({"change": None, "rate": 0.5, "prev_rate": 0.1}) is None


def test_compare_keeps_brands_of_either_window(con):
    v = windows.compare(metrics.visibility, con, NEXT, key_cols=["brand"])
    rose = row(v, brand="Rosewood Gardens")                            # named last week only
    assert kn(rose) == (0, 1) and (rose["prev_k"], rose["prev_n"]) == (2, 4)
    assert set(v["brand"]) == {basis.US, "Orchard Hall", "Rosewood Gardens", "Hidden Garden"}
    prev = basis.Filters("oxylabs", "2026-11-08", 1)
    assert row(windows.compare(metrics.visibility, con, prev, key_cols=["brand"]), brand="Rosewood Gardens")["prev_n"] == 0
    sov = windows.compare(metrics.share_of_voice, con, NEXT, key_cols=["brand"])
    assert kn(row(sov, brand="Rosewood Gardens")) == (0, 1) and row(sov, brand="Rosewood Gardens")["prev_k"] == 2


def test_share_metrics_have_no_interval_nor_arrow(con):
    sov = metrics.share_of_voice(con, F)
    assert sov["lo"].isna().all() and sov["hi"].isna().all()
    assert metrics.citation_share(con, F)["lo"].isna().all()
    assert windows.compare(metrics.share_of_voice, con, NEXT, key_cols=["brand"])["change"].isna().all()
    assert windows.trend(metrics.citation_share, con, NEXT)["lo"].isna().all()
    assert metrics.visibility(con, F)["lo"].notna().all()


def test_share_of_voice_lists_every_brand_asked(con):
    sov = metrics.share_of_voice(con, F, brands=("Rosewood Gardens", "Timber Maze"))
    assert kn(row(sov, brand="Timber Maze")) == (0, 5) and kn(row(sov, brand="Rosewood Gardens")) == (2, 5)


def test_citation_figures_follow_the_perspective(con):
    hb = basis.with_perspective(con, F, "River Cabins")              # B1 is non-branded here; it cites nothing
    assert kn(metrics.domain_citation_rate(con, hb).iloc[0]) == (0, 2)  # orchardhall.com is not River Cabins's site
    assert kn(metrics.citation_share(con, hb).iloc[0]) == (0, 3)
    assert kn(metrics.brand_supporting_citation_rate(con, hb).iloc[0]) == (0, 2)   # the guide names Orchard Hall only
    own = basis.with_perspective(con, F, "Orchard Hall")
    assert kn(metrics.domain_citation_rate(con, own).iloc[0]) == (1, 2)
    assert kn(metrics.brand_supporting_citation_rate(con, own).iloc[0]) == (1, 2)


def test_a_confirmed_false_match_on_a_page_counts_nowhere(con):
    from figures import evidence as ev
    from figures import sources as qs
    vid = con.execute("SELECT current_text_id FROM pages WHERE url = 'https://guide.example/x'").fetchone()[0]
    assert basis.versions_naming_us(con, F, [vid]) == {vid}
    false_matches.confirm(con, "test", "page", vid, "Orchard Hall")
    try:
        assert kn(metrics.brand_supporting_citation_rate(con, F).iloc[0]) == (0, 2)
        assert basis.versions_naming_us(con, F, [vid]) == set() and basis.page_mentions(con, [vid]).empty
        assert ev.citations(con, F, "supporting").empty
        assert row(qs.top_pages(con, F), url="https://guide.example/x")["names_us"] == 0
    finally:   # the fixture is shared
        false_matches.confirm(con, "test", "page", vid, "Orchard Hall", confirmed_=False)
    assert len(ev.citations(con, F, "supporting")) == 1


def test_an_analysis_applies_only_under_a_perspective_it_is_about(con):
    assert metrics.analysis_about(con, "orchard_hall") == ["Orchard Hall"]
    assert metrics.analysis_applies(con, F, "orchard_hall")
    assert metrics.analysis_applies(con, basis.with_perspective(con, F, "Orchard Hall"), "orchard_hall")
    assert not metrics.analysis_applies(con, basis.with_perspective(con, F, "River Cabins"), "orchard_hall")


def test_coverage_captions_say_what_is_read(monkeypatch):
    from dashboard.views import common as c
    monkeypatch.setattr(c, "q", lambda fn, *a, **kw: ["Orchard Hall"])   # analysis_about, without a database
    cov = {"answers": 319, "needed": 261, "analysed": 261, "states": {"done": 261}, "declined_on": {}, "other_version": 0,
           "out_of_step": 0}
    assert c.coverage_caption("orchard_hall", cov) == ("261 answers naming Orchard Hall need this analysis (of 319 "
                                                      "answers to non-branded prompts): all done.")
    assert c.coverage_caption("orchard_hall", {**cov, "states": {"done": 200, "due": 61}}).endswith("200 done, 61 due.")
    assert c.page_coverage_caption("orchard_hall", {**cov, "needed": 1}).startswith(
        "1 cited page naming Orchard Hall needs this analysis")
    assert c.coverage_caption("orchard_hall", {**cov, "answers": 1, "needed": 1}).startswith(
        "1 answer naming Orchard Hall needs this analysis (of 1 answer to")
