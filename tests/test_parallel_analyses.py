"""Two analyses of the same items (docs/llm_analysis.md, "Analyses side by side"): the main-analysis setting
and its readers, the shared readers counting each item once, and a confirmed false match applying to both. On the
fixture of tests/metrics_db.py plus a second analysis, `orchard_hall_luna`, on the same answers."""
import json

import metrics_db
import pandas as pd
import pytest

from dashboard.queries import actions as qa
from dashboard.queries import answers as qans
from dashboard.queries import compare
from dashboard.queries import configuration as qc
from dashboard.queries import metrics as m
from dashboard.queries import quality as qq
from mcpserver import tools
from storage import config_tables

F = m.Filters("oxylabs", "2026-11-08", 4)
LUNA = "orchard_hall_luna"
IDS = {}   # the fixture's answer ids


def add_result(con, analysis, resp, status, prominence, false_matches=(), missed=()):
    job = con.execute("SELECT id FROM jobs ORDER BY id LIMIT 1").fetchone()[0]
    out = {"prominence": prominence, "false_matches": list(false_matches), "missed_brands": list(missed)}
    rid = con.execute("INSERT INTO analysis_results (analysis, version, item_type, response_id, job_id, model, "
                      "status, output) VALUES (?, 'v', 'answer', ?, ?, 'm', ?, ?) RETURNING id",
                      (analysis, resp, job, status, json.dumps(out))).fetchone()[0]
    rows = [(rid, "", 0, "prominence", 0, prominence)]
    rows += [(rid, "false_matches", 0, "", i, b) for i, b in enumerate(false_matches, 1)]
    rows += [(rid, "missed_brands", 0, "", i, b) for i, b in enumerate(missed, 1)]
    con.executemany("INSERT INTO analysis_fields (result_id, record, position, field, n, value) VALUES (?,?,?,?,?,?)",
                    rows)


@pytest.fixture(scope="module")
def con(tmp_path_factory):
    """metrics_db plus `orchard_hall_luna`: a copy of orchard_hall's current definition and report settings, with its
    own results on A1, A2, A6; both analyses list missed brands on A1, and luna flags Rosewood Gardens on A2."""
    c = metrics_db.build(tmp_path_factory.mktemp("p") / "t.db")
    c.execute("DELETE FROM analyses WHERE name = ?", (LUNA,))   # the real folder's, loaded by the build: replaced
    c.execute("DELETE FROM settings WHERE key IN (?, ?)", (f"report.{LUNA}", f"explain.{LUNA}"))
    c.execute("INSERT INTO analyses (name, version, is_current, config, prompt, schema) SELECT ?, version, 1, "
              "config, prompt, schema FROM analyses WHERE name = 'orchard_hall' AND is_current = 1", (LUNA,))
    c.execute("INSERT INTO settings (key, value) SELECT ?, value FROM settings WHERE key = 'report.orchard_hall'",
              (f"report.{LUNA}",))
    ids = {t: c.execute("SELECT id FROM responses WHERE answer_md LIKE ?", (t + "%",)).fetchone()[0]
           for t in ("Visit the Orchard", "Rosewood Gardens is", "The Orchard Hall Nightclub")}
    a1, a2, a6 = ids.values()
    add_result(c, LUNA, a1, "ok", "passing", missed=["Bramble Hollow", "Garden Zeta"])
    add_result(c, LUNA, a2, "ok", "passing", false_matches=["Rosewood Gardens"])
    add_result(c, LUNA, a6, "false_match", "passing", ["Orchard Hall"])
    own = c.execute("SELECT id FROM analysis_results WHERE analysis = 'orchard_hall' AND response_id = ?",
                   (a1,)).fetchone()[0]
    c.executemany("INSERT INTO analysis_fields (result_id, record, position, field, n, value) VALUES (?,?,?,?,?,?)",
                  [(own, "missed_brands", 0, "", 1, "Bramble Hollow")])
    c.execute("UPDATE analysis_results SET version = (SELECT a.version FROM analyses a WHERE a.is_current = 1 "
              "AND a.name = analysis_results.analysis)")   # as stored: the restatus reads the result's own version
    c.commit()
    IDS.update(A1=a1, A2=a2, A6=a6)
    yield c
    c.close()


@pytest.fixture
def main_is(con):
    """Set the main analysis for one test; back to orchard_hall after."""
    def set_(name):
        config_tables.set_setting(con, "test", "main_analysis", name)
    yield set_
    set_("orchard_hall")


