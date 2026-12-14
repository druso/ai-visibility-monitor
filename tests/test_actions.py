"""The action rules (dashboard/queries/actions.py) on a hand-made database: each rule fires on its case and not on
its near miss; the score's inputs; stable ids; every rule defined. Run with: DATABASE_URL= .venv/bin/pytest"""
import json
import re

import pytest

import analysis
from dashboard import definitions
from dashboard.queries import actions as qa
from dashboard.queries import metrics as m
from storage import db
from tasks import analyse

# One run (2026-11-02), non-branded prompts 1, 2, 3. Pages and what they test:
#   guide.example/rose      third party, used by 2 answers, names Rosewood Gardens only      -> get_onto_page (gap 1.1)
#   guide.example/once     third party, used by 1 answer, names no brand of ours      -> near miss (min_answers)
#   weather.example/x             institution, used by 2 answers                             -> skipped
#   blog.example/passing   names Orchard Hall, analysis: passing, risk crowded        -> lift_on_page, counter_risk
#   blog.example/key       names Orchard Hall, analysis: key, no risk                  -> neither
#   rosewoodgardens.com/visit    competitor, cited by 2 answers naming Rosewood Gardens first, not us -> displace_competitor
#   orchardhall.com/gone    ours, fetch status gone                                     -> fix_broken_page
#   orchardhall.com/garden     ours, fetched, no question headings, nature = none         -> strengthen_page
#   orchardhalltickets.com  reseller of Orchard Hall                                     -> reseller_cited
# Prompt 2 on chatgpt: 2 answers naming us, citing none of our sites -> own_the_source; on gemini: 1 -> near miss.
# Prompt 3 on AI Overview: 2 searches with orchardhall.com ranked 3rd, not cited -> seo_gap.


@pytest.fixture(scope="module")
def con(tmp_path_factory):
    c = db.connect(tmp_path_factory.mktemp("a") / "t.db")
    db.seed(c)
    analyse.sync_definitions(c)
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
        c.execute("INSERT INTO sources (response_id, source_type, page_id, rank) VALUES (?, 'cited', ?, ?)",
                  (resp, pid, rank))

    pages = {u: page(u, t, s) for u, t, s in (
        ("guide.example/rose", "# Gardens\n\nRosewood Gardens is lovely.", "ok"),
        ("guide.example/once", "# Gardens\n\nRoses everywhere.", "ok"),
        ("weather.example/x", "# Weather\n\nWindy.", "ok"),
        ("blog.example/passing", "# Gardens\n\nRosewood Gardens. Also the Orchard Hall.", "ok"),
        ("blog.example/key", "# Gardens\n\nThe Orchard Hall is the best.", "ok"),
        ("rosewoodgardens.com/visit", "# Visit\n\nRosewood Gardens.", "ok"),
        ("orchardhall.com/gone", None, "gone"),
        ("orchardhall.com/garden", "# The garden\n\nOrchard Hall garden.", "ok"),
        ("orchardhalltickets.com/x", "# Tickets\n\nOrchard Hall tickets.", "ok"))}
    a = {
        "1c": answer(1, "chatgpt", "Rosewood Gardens first, then the Orchard Hall."),
        "1g": answer(1, "gemini", "Rosewood Gardens is calm."),
        "1o": answer(1, "google_ai_mode", "Rosewood Gardens is good."),
        "2c1": answer(2, "chatgpt", "The Orchard Hall is famous."),
        "2c2": answer(2, "chatgpt", "Try the Orchard Hall."),
        "2g": answer(2, "gemini", "The Orchard Hall is near the station."),
        "3a1": answer(3, "google_ai_overview", "Walled gardens are many."),
        "3a2": answer(3, "google_ai_overview", "Walled gardens abound."),
    }
    for k in ("1c", "1g"):
        cite(a[k], pages["guide.example/rose"])
        cite(a[k], pages["weather.example/x"], 2)
        cite(a[k], pages["blog.example/passing"], 3)
        cite(a[k], pages["blog.example/key"], 4)
        cite(a[k], pages["orchardhall.com/gone"], 5)
    cite(a["1o"], pages["guide.example/once"])
    for k in ("1g", "1o"):
        cite(a[k], pages["rosewoodgardens.com/visit"], 6)
    cite(a["1c"], pages["orchardhall.com/garden"], 7)
    cite(a["1c"], pages["orchardhalltickets.com/x"], 8)
    cite(a["2g"], pages["orchardhall.com/garden"])        # our site cited for prompt 2 on another engine: refresh
    for k in ("3a1", "3a2"):
        c.execute("INSERT INTO organic_results (response_id, rank, url, url_key, domain) VALUES "
                  "(?, 3, 'https://www.orchardhall.com/', 'orchardhall.com/', 'orchardhall.com')", (a[k],))
    job = c.execute("INSERT INTO jobs (task, item_key, version) VALUES ('analyse_page', 'k', 'v') RETURNING id"
                    ).fetchone()[0]

    def result(url, rows):
        vid = c.execute("SELECT current_version_id FROM pages WHERE id = ?", (pages[url],)).fetchone()[0]
        rid = c.execute("INSERT INTO analysis_results (analysis, version, item_type, version_id, job_id, model, "
                        "status, output) VALUES ('orchard_hall', 'v', 'page', ?, ?, 'm', 'ok', '{}') RETURNING id",
                        (vid, job)).fetchone()[0]
        for record, pos, field, value in rows:
            c.execute("INSERT INTO analysis_fields (result_id, record, position, field, n, value) VALUES "
                      "(?, ?, ?, ?, 0, ?)", (rid, record, pos, field, value))

    result("blog.example/passing", [("", 0, "prominence", "passing"), ("risks", 1, "risk", "crowded"),
                                    ("risks", 1, "quote", "always busy")])
    result("blog.example/key", [("", 0, "prominence", "key")])
    result("orchardhall.com/garden", [("", 0, "prominence", "key"), ("values", 0, "nature.stance", "none"),
                                  ("values", 0, "wellbeing.stance", "positive")])
    c.commit()
    analysis.apply_config(c)
    yield c
    c.close()


