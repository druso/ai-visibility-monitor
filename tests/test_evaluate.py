"""The eval runner: cases load and build production's requests, expectations score as documented, and the
runner retries like production, all without the database or the network."""
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

import config
from llm import definitions, evaluate
from tasks import evaluate as runner

ROOT = Path(__file__).parent.parent
ANALYSIS = config.ANALYSES_DIR / "orchard_hall"
V1_VOCAB = {"risks": {"crowds", "price", "touristy", "authenticity", "closures", "booking", "other"},
            "values": {"heritage", "one_of_a_kind", "wellbeing", "origin", "well_kept",
                       "setting", "flexibility"}}
V2_VOCAB = {"risks": {"crowded", "price", "authenticity", "closures", "booking", "other"},
            "values": {"signature", "wellbeing", "nature", "setting",
                       "flexibility"}}


def reply(schema_values, **over):
    """A reply with nothing raised: every value `none`, no risks."""
    data = {"prominence": "key", "sentiment": "positive", "risks": [], "false_matches": [], "missed_brands": [],
            "values": {v: {"stance": "none", "quote": ""} for v in schema_values}}
    data.update(over)
    return data


def test_every_case_loads_and_builds_a_request():
    cases = evaluate.load_cases(ANALYSIS / "eval")
    assert len(cases) >= 3 and len({c["id"] for c in cases}) == len(cases)
    d = definitions.load(ANALYSIS)
    vocab = evaluate.vocabulary(d["schema"])
    for c in cases:
        req = evaluate.build_request(d, c)
        assert c["text"][:40] in req["user"] and "{{" not in req["system"] + req["user"]
        assert req["schema"]["properties"]["false_matches"]["items"].get("enum", []) == c["brands_found"]
        for v in (V1_VOCAB, V2_VOCAB):   # every expectation kind is known, whatever the variant
            evaluate.score(c, {"data": None}, v, req["quote_fields"])
        assert vocab   # the current folder has a vocabulary


def case(**expect):
    return {"id": "c", "problem": "P1", "expect": expect}


QF = ["risks.quote", "values.*.quote"]


def test_score_risks_values_and_not_applicable():
    data = reply(V2_VOCAB["values"], risks=[{"risk": "price", "quote": "Rosewood Gardens is cheaper"}],
                 values={**{v: {"stance": "none", "quote": ""} for v in V2_VOCAB["values"]},
                         "nature": {"stance": "negative", "quote": "man-made"}})
    c = case(risks={"present": ["price", "crowded"], "absent": ["booking"]},
             values={"nature": "negative", "signature": "not_none"}, sentiment=["positive", "mixed"])
    rows = {r["field"]: r["ok"] for r in evaluate.score(c, {"data": data}, V2_VOCAB, QF)}
    assert rows == {"risks.price": True, "risks.crowded": False, "risks.booking": True,
                    "values.nature": True, "values.signature": False, "sentiment": True}
    v1 = {r["field"]: r["ok"] for r in evaluate.score(c, {"data": data}, V1_VOCAB, QF)}
    assert v1["risks.crowded"] is None and v1["values.nature"] is None   # n/a for v1


def test_score_attribution_quotes_and_false_matches():
    data = reply(V2_VOCAB["values"], risks=[{"risk": "booking", "quote": "We do advise that you book Rosewood Gardens "
                                                                         "tickets in advance"}],
                 false_matches=["Orchard Hall"])
    c = case(not_quoted=["book Rosewood Gardens tickets"], false_matches=["Orchard Hall"], quotes="first_attempt")
    rows = {r["field"]: r for r in evaluate.score(c, {"data": data, "first_ok": False, "first_error": "x"},
                                                  V2_VOCAB, QF)}
    assert rows["attribution"]["ok"] is False and "book Rosewood Gardens tickets" in rows["attribution"]["got"]
    assert rows["false_matches"]["ok"] is True and rows["quotes"]["ok"] is False
    # no valid reply: every applicable expectation fails
    assert all(r["ok"] is False for r in evaluate.score(c, {"data": None}, V2_VOCAB, QF))


def test_score_missed_brands():
    """Listed names are matched folded and either way round ("Quillibrand Church" counts as Quillibrand)."""
    data = reply(V2_VOCAB["values"], missed_brands=["Quillibrand Church", "Mazeworld (Tollan)"])
    c = case(missed_brands={"present": ["Mazeworld"], "absent": ["Quillibrand", "The Gatehouse"]})
    rows = {r["field"]: r["ok"] for r in evaluate.score(c, {"data": data}, V2_VOCAB, QF)}
    assert rows == {"missed_brands.Mazeworld": True, "missed_brands.Quillibrand": False,
                    "missed_brands.The Gatehouse": True}
    assert all(r["ok"] is False for r in evaluate.score(c, {"data": None}, V2_VOCAB, QF))


class FakeAzure:
    def __init__(self, replies):
        self.replies, self.bodies = list(replies), []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **body):
        self.bodies.append(body)
        data = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        completion = {"choices": [{"message": {"content": json.dumps(data)}, "finish_reason": "stop"}],
                      "usage": {"prompt_tokens": 1000, "completion_tokens": 100}}
        return SimpleNamespace(model_dump=lambda: completion)