def test_the_seed_names_the_first_analysis_with_a_report(con):
    assert config_tables.setting(con, "main_analysis") == "orchard_hall"
    assert config_tables.main_analysis(con) == "orchard_hall"


def test_an_unknown_setting_falls_back_to_the_first_by_name(con, main_is):
    main_is("gone")
    assert config_tables.main_analysis(con) == "orchard_hall"
    with pytest.raises(config_tables.ConfigError):
        config_tables.set_main_analysis(con, "test", "gone")


def test_readers_follow_the_main_analysis(con, main_is):
    assert qa.actions(con, F).attrs["analysis"] == "orchard_hall"
    assert tools.get_analysis(con)["analysis"] == "orchard_hall"
    assert tools.get_overview(con)["main_analysis"] == "orchard_hall"
    key = tools.get_metric(con, "headline_rate", mode="window")
    main_is(LUNA)
    assert qa.actions(con, F).attrs["analysis"] == LUNA
    assert tools.get_analysis(con)["analysis"] == LUNA
    assert tools.get_metric(con, "headline_rate", mode="window") != key   # A1 is key for orchard_hall, passing for luna
    assert tools.get_analysis(con, analysis="orchard_hall")["analysis"] == "orchard_hall"   # still asked by name


def test_shared_readers_read_the_main_analysis_once(con, main_is):
    cand = qc.candidates(con)
    assert cand["name"].tolist() == ["Bramble Hollow"] and cand.iloc[0]["answers"] == 1   # not 2; Garden Zeta is luna's
    weekly = qq.candidates_by_week(con, F)
    assert weekly["answers"].sum() == 1
    flags = qq.false_match_flags(con, F)
    assert flags["analysis"].tolist() == ["orchard_hall"]                              # one row, not one per analysis
    assert m.flagged_false_matches(con, F) == {(IDS["A6"], "Orchard Hall")}       # luna's Rosewood Gardens left out
    assert not any(b["false_match"] for b in qans.answer(con, F, IDS["A2"])["brands"])
    main_is(LUNA)
    assert set(qc.candidates(con)["name"]) == {"Bramble Hollow", "Garden Zeta"}
    assert (IDS["A2"], "Rosewood Gardens") in m.flagged_false_matches(con, F)


def test_a_confirmed_false_match_applies_to_every_analysis(con):
    a1 = IDS["A1"]
    status = lambda: dict(con.execute("SELECT analysis, status FROM analysis_results WHERE response_id = ?",
                                      (a1,)).fetchall())
    assert config_tables.confirm_false_match(con, "test", "answer", a1, "Orchard Hall")
    try:
        assert status() == {"orchard_hall": "false_match", LUNA: "false_match"}
    finally:
        config_tables.confirm_false_match(con, "test", "answer", a1, "Orchard Hall", confirmed=False)
    assert status() == {"orchard_hall": "ok", LUNA: "ok"}


# ---- Compare analyses (dashboard/queries/compare.py) -----------------------------------------------------------------

def test_compare_reads_the_items_both_analysed(con):
    items, fields, others, table = compare.summary(con, F, "orchard_hall", LUNA)
    assert sorted(items["item_id"]) == sorted([IDS["A1"], IDS["A2"]])   # A6 is a false match in both: left out
    assert others == [] and set(table["field"]) == {"prominence", "sentiment", "risks", "values", "false_matches",
                                                    "missed_brands"}
    p = fields["prominence"]
    assert p["agreement"] == 0.5 and p["counts"].set_index("value").loc["passing", ["A", "B"]].tolist() == [1, 2]
    assert p["disagreements"][["item_id", "a", "b"]].values.tolist() == [[IDS["A1"], "key", "passing"]]
    assert p["confusion"].loc["key", "passing"] == 1
    fm = fields["false_matches"]
    assert fm["agreement"] == 0.5 and fm["disagreements"].iloc[0][["a", "b"]].tolist() == [None, "Rosewood Gardens"]
    assert fields["values"]["agreement"] == 1 and fields["risks"]["agreement"] == 1   # neither reply has any
    assert compare.summary(con, F, "orchard_hall", LUNA, engine="gemini")[0]["item_id"].tolist() == [IDS["A2"]]