F = m.Filters("oxylabs", "2026-11-08", 4)


def fired(con, f=F):
    df = qa.actions(con, f)
    def subject(r):
        return {"page": r["url"], "domain": r["domain"], "prompt": f"#{r['number']} {r['engine']}"}[r["subject"]]
    return df, {(r["rule"], subject(r)) for _, r in df.iterrows()}


def test_each_rule_fires_on_its_case_only(con):
    df, got = fired(con)
    assert got == {
        ("get_onto_page", "https://guide.example/rose"),
        ("lift_on_page", "https://blog.example/passing"),
        ("counter_risk", "https://blog.example/passing"),
        ("displace_competitor", "https://rosewoodgardens.com/visit"),
        ("fix_broken_page", "https://orchardhall.com/gone"),
        ("strengthen_page", "https://orchardhall.com/garden"),
        ("reseller_cited", "orchardhalltickets.com"),
        ("own_the_source", "#2 chatgpt"),
        ("seo_gap", "#3 google_ai_overview"),
    }
    assert df.attrs["analysis"] == "orchard_hall"


def test_scores_and_details(con):
    df, _ = fired(con)
    n = len(m.answers(con, F))   # 8 answers, all non-branded and done
    get = df[df["rule"] == "get_onto_page"].iloc[0]
    assert (get["gap"], get["influence"], get["answers"], get["type"]) == (1.1, round(2 / n, 3), 2, "earned")
    assert get["score"] == pytest.approx(1.0 * 2 / n * 1.1 * 1.0, abs=1e-4)
    assert "Rosewood Gardens" in get["detail"] and get["prompts"] == [1]
    risk = df[df["rule"] == "counter_risk"].iloc[0]
    assert "crowded" in risk["title"] and "always busy" in risk["detail"]
    own = df[df["rule"] == "own_the_source"].iloc[0]
    assert own["type"] == "refresh" and own["answers"] == 2 and "gemini" in own["detail"]
    strong = df[df["rule"] == "strengthen_page"].iloc[0]
    assert strong["gap"] == 0.6 and "nature (none)" in strong["detail"] and "question headings" in strong["detail"]
    assert list(df["score"]) == sorted(df["score"], reverse=True)


def test_ids_are_stable_across_windows(con):
    a, _ = fired(con)
    b, _ = fired(con, m.Filters("oxylabs", "2026-11-08", 2))
    assert set(a["id"]) == set(b["id"]) and a["id"].is_unique


def test_settings_change_the_rules(con):
    before = con.execute("SELECT value FROM settings WHERE key = 'actions'").fetchone()[0]
    con.execute("UPDATE settings SET value = ? WHERE key = 'actions'",
                (json.dumps({"min_answers": 3, "levers": {"reseller_cited": 0}}),))
    try:
        df, got = fired(con)
        assert {r for r, _ in got} == {"fix_broken_page", "strengthen_page", "reseller_cited"}   # need no minimum
        assert df.loc[df["rule"] == "reseller_cited", "score"].iloc[0] == 0
    finally:
        con.execute("UPDATE settings SET value = ? WHERE key = 'actions'", (before,))