def test_run_retries_a_bad_quote_and_writes_the_report(tmp_path, monkeypatch):
    root = tmp_path / "analyses"
    shutil.copytree(ANALYSIS, root / "orchard_hall", ignore=shutil.ignore_patterns("cases"))
    (root / "orchard_hall" / "eval" / "cases").mkdir(parents=True)
    shutil.copy(ANALYSIS / "eval" / "cases" / "p2-booking-guide-pointer.md", root / "orchard_hall" / "eval" / "cases")
    (root / "orchard_hall" / "eval" / "cases.yaml").write_text(
        "- id: p2-booking-guide-pointer\n  problem: P2\n  source: {page: 10}\n"
        "  expect: {risks: {absent: [booking]}, quotes: first_attempt}\n")
    monkeypatch.setattr(definitions, "ROOT", root)
    values = definitions.load(ANALYSIS)["schema"]["properties"]["values"]["properties"]
    bad = reply(values, risks=[{"risk": "booking", "quote": "Tickets sell out weeks ahead every single day"}])
    good = reply(values, prominence="passing", sentiment="neutral")
    cl = FakeAzure([bad, good])
    md, out = runner.run(cl, "orchard_hall", None, runs=1, out_dir=tmp_path / "out", workers=1, log=lambda *_: None)
    assert len(cl.bodies) == 2 and "previous reply to this request was rejected" in \
        cl.bodies[1]["messages"][-1]["content"]
    res = [json.loads(l) for l in (out / "results.jsonl").read_text().splitlines()]
    o = res[0]["outcome"]
    assert o["attempts"] == 2 and o["first_ok"] is False and o["input_tokens"] == 2000
    assert {r["field"]: r["ok"] for r in res[0]["rows"]} == {"risks.booking": True, "quotes": False}
    assert "| P2 | 0% |" in md and (out / "report.md").exists()


def test_a_rate_limit_waits_without_using_an_attempt(monkeypatch):
    from connectors import azure_openai
    monkeypatch.setattr(runner.time, "sleep", lambda s: None)
    values = definitions.load(ANALYSIS)["schema"]["properties"]["values"]["properties"]
    calls = {"n": 0}

    def flaky(**body):
        calls["n"] += 1
        if calls["n"] <= 2:   # what llm.call raises for Azure's HTTP 429
            raise azure_openai.RequestFailed("HTTP 429: exceeded token rate limit")
        return FakeAzure([reply(values)])._create(**body)

    cl = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=flaky)))
    c = evaluate.load_cases(ANALYSIS / "eval", ["p2-booking-guide-pointer"])[0]
    out = runner.run_case(cl, evaluate.build_request(definitions.load(ANALYSIS), c), ["gpt-4.1-mini-global-standard"])
    assert out["attempts"] == 1 and out["first_ok"] and out["rate_waits"] == 2


def test_publish_writes_the_current_versions_pass_rates_and_the_dashboard_reads_them(tmp_path, monkeypatch):
    import config
    from dashboard.queries import analyses as qa, quality as qq
    from storage import config_tables, db
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "geo.db")
    con = db.connect()
    d = definitions.load(ANALYSIS)
    con.execute("INSERT INTO analyses (name, version, is_current, config, prompt, schema) VALUES (?,?,1,'{}','','{}')",
                ("orchard_hall", d["version"]))
    con.commit()
    case_id = evaluate.load_cases(ANALYSIS / "eval")[0]["id"]
    run = tmp_path / "20261113T170706Z"
    run.mkdir()
    rows = [{"field": "prominence", "ok": True}, {"field": "risks.booking", "ok": False}]
    lines = [{"variant": "orchard_hall", "version": d["version"], "case": case_id, "problem": "P1", "run": 1,
              "outcome": {"data": {}, "model": "gpt-4.1-mini-global-standard"}, "rows": rows},
             {"variant": "old", "version": "0fd6046338", "case": case_id, "problem": "P1", "run": 1,
              "outcome": {"data": {}, "model": "gpt-6-luna-global-standard"}, "rows": [{"field": "prominence", "ok": False}]}]
    (run / "results.jsonl").write_text("\n".join(json.dumps(x) for x in lines))
    value = runner.publish(con, "orchard_hall", run, "tester")
    assert value["fields"]["prominence"] == 1.0 and value["fields"]["risks.booking"] == 0.0   # the current one only
    assert qa.evaluated(con, "orchard_hall", "prominence") == 1.0
    assert set(qq.evaluation(con)["current"]) == {True}
    con.execute("UPDATE analyses SET version = 'newer'")   # a new prompt: the evaluation no longer applies
    assert qa.evaluated(con, "orchard_hall", "prominence") is None
    assert con.execute("SELECT editor FROM config_changes WHERE key = 'eval.orchard_hall'").fetchone()[0] == "tester"
    con.execute("UPDATE analyses SET version = 'other'")
    with pytest.raises(ValueError, match="no variant"):
        runner.publish(con, "orchard_hall", run, "tester")
    # an analysis without cases of its own, scored as a variant on orchard_hall's cases
    con.execute("INSERT INTO analyses (name, version, is_current, config, prompt, schema) VALUES (?,?,1,'{}','','{}')",
                ("orchard_hall_luna", "0fd6046338"))
    value = runner.publish(con, "orchard_hall", run, "tester", "orchard_hall_luna")
    assert value["version"] == "0fd6046338" and value["fields"] == {"prominence": 0.0}
    assert con.execute("SELECT 1 FROM config_changes WHERE key = 'eval.orchard_hall_luna'").fetchone()
    con.close()