def test_compare_kinds_on_hand_made_replies():
    risks = {"name": "risks", "kind": "occurrence", "record": "risks", "enum": "risk", "values": ["price", "booking"],
             "quote": "quote"}
    values = {"name": "values", "kind": "stances", "record": "values", "enum": "stance", "keys": ["origin"],
              "quote": "quote"}
    names = {"name": "missed_brands", "kind": "strings", "record": "missed_brands", "field": ""}
    a = {"risks": [{"risk": "price", "quote": "pricey"}], "values": {"origin": {"stance": "positive", "quote": "q1"}},
         "missed_brands": ["Oak Pavilion", "Bramble Hollow"]}
    b = {"risks": [{"risk": "booking", "quote": "book ahead"}],
         "values": {"origin": {"stance": "negative", "quote": "q2"}}, "missed_brands": ["oak pavilion", "Google"]}
    items = pd.DataFrame([{"item_id": 1, "engine": "chatgpt", "item": "x", "page_id": None, "out_a": a, "out_b": b}])
    r = compare.compare_field(items, risks)
    assert r["agreement"] == 0 and r["counts"].set_index("value")[["both", "only A", "only B"]].values.tolist() == \
        [[0, 1, 0], [0, 0, 1]]
    assert r["disagreements"][["key", "quote_a", "quote_b"]].fillna("").values.tolist() == \
        [["price", "pricey", ""], ["booking", "", "book ahead"]]
    r = compare.compare_field(items, values)
    assert r["agreement"] == 0 and r["disagreements"].iloc[0][["a", "quote_a", "b", "quote_b"]].tolist() == \
        ["positive", "q1", "negative", "q2"]
    r = compare.compare_field(items, names)   # "Oak Pavilion" = "oak pavilion" once folded
    assert r["agreement"] == 0 and r["disagreements"].iloc[0][["a", "b"]].tolist() == ["Bramble Hollow", "Google"]


def test_cost_per_item_by_job_key_prefix(con, monkeypatch):
    version = con.execute("SELECT version FROM analyses WHERE name = 'orchard_hall' AND is_current = 1").fetchone()[0]
    jobs = [("orchard_hall:1:h", "gpt-4.1-mini-global-batch", 1, 2000, 100),
            ("orchard_hall:2:h", "gpt-4.1-mini-global-batch", 2, 2200, 100),
            (f"{LUNA}:1:h", "gpt-6-luna-global-standard", 1, 3500, 500)]   # same version: only the prefix tells them
    con.executemany("INSERT INTO jobs (task, item_key, version, status, model, attempts, input_tokens, "
                    "output_tokens) VALUES ('analyse_answer', ?, ?, 'done', ?, ?, ?, ?)",
                    [(k, version, mdl, n, i, o) for k, mdl, n, i, o in jobs])
    try:
        c = compare.cost(con, ("orchard_hall", LUNA)).set_index("analysis")
        assert c.loc["orchard_hall", "items"] == 2 and c.loc[LUNA, "items"] == 1
        assert c.loc["orchard_hall", "input_mean"] == 2100 and c.loc["orchard_hall", "retried"] == 0.5
        assert c.loc[LUNA, "usd_per_item"] == pytest.approx((3500 * 0.10 + 500 * 0.50) / 1e6)
        assert c.loc["orchard_hall", "usd_per_item"] == pytest.approx((2100 * 0.20 + 100 * 0.80) / 1e6)
        monkeypatch.delitem(compare.config.LLM_PRICES, "gpt-6-luna-global-standard")
        c = compare.cost(con, ("orchard_hall", LUNA)).set_index("analysis")
        assert pd.isna(c.loc[LUNA, "usd_per_item"])
    finally:
        con.execute("DELETE FROM jobs WHERE item_key LIKE '%:h'")
        con.commit()


def test_the_page_renders(con, tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    import config
    path = con.execute("PRAGMA database_list").fetchone()[2]
    monkeypatch.setattr(config, "DB_PATH", path)
    monkeypatch.setattr(config, "DATABASE_URL", None)
    script = tmp_path / "page.py"
    script.write_text("from dashboard.queries import metrics as m\nfrom dashboard.views import compare\n"
                      "compare.render(m.Filters('oxylabs', '2026-11-08', 4))\n")
    at = AppTest.from_file(str(script), default_timeout=60).run()
    assert not at.exception and [s.value for s in at.subheader] == ["Cost per item", "Agreement per field"]
    assert at.expander[0].label.startswith("**prominence**: 50% agreement")
    at.radio(key="cmp_type").set_value("page").run()
    assert not at.exception