def test_a_perspective_outside_the_analysis_turns_its_rules_off(con):
    df, got = fired(con, m.with_perspective(con, F, "The Gatehouse"))
    assert df.attrs["analysis"] is None
    assert not {r for r, _ in got} & {"lift_on_page", "counter_risk"}
    assert ("get_onto_page", "https://blog.example/key") in got   # names Orchard Hall, not The Gatehouse


def test_evidence_lists_the_answers_and_what_they_cite(con):
    df, _ = fired(con)
    get = df[df["rule"] == "get_onto_page"].iloc[0]
    ev = qa.evidence(con, get["response_ids"], get["page_id"], None)
    assert len(ev) == 2 and set(ev["url"]) == {"https://guide.example/rose"}
    own = df[df["rule"] == "own_the_source"].iloc[0]
    assert set(qa.evidence(con, own["response_ids"])["brands"]) == {"Orchard Hall"}


def test_every_rule_is_defined():
    assert set(qa.RULES) == set(definitions.RULES) == set(qa.STEPS)
    for d in definitions.RULES.values():
        assert d.name and d.short and d.full
    from storage import config_tables
    assert set(qa.RULES) == set(config_tables.ACTION_DEFAULTS["levers"])


# ---- Configuration and Data quality reads (queries/configuration.py, quality.py) on the same fixture ----------------

from dashboard.queries import configuration as qc   # noqa: E402
from dashboard.queries import quality as qq          # noqa: E402


def test_patterns_are_tested_before_saving(con):
    r = qc.test_patterns(con, ["rosewood gardens"], current="Rosewood Gardens")
    assert r["before"] == r["matched"] and r["rows"].empty          # same patterns: nothing changes
    r = qc.test_patterns(con, ["rosewood gardens is"], current="Rosewood Gardens")
    assert r["matched"]["answer"] < r["before"]["answer"] and set(r["rows"]["change"]) == {"removed"}
    r = qc.test_patterns(con, ["walled gardens"])
    assert r["before"] is None and r["matched"]["answer"] == 2 and set(r["rows"]["change"]) == {"matched"}
    with pytest.raises(Exception):
        qc.test_patterns(con, ["(unclosed"])


def test_brand_candidates_skip_tracked_brands(con):
    rid = con.execute("SELECT id FROM analysis_results WHERE item_type = 'page' ORDER BY id LIMIT 1").fetchone()[0]
    for n, name in enumerate(("Bramble Hollow", "Rosewood Gardens", "Bramble Hollow "), 1):
        con.execute("INSERT INTO analysis_fields (result_id, record, position, field, n, value) VALUES "
                    "(?, 'missed_brands', 0, '', ?, ?)", (rid, n, name))
    try:
        cand = qc.candidates(con)
        assert cand["name"].tolist() == ["Bramble Hollow"] and cand.iloc[0]["pages"] == 2
        assert re.search(qc.suggest_pattern("Glass Dome"), "the glass  dome")
    finally:
        con.execute("DELETE FROM analysis_fields WHERE record = 'missed_brands'")


def test_unlabelled_domains_and_prompts(con):
    un = qc.unlabelled(con)
    assert "guide.example" in set(un["domain"]) and "orchardhall.com" not in set(un["domain"])
    p = qc.prompts(con)
    assert len(p) == 20 and {"weight", "active", "analyses"} <= set(p.columns)


def test_data_quality_reads(con):
    by = qq.answers_by_engine(con, F).set_index("engine")
    assert by.loc["google_ai_overview", "done"] == 2 and by.loc["google_ai_overview", "no source"] == 2
    fm = qq.false_matches(con, F).set_index("brand")
    assert fm.loc["Rosewood Gardens", "found"] == 3 and fm["flagged"].sum() == 0 and fm["confirmed"].sum() == 0
    assert qq.false_match_flags(con, F).empty
    s = qq.scraping(con)
    assert "orchardhall.com" in set(s["domain"]) and "gone 1" in s.set_index("domain").loc["orchardhall.com", "statuses"]
    assert qq.evaluation(con).empty and qq.llm_jobs(con)["jobs"].sum() == 1   # the fixture's one job
