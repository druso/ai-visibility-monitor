"""The LLM analysis pipeline on the queue (tasks/analyse.py, tasks/llm.py) and its storage, with canned replies.
On a temporary SQLite database. Run with:  .venv/bin/pytest"""
import pytest

import config
from conftest import DATABASES, database, external
from storage import alerts, config_tables, db, retries

HEADER = "number,group_code,group_name,text,external_id,analyses\n"


@pytest.fixture
def prompts_file(tmp_path, monkeypatch):
    path = tmp_path / "prompts.csv"
    monkeypatch.setattr(config, "PROMPTS_FILE", path)
    return path


def switches(con):
    return sorted((r[0], r[1]) for r in con.execute(
        "SELECT p.number, a.analysis FROM prompt_analyses a JOIN prompts p ON p.id = a.prompt_id"))


def test_csv_seeds_prompts_and_switches_of_an_empty_table_only(tmp_path, prompts_file, monkeypatch):
    for name in ("orchard_hall", "other"):
        shutil.copytree(config.ANALYSES_DIR / "orchard_hall", tmp_path / "analyses" / name)
    monkeypatch.setattr(config, "ANALYSES_DIR", tmp_path / "analyses")
    prompts_file.write_text(HEADER + "1,A,G,First?,,orchard_hall\n2,A,G,Second?,,orchard_hall; other\n3,A,G,Third?,,\n")
    con = db.connect(tmp_path / "t.db")
    assert db.seed(con) == 3
    assert switches(con) == [(1, "orchard_hall"), (2, "orchard_hall"), (2, "other")]
    assert {r[0] for r in con.execute("SELECT since FROM prompt_analyses")} == {config_tables.today()}
    # The database is the source of truth once it has prompts: a CSV edit doesn't apply.
    con.execute("DELETE FROM prompt_analyses WHERE analysis = 'other'")
    prompts_file.write_text(HEADER + "1,A,G,First?,,orchard_hall\n2,A,G,Second?,,orchard_hall;other\n"
                            "3,A,G,Third?,,orchard_hall\n4,A,G,Fourth?,,orchard_hall\n")
    assert db.seed(con) == 0
    assert switches(con) == [(1, "orchard_hall"), (2, "orchard_hall")]


def test_prompts_csv_switches_orchard_hall_on_everywhere():
    rows = config_tables.read_prompts_file(config.PROMPTS_FILE)
    assert len(rows) == 20 and all(r["analyses"] == ["orchard_hall"] for r in rows)


# ---- The pipeline, with canned replies ---------------------------------------------------------------------------

import copy
import gzip
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import jobqueue
import tasks  # noqa: F401  (registers the queue tasks)
import tick
from analysis import mentions
from common.brands import brand_mentions, load_brands
from tasks import analyse, llm

ANALYSES = config.ANALYSES_DIR
FIX = json.loads((Path(__file__).parent / "fixtures" / "llm" / "orchard_hall_answer.json").read_text())
TEXT, REPLY = FIX["text"], FIX["reply"]          # names Orchard Hall, Rosewood Gardens, Ashby Botanic Park
H = analyse.answer_hash(TEXT)                   # the answer part of TEXT's job keys
OTHER = "Rosewood Gardens has a rose walk and a hedge labyrinth."


@pytest.fixture(params=DATABASES)
def con(request, tmp_path):
    with database(request.param, tmp_path / "t.db") as c:
        db.seed(c)
        c.execute("DELETE FROM prompt_analyses")   # the CSV switched every prompt on from today; tests set their own
        analyse.sync_definitions(c, ANALYSES)
        yield c


def add_run(con, run_date, status="done"):
    return con.execute("INSERT INTO runs (run_date, provider, started_at, status) VALUES (?, 'oxylabs', ?, ?) "
                       "RETURNING id", (run_date, run_date + "T00:00:00+00:00", status)).fetchone()[0]


def add_answer(con, run, prompt_number, text, status="done", engine="google_ai_overview"):
    pid = con.execute("SELECT id FROM prompts WHERE number = ?", (prompt_number,)).fetchone()[0]
    rid = con.execute("INSERT INTO responses (run_id, prompt_id, engine, location, status, answer_md, extracted_hash) "
                      "VALUES (?, ?, ?, 'US', ?, ?, 'h1') RETURNING id", (run, pid, engine, status, text)).fetchone()[0]
    mentions.mentions(con, [rid])
    con.commit()
    return rid


def add_page(con, url, text, cited_by, role="cited", alias_of=None):
    """A page with one fetched version, cited by answer cited_by. Returns the version id."""
    page = con.execute("INSERT INTO pages (url_key, url, domain, first_seen, alias_of) VALUES (?, ?, 'a.eu', "
                       "'2026-11-10', ?) RETURNING id", (url, url, alias_of)).fetchone()[0]
    vid = con.execute("INSERT INTO page_versions (page_id, fetched_at, content_hash, title, word_count, text_md, "
                      "route) VALUES (?, '2026-11-11', ?, 'Gardens', ?, ?, 'direct') RETURNING id",
                      (page, url, len(text.split()), text)).fetchone()[0]
    con.execute("UPDATE pages SET current_version_id = ? WHERE id = ?", (vid, page))
    for h in brand_mentions(text, load_brands(con)):
        con.execute("INSERT INTO page_mentions (version_id, brand_id, first_pos, first_char, mention_count) "
                    "VALUES (?,?,?,?,?)", (vid, h["brand_id"], h["first_pos"], h["first_char"], h["count"]))
    rank = con.execute("SELECT COUNT(*) FROM sources WHERE response_id = ?", (cited_by,)).fetchone()[0] + 1
    con.execute("INSERT INTO sources (response_id, role, page_id, rank) VALUES (?,?,?,?)",
                (cited_by, role, page, rank))
    con.commit()
    return vid


def switch_on(con, numbers, since):
    for n in numbers:
        con.execute("INSERT INTO prompt_analyses (prompt_id, analysis, since) SELECT id, 'orchard_hall', ? FROM prompts "
                    "WHERE number = ? ON CONFLICT DO NOTHING", (since, n))
    con.commit()


def swept(con, task="analyse_answer"):
    jobqueue.sweep(con, task)
    return sorted(r[0] for r in con.execute("SELECT item_key FROM jobs WHERE task = ? AND status = 'queued'", (task,)))


def due(con):
    """The jobs' waits are over."""
    con.execute("UPDATE jobs SET run_after = NULL")
    con.commit()


def completion(reply, tokens=(100, 50)):
    return {"choices": [{"message": {"content": json.dumps(reply)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": tokens[0], "completion_tokens": tokens[1]}}


class FakeAzure:
    """The bits of the OpenAI client the tasks use. reply(body) -> the reply dict for a request body."""

    def __init__(self, reply):
        self.reply, self.bodies, self.files_store, self.deleted = reply, [], {}, []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
        self.files = SimpleNamespace(create=self._file_create, content=self._file_content, delete=self._file_delete)
        self.batches = SimpleNamespace(create=self._batch_create, retrieve=self._batch_retrieve)
        self.status = "completed"
        self.create_error = None   # an exception batches.create raises
        self.batch_errors = None   # the batch's `errors` when retrieved
        self.line_status = lambda custom_id: 200   # an output line's HTTP status

    def _create(self, **body):
        self.bodies.append(body)
        return SimpleNamespace(model_dump=lambda: completion(self.reply(body)))

    def _file_create(self, file, purpose):
        external("azure upload")
        fid = f"file-{len(self.files_store) + 1}"
        self.files_store[fid] = file[1].decode()
        return SimpleNamespace(id=fid)

    def _file_content(self, fid):
        external("azure download")
        return SimpleNamespace(text=self.files_store[fid])

    def _file_delete(self, fid):
        external("azure delete")
        self.deleted.append(fid)

    def _batch_create(self, input_file_id, endpoint, completion_window):
        external("azure batch create")
        if self.create_error:
            raise self.create_error
        self.batch_input = input_file_id
        self.n_batches = getattr(self, "n_batches", 0) + 1
        return SimpleNamespace(id=f"batch-{self.n_batches}", status="validating")

    def _batch_retrieve(self, batch_id):
        external("azure batch poll")
        out = []
        for line in self.files_store[self.batch_input].splitlines():
            req = json.loads(line)
            self.bodies.append(req["body"])
            status = self.line_status(req["custom_id"])
            body = completion(self.reply(req["body"])) if status == 200 else {"error": {"message": "server busy"}}
            out.append(json.dumps({"custom_id": req["custom_id"], "response": {"status_code": status, "body": body}}))
        self.files_store["file-out"] = "\n".join(out)
        return SimpleNamespace(id=batch_id, status=self.status, output_file_id="file-out", error_file_id=None,
                               input_file_id=self.batch_input, request_counts=None, errors=self.batch_errors)


@pytest.fixture
def fake(monkeypatch):
    holder = FakeAzure(lambda body: REPLY)
    for name in analyse.ITEM_TASKS.values():
        monkeypatch.setitem(jobqueue.TASKS[name], "setup", lambda: holder)
    return holder


def test_sweep_follows_trigger_switch_and_its_date(con):
    old, new = add_run(con, "2026-11-01"), add_run(con, "2026-11-12")
    a = add_answer(con, new, 1, TEXT)                     # Orchard Hall, prompt switched on, after the switch
    add_answer(con, new, 2, OTHER)                        # no Orchard Hall: not triggered
    add_answer(con, new, 3, TEXT)                         # prompt 3 not switched on
    add_answer(con, old, 1, TEXT)                         # before the switch: only a backfill takes it
    switch_on(con, [1, 2], "2026-11-10")
    assert swept(con) == [f"orchard_hall:{a}:{H}"]
    v = con.execute("SELECT version FROM jobs").fetchone()[0]
    assert v == analyse.definition(con, "orchard_hall")["version"]


def test_answers_wait_for_their_run(con):
    run = add_run(con, "2026-11-12")
    add_answer(con, run, 1, TEXT)
    pending = add_answer(con, run, 2, TEXT, status="pending")
    switch_on(con, [1, 2], "2026-11-10")
    assert swept(con) == []
    con.execute("UPDATE responses SET status = 'done' WHERE id = ?", (pending,))
    assert len(swept(con)) == 2


def test_stopper_vetoes(con, tmp_path):
    folder = tmp_path / "analyses" / "orchard_hall"
    shutil.copytree(ANALYSES / "orchard_hall", folder)
    text = (folder / "analysis.yaml").read_text().replace("# stopper:", "stopper:").replace(
        "#   brands: [The Gatehouse]", "  brands: [Rosewood Gardens]")
    (folder / "analysis.yaml").write_text(text)
    assert analyse.sync_definitions(con, tmp_path / "analyses") == {"orchard_hall": "new"}
    run = add_run(con, "2026-11-12")
    add_answer(con, run, 1, TEXT)                         # names Rosewood Gardens too: stopped
    only = add_answer(con, run, 2, "The Orchard Hall is near the station.")
    switch_on(con, [1, 2], "2026-11-10")
    assert swept(con) == [f"orchard_hall:{only}:{analyse.answer_hash('The Orchard Hall is near the station.')}"]


def test_backfill_takes_earlier_items_once(con):
    old, new = add_run(con, "2026-10-25"), add_run(con, "2026-11-12")
    a_old = add_answer(con, old, 1, TEXT)
    a_new = add_answer(con, new, 1, TEXT)
    add_answer(con, old, 3, TEXT)                         # prompt 3 not switched on
    switch_on(con, [1], "2026-11-10")
    assert swept(con) == [f"orchard_hall:{a_new}:{H}"]
    d = analyse.definition(con, "orchard_hall")
    found = analyse.backfill_items(con, "answer", d, date_from="2026-10-01")
    assert found == {"new": [f"orchard_hall:{a_old}:{H}"], "failed": [], "older": []}   # the new one has a job
    assert analyse.backfill(con, d, "2026-10-01", dry_run=True)["analyse_answer"]["new"] == 1
    assert analyse.backfill(con, d, "2026-10-01")["analyse_answer"] == {"new": 1, "failed": 0, "older": 0}
    assert analyse.backfill_items(con, "answer", d) == {"new": [], "failed": [], "older": []}
    p3 = con.execute("SELECT id FROM prompts WHERE number = 3").fetchone()[0]
    assert len(analyse.backfill_items(con, "answer", d, prompt_ids=[p3], date_to="2026-10-31")["new"]) == 1


def test_switch_on_and_off(con):
    pids = [r[0] for r in con.execute("SELECT id FROM prompts WHERE number IN (1, 2)")]
    con.execute("DELETE FROM prompt_analyses")
    assert config_tables.switch_analysis(con, "tests", "orchard_hall", pids, True) == 2
    assert config_tables.switch_analysis(con, "tests", "orchard_hall", pids, True) == 0
    assert {r[0] for r in con.execute("SELECT since FROM prompt_analyses")} == {config_tables.today()}
    assert config_tables.switch_analysis(con, "tests", "orchard_hall", pids[:1], False) == 1


def test_an_answer_is_analysed_again_when_its_text_changes_not_its_sources(con):
    run = add_run(con, "2026-11-12")
    a = add_answer(con, run, 1, TEXT)
    switch_on(con, [1], "2026-11-10")
    h1 = analyse.answer_hash(TEXT)
    assert swept(con) == [f"orchard_hall:{a}:{h1}"]
    con.execute("UPDATE responses SET extracted_hash = 'h2'")       # re-extracted, only the sources changed
    assert swept(con) == [f"orchard_hall:{a}:{h1}"]
    con.execute("UPDATE responses SET extracted_hash = 'h3', answer_md = ?", (TEXT + " More.",))
    assert swept(con) == sorted([f"orchard_hall:{a}:{h1}", f"orchard_hall:{a}:{analyse.answer_hash(TEXT + ' More.')}"])


def test_sql_md5_matches_python(con):
    assert con.execute("SELECT md5(?)", ("Orcherd hall",)).fetchone()[0] == db.md5("Orcherd hall")


def test_old_answer_keys_are_moved_once_and_nothing_is_queued_again(con):
    run = add_run(con, "2026-11-12")
    a = add_answer(con, run, 1, TEXT)
    b = add_answer(con, run, 2, TEXT)
    switch_on(con, [1, 2], "2026-11-10")
    v = analyse.current(con, "answer")["orchard_hall"]["version"]
    # Jobs under the old key: keyed on extracted_hash; b's is of an older extraction (history, left alone).
    con.execute("INSERT INTO jobs (task, item_key, version, status) VALUES ('analyse_answer', ?, ?, 'done')",
                (f"orchard_hall:{a}:h1", v))
    con.execute("INSERT INTO jobs (task, item_key, version, status) VALUES ('analyse_answer', ?, ?, 'done')",
                (f"orchard_hall:{b}:h0", v))
    con.execute("DELETE FROM scheduler_state WHERE task = ?", (analyse.KEYS_STATE,))
    con.commit()
    assert analyse.migrate_answer_keys(con) == 1
    keys = {r[0] for r in con.execute("SELECT item_key FROM jobs")}
    assert keys == {f"orchard_hall:{a}:{analyse.answer_hash(TEXT)}", f"orchard_hall:{b}:h0"}
    assert swept(con) == [f"orchard_hall:{b}:{analyse.answer_hash(TEXT)}"]   # only b, whose job was of another text
    assert analyse.migrate_answer_keys(con) == 0                             # once


def test_pages_cited_by_switched_on_prompts(con):
    run = add_run(con, "2026-11-12")
    a = add_answer(con, run, 1, OTHER)                   # the citing answer needs no Orchard Hall itself
    b = add_answer(con, run, 3, OTHER)                   # prompt 3 not switched on
    switch_on(con, [1], "2026-11-10")
    long_text = TEXT + "\n\n" + "More words here. " * 20
    v1 = add_page(con, "https://a.eu/1", long_text, a)
    add_page(con, "https://a.eu/2", long_text, b)                       # cited by a prompt that is off
    add_page(con, "https://a.eu/3", "Orchard Hall, briefly.", a)         # too few words
    add_page(con, "https://a.eu/4", OTHER + " More words here." * 20, a)  # no Orchard Hall
    add_page(con, "https://a.eu/5", long_text, a, role="listed")  # only listed
    add_page(con, "https://a.eu/6", long_text, a, alias_of=1)           # an alias
    page1 = con.execute("SELECT page_id FROM page_versions WHERE id = ?", (v1,)).fetchone()[0]
    assert swept(con, "analyse_page") == [f"orchard_hall:{page1}:{v1}"]


def test_a_video_is_analysed_when_only_its_aliases_are_cited(con):
    """Its text is kept under the clean address, cited or not. A redirect's target still has to be cited itself."""
    run = add_run(con, "2026-11-12")
    a, b = (add_answer(con, run, n, OTHER) for n in (1, 3))
    switch_on(con, [1], "2026-11-10")
    text = TEXT + "\n\n" + "More words here. " * 20
    keys = []
    for i, (route, answer) in enumerate((("oxylabs_youtube", a), ("oxylabs_youtube", b), ("direct", a))):
        vid = add_page(con, f"https://a.eu/{i}", text, a, role="listed")
        page = con.execute("SELECT page_id FROM page_versions WHERE id = ?", (vid,)).fetchone()[0]
        con.execute("UPDATE page_versions SET route = ? WHERE id = ?", (route, vid))
        add_page(con, f"https://a.eu/{i}?t=10", text, answer, alias_of=page)
        keys.append(f"orchard_hall:{page}:{vid}")
    assert swept(con, "analyse_page") == keys[:1]


def test_contexts(con):
    run = add_run(con, "2026-11-12")
    a = add_answer(con, run, 1, TEXT)
    ctx = analyse.context(con, "answer", a)
    assert ctx["brands_found_list"] == ["Orchard Hall", "Rosewood Gardens", "Ashby Botanic Park"]
    assert ctx["brands_found"] == "Orchard Hall, Rosewood Gardens, Ashby Botanic Park"
    assert ctx["engine"] == "google_ai_overview" and ctx["run_date"] == "2026-11-12" and ctx["provider"] == "oxylabs"
    req = analyse.build_request(con, analyse.definition(con, "orchard_hall"), "answer", a)
    assert req["user"].startswith('Content: AI answer to the question "')
    assert req["schema"]["properties"]["false_matches"]["items"]["enum"] == ctx["brands_found_list"]
    assert req["models"] == {"batch": ["gpt-4.1-mini-global-batch"], "sync": ["gpt-4.1-mini-global-standard"]}
    long = ("Paragraph about gardens. " * 40 + "\n\n") * 200
    cut = analyse.cut(long)
    assert len(cut) <= analyse.PAGE_MAX_CHARS + 10 and cut.endswith("\n\n[cut]") and "\n\n\n" not in cut


def test_good_reply_is_stored_and_flattened(con, fake):
    run = add_run(con, "2026-11-12")
    a = add_answer(con, run, 1, TEXT)
    switch_on(con, [1], "2026-11-10")
    swept(con)
    assert jobqueue.work(con, "analyse_answer", mode="sync")["done"] == 1
    r = con.execute("SELECT * FROM analysis_results").fetchone()
    assert (r["analysis"], r["item_type"], r["response_id"], r["status"], r["model"]) == \
           ("orchard_hall", "answer", a, "ok", "gpt-4.1-mini-global-standard")
    assert json.loads(r["output"]) == REPLY
    fields = {(f["record"], f["position"], f["field"], f["n"]): f["value"]
              for f in con.execute("SELECT * FROM analysis_fields WHERE result_id = ?", (r["id"],))}
    assert fields[("", 0, "prominence", 0)] == "key"
    assert fields[("risks", 1, "risk", 0)] == REPLY["risks"][0]["risk"]
    assert fields[("values", 0, "nature.stance", 0)] == "negative"
    job = con.execute("SELECT * FROM jobs").fetchone()
    assert (job["status"], job["input_tokens"], job["output_tokens"]) == ("done", 100, 50)
    assert job["cost"] == pytest.approx((100 * 0.40 + 50 * 1.60) / 1e6)   # USD: the sync deployment's prices
    # The request: system prompt, the message and the per-item schema.
    body = fake.bodies[0]
    assert body["response_format"]["json_schema"]["strict"] is True
    assert body["messages"][1]["content"].endswith("List in `missed_brands` any other brands the content names.\n")
    # Analysed again (reanalyse after a re-extraction): the row is replaced, not added.
    con.execute("UPDATE responses SET extracted_hash = 'h2'")
    swept(con)
    jobqueue.work(con, "analyse_answer", mode="sync")
    assert con.execute("SELECT COUNT(*) FROM analysis_results").fetchone()[0] == 1
    assert con.execute("SELECT COUNT(DISTINCT result_id) FROM analysis_fields").fetchone()[0] == 1


def test_failed_quote_requeues_with_the_reply_kept(con, fake):
    bad = copy.deepcopy(REPLY)
    bad["values"]["nature"]["quote"] = "It was built by monks in the year 900 as a royal herb garden."
    fake.reply = lambda body: bad if len(body["messages"]) == 2 else REPLY   # fixed once the reason is fed back
    run = add_run(con, "2026-11-12")
    add_answer(con, run, 1, TEXT)
    switch_on(con, [1], "2026-11-10")
    swept(con)
    counts = jobqueue.work(con, "analyse_answer", mode="sync", limit=1)
    assert counts["queued"] == 1
    job = con.execute("SELECT * FROM jobs").fetchone()
    assert job["status"] == "queued" and "values.nature.quote" in job["last_error"]
    assert json.loads(job["rejected"]) == bad
    assert job["input_tokens"] == 100                       # the rejected attempt's tokens count
    assert con.execute("SELECT COUNT(*) FROM analysis_results").fetchone()[0] == 0
    assert not jobqueue.work(con, "analyse_answer", mode="sync")    # it waits first
    due(con)
    assert jobqueue.work(con, "analyse_answer", mode="sync")["done"] == 1
    assert job["last_error"].startswith(llm.REJECTED)
    fed = fake.bodies[-1]["messages"][2]["content"]                 # the reason was fed back, without the marker
    assert fed.startswith("A previous reply to this request was rejected: the quote at values.nature.quote")
    assert con.execute("SELECT attempts FROM jobs").fetchone()[0] == 2


def test_a_request_error_is_not_fed_back_as_a_rejected_reply(con, fake):
    run = add_run(con, "2026-11-12")
    add_answer(con, run, 1, TEXT)
    switch_on(con, [1], "2026-11-10")
    swept(con)
    fake.line_status = lambda custom_id: 500 if custom_id.endswith("-1") else 200   # the first attempt's line errs
    jobqueue.work(con, "analyse_answer", mode="batch")              # submit
    jobqueue.work(con, "analyse_answer", mode="batch")              # collect (the line errs)
    due(con)
    jobqueue.work(con, "analyse_answer", mode="batch")              # resend
    job = con.execute("SELECT * FROM jobs").fetchone()
    assert job["attempts"] == 2 and job["last_error"].startswith("HTTP 500")
    assert jobqueue.work(con, "analyse_answer", mode="batch")["done"] == 1
    assert len(fake.bodies[-1]["messages"]) == 2                    # no "your reply was rejected" for a reply never made
    assert llm.request_body({"system": "s", "user": "u", "name": "n", "schema": {}}, "gpt-4.1-mini-global-batch",
                            "batch expired: x")["messages"][-1]["content"] == "u"


def test_a_false_match_flag_is_an_alert_until_confirmed(con, fake):
    fake.reply = lambda body: {**REPLY, "false_matches": ["Orchard Hall"]}
    run = add_run(con, "2026-11-12")
    rid = add_answer(con, run, 1, TEXT)
    switch_on(con, [1], "2026-11-10")
    swept(con)
    jobqueue.work(con, "analyse_answer", mode="sync")
    assert con.execute("SELECT status FROM analysis_results").fetchone()[0] == "ok"        # flagged, not dropped
    assert config_tables.confirm_false_match(con, "tester", "answer", rid, "Orchard Hall")
    assert con.execute("SELECT status FROM analysis_results").fetchone()[0] == "false_match"
    assert con.execute("SELECT editor FROM config_changes WHERE table_name = 'confirmed_false_matches'").fetchone()
    assert config_tables.confirm_false_match(con, "tester", "answer", rid, "Orchard Hall", confirmed=False)
    assert con.execute("SELECT status FROM analysis_results").fetchone()[0] == "ok"
    assert not config_tables.confirm_false_match(con, "tester", "answer", rid, "Orchard Hall", confirmed=False)


def test_result_status_needs_every_trigger_brand_found_confirmed():
    trigger, found = ["Orchard Hall", "The Gatehouse"], ["Orchard Hall", "The Gatehouse", "Rosewood Gardens"]
    assert config_tables.result_status(trigger, found, {"Orchard Hall"}) == "ok"            # The Gatehouse is real
    assert config_tables.result_status(trigger, found, {"Orchard Hall", "The Gatehouse"}) == "false_match"
    assert config_tables.result_status(trigger, ["Orchard Hall"], {"Orchard Hall"}) == "false_match"
    assert config_tables.result_status([], found, {"Orchard Hall"}) == "ok"                 # trigger: always


def test_batch_submit_poll_collect(con, fake):
    run = add_run(con, "2026-11-12")
    add_answer(con, run, 1, TEXT)
    add_answer(con, run, 2, TEXT)
    switch_on(con, [1, 2], "2026-11-10")
    long_text = TEXT + "\n\n" + "More words here. " * 20
    first = add_page(con, "https://a.eu/1", "An older text of the page.", 1)
    # Its text changed: a second version, so the page id (1) and the version id (2) differ.
    vid = con.execute("INSERT INTO page_versions (page_id, fetched_at, content_hash, word_count, text_md, route) "
                      "SELECT page_id, '2026-11-12', 'h2', ?, ?, route FROM page_versions WHERE id = ? RETURNING id",
                      (len(long_text.split()), long_text, first)).fetchone()[0]
    con.execute("UPDATE pages SET current_version_id = ? WHERE url = 'https://a.eu/1'", (vid,))
    for h in brand_mentions(long_text, load_brands(con)):
        con.execute("INSERT INTO page_mentions (version_id, brand_id, first_pos, first_char, mention_count) "
                    "VALUES (?,?,?,?,?)", (vid, h["brand_id"], h["first_pos"], h["first_char"], h["count"]))
    con.commit()
    swept(con)
    swept(con, "analyse_page")
    fake.status = "in_progress"
    assert jobqueue.work(con, "analyse_answer", mode="batch")["submitted"] == 2
    line = json.loads(fake.files_store["file-1"].splitlines()[0])
    assert line["custom_id"].startswith("job-") and line["body"]["model"] == "gpt-4.1-mini-global-batch"
    assert {r[0] for r in con.execute("SELECT status FROM jobs WHERE task = 'analyse_answer'")} == {"waiting"}
    assert not jobqueue.work(con, "analyse_answer", mode="batch")["done"]     # still running: stays waiting
    fake.status = "completed"
    assert jobqueue.work(con, "analyse_answer", mode="batch")["done"] == 2
    assert con.execute("SELECT COUNT(*) FROM analysis_results WHERE item_type = 'answer'").fetchone()[0] == 2
    assert "file-out" in fake.deleted
    b = con.execute("SELECT * FROM llm_batches WHERE batch_id = 'batch-1'").fetchone()
    assert (b["task"], b["n_jobs"], b["status"]) == ("analyse_answer", 2, "completed") and b["finished_at"]
    assert gzip.decompress(b["input_gz"]).decode().count("custom_id") == 2
    assert gzip.decompress(b["output_gz"]).decode().count('"status_code": 200') == 2
    assert jobqueue.work(con, "analyse_page", mode="batch")["submitted"] == 1
    assert jobqueue.work(con, "analyse_page", mode="batch")["done"] == 1
    r = con.execute("SELECT * FROM analysis_results WHERE item_type = 'page'").fetchone()
    page = con.execute("SELECT page_id FROM page_versions WHERE id = ?", (vid,)).fetchone()[0]
    assert page != vid and r["version_id"] == vid and r["response_id"] is None


def test_new_version_skips_queued_jobs_of_the_old_one(con, tmp_path):
    run = add_run(con, "2026-11-12")
    add_answer(con, run, 1, TEXT)
    switch_on(con, [1], "2026-11-10")
    old = analyse.definition(con, "orchard_hall")["version"]
    swept(con)
    folder = tmp_path / "analyses" / "orchard_hall"
    shutil.copytree(ANALYSES / "orchard_hall", folder)
    (folder / "prompt.md").write_text((folder / "prompt.md").read_text() + "\nBe brief.")
    assert analyse.sync_definitions(con, tmp_path / "analyses") == {"orchard_hall": "new"}
    assert analyse.sync_definitions(con, tmp_path / "analyses") == {"orchard_hall": "unchanged"}
    new = analyse.definition(con, "orchard_hall")["version"]
    current = jobqueue.versions(con, "analyse_answer")   # every analysis's current version
    assert new != old and new in current and old not in current
    swept(con)
    rows = {r["version"]: r["status"] for r in con.execute("SELECT version, status FROM jobs")}
    assert rows == {old: "skipped", new: "queued"}
    # The files changed back to the old content: that version is known, so nothing changes (the app's save stays).
    assert analyse.sync_definitions(con, ANALYSES)["orchard_hall"] == "older"
    assert analyse.definition(con, "orchard_hall")["version"] == new


# ---- Azure's enqueued-token limit ----------------------------------------------------------------------------------

MODEL = "gpt-4.1-mini-global-batch"


@pytest.fixture
def small_limit(monkeypatch):
    """Each request line counts 100 tokens; the deployment takes 250 (two lines)."""
    from connectors import azure_openai
    monkeypatch.setattr(azure_openai, "tokens", lambda text: 100 * max(text.count('"custom_id"'), 1))
    monkeypatch.setitem(config.LLM_BATCH, "enqueued_tokens", {MODEL: 250})


def answers(con, n):
    run = add_run(con, "2026-11-12")
    for i in range(n):
        add_answer(con, run, 1 + i % 2, TEXT, engine=["google_ai_overview", "chatgpt", "gemini"][i // 2])
    switch_on(con, [1, 2], "2026-11-10")
    swept(con)


def statuses(con, task="analyse_answer"):
    return sorted((r[0], r[1]) for r in con.execute("SELECT status, attempts FROM jobs WHERE task = ?", (task,)))


def test_batch_takes_only_what_fits_and_the_rest_waits_without_an_attempt(con, fake, small_limit):
    answers(con, 3)
    # An open batch of the other task on the same deployment holds 200 of the 250.
    con.execute("INSERT INTO jobs (task, item_key, version, status, attempts, external_id) "
                "VALUES ('analyse_page', 'p', 'v', 'waiting', 1, 'batch-p')")
    con.execute("INSERT INTO llm_batches (batch_id, task, model, n_jobs, submitted_at, status, input_gz) "
                "VALUES ('batch-p', 'analyse_page', ?, 2, '2026-11-12', 'in_progress', ?)",
                (MODEL, gzip.compress(b'{"custom_id": 1}\n{"custom_id": 2}\n')))
    con.commit()
    fake.status = "in_progress"
    counts = llm.jobqueue.work(con, "analyse_answer", mode="batch")
    assert counts["deferred"] == 3 and not counts["submitted"] and not getattr(fake, "n_batches", 0)
    assert statuses(con) == [("queued", 0)] * 3                     # no attempt used
    # That batch ended: two of the three fit; the third waits.
    con.execute("UPDATE llm_batches SET status = 'completed' WHERE batch_id = 'batch-p'")
    con.commit()
    counts = jobqueue.work(con, "analyse_answer", mode="batch")
    assert (counts["submitted"], counts["deferred"]) == (2, 1)
    assert statuses(con) == [("queued", 0), ("waiting", 1), ("waiting", 1)]
    assert fake.files_store["file-1"].count("custom_id") == 2
    # Still open: no room yet.
    assert jobqueue.work(con, "analyse_answer", mode="batch")["deferred"] == 1
    # Collected: the room is back and the last one goes.
    fake.status = "completed"
    counts = jobqueue.work(con, "analyse_answer", mode="batch")
    assert (counts["done"], counts["submitted"]) == (2, 1)
    assert statuses(con)[-1] == ("waiting", 1)


def test_a_line_larger_than_the_limit_goes_alone_when_nothing_is_open():
    old = config.LLM_BATCH["chars_per_token"]
    try:
        config.LLM_BATCH["chars_per_token"] = 1.0
        assert llm.pack(["x" * 900, "y"], 250, 250) == 1             # alone, nothing open
        assert llm.pack(["x" * 900, "y"], 200, 250) == 0             # something open: it waits
        assert llm.pack(["x" * 100, "y" * 100, "z" * 100], 250, 250) == 2
    finally:
        config.LLM_BATCH["chars_per_token"] = old


def azure_refusal(text):
    import openai
    httpx = pytest.importorskip("httpx2" if __import__("importlib").util.find_spec("httpx2") else "httpx")
    req = httpx.Request("POST", "https://x.openai.azure.com/openai/v1/batches")
    return openai.BadRequestError("Error code: 400", response=httpx.Response(400, text=text, request=req), body=None)


def test_token_limit_refusal_at_create_waits_without_an_attempt(con, fake):
    answers(con, 2)
    fake.create_error = azure_refusal('{"errors": {"data": [{"code": "token_limit_exceeded", "message": "250K"}]}}')
    counts = jobqueue.work(con, "analyse_answer", mode="batch")
    assert counts["deferred"] == 2 and not counts["failed"]
    assert statuses(con) == [("queued", 0)] * 2
    assert "file-1" in fake.deleted                                 # the uploaded file no batch uses
    # Any other 400 still uses an attempt (and now says why).
    fake.create_error = azure_refusal('{"error": {"code": "invalid_request", "message": "bad line"}}')
    jobqueue.work(con, "analyse_answer", mode="batch")
    job = con.execute("SELECT * FROM jobs WHERE task = 'analyse_answer' ORDER BY id").fetchone()
    assert job["attempts"] >= 1 and "invalid_request" in job["last_error"]


def test_batch_failed_on_the_token_limit_waits_without_an_attempt(con, fake):
    answers(con, 2)
    fake.status = "in_progress"
    assert jobqueue.work(con, "analyse_answer", mode="batch")["submitted"] == 2
    fake.status = "failed"
    fake.batch_errors = SimpleNamespace(data=[SimpleNamespace(code="token_limit_exceeded", message="limit 250K")])
    counts = jobqueue.work(con, "analyse_answer", mode="batch")
    assert counts["deferred"] == 2 and not counts["failed"]
    # released, then submitted again in the same run (the failed batch frees its room)
    assert {a for _, a in statuses(con)} == {1}


def test_refused_batch_is_halved_and_sent_again_at_once(con, fake):
    answers(con, 3)
    fake.status = "in_progress"
    create, sizes = fake.batches.create, []

    def create_small_only(input_file_id, endpoint, completion_window):
        n = fake.files_store[input_file_id].count('"custom_id"')
        sizes.append(n)
        if n > 1:   # Azure counts more than our estimate
            raise azure_refusal('{"errors": {"data": [{"code": "token_limit_exceeded"}]}}')
        return create(input_file_id, endpoint, completion_window)

    fake.batches.create = create_small_only
    counts = jobqueue.work(con, "analyse_answer", mode="batch")
    assert sizes == [3, 1]                                          # halved (3 -> 1), then accepted
    assert (counts["submitted"], counts["deferred"]) == (1, 2)
    assert statuses(con) == [("queued", 0), ("queued", 0), ("waiting", 1)]


def test_a_reply_with_a_broken_escape_is_repaired_before_it_is_stored(con, fake):
    """A page reply held "Mus\\u0000e9e" (meant \\u00e9); Postgres refuses the NUL, which would crash the tick."""
    fake.reply = lambda body: {**REPLY, "missed_brands": ["Mus\x00e9e Rodin", "Schlossgarten K\x00f6ln", "x\x00"]}
    run = add_run(con, "2026-11-12")
    add_answer(con, run, 1, TEXT)
    switch_on(con, [1], "2026-11-10")
    swept(con)
    jobqueue.work(con, "analyse_answer")               # submit the batch
    assert jobqueue.work(con, "analyse_answer")["done"] == 1   # poll and collect
    stored = [r[0] for r in con.execute("SELECT value FROM analysis_fields WHERE record = 'missed_brands' ORDER BY n")]
    assert stored == ["Musée Rodin", "Schlossgarten Köln", "x"]
    assert "\\u0000" not in con.execute("SELECT output FROM analysis_results").fetchone()[0]


# ---- Failure paths ----------------------------------------------------------------------------------------------

def azure_error(cls, status=None):
    import importlib.util
    httpx = pytest.importorskip("httpx2" if importlib.util.find_spec("httpx2") else "httpx")
    req = httpx.Request("GET", "https://x.openai.azure.com/openai/v1/batches/b")
    if status is None:
        return cls(request=req)
    return cls(f"Error code: {status}", response=httpx.Response(status, text="{}", request=req), body=None)


def test_a_poll_timeout_leaves_the_batch_waiting_and_the_task_going(con, fake):
    """P11: one batch that can't be polled doesn't end the task for the tick."""
    import openai
    answers(con, 2)
    fake.status = "in_progress"
    assert jobqueue.work(con, "analyse_answer", mode="batch")["submitted"] == 2
    run = add_run(con, "2026-11-13")
    add_answer(con, run, 1, TEXT, engine="gemini")
    swept(con)
    fake.batches.retrieve = lambda batch_id: (_ for _ in ()).throw(azure_error(openai.APITimeoutError))
    counts = jobqueue.work(con, "analyse_answer", mode="batch")
    assert counts["poll failed"] == 1 and counts["submitted"] == 1 and not counts["stopped"]
    assert statuses(con) == [("waiting", 1)] * 3


def test_a_batch_gone_on_azure_releases_its_jobs(con, fake):
    """E8: a 404 on retrieve releases the batch's jobs (no attempt used) instead of stopping the task forever."""
    import openai
    answers(con, 2)
    fake.status = "in_progress"
    jobqueue.work(con, "analyse_answer", mode="batch")
    retrieve = fake.batches.retrieve
    fake.batches.retrieve = lambda batch_id: (_ for _ in ()).throw(azure_error(openai.NotFoundError, 404)) \
        if batch_id == "batch-1" else retrieve(batch_id)
    counts = jobqueue.work(con, "analyse_answer", mode="batch")
    assert counts["released"] == 2 and counts["submitted"] == 2       # sent again at once, in a new batch
    assert con.execute("SELECT status FROM llm_batches WHERE batch_id = 'batch-1'").fetchone()[0] == "gone"
    assert statuses(con) == [("waiting", 1)] * 2
    assert {r[0] for r in con.execute("SELECT external_id FROM jobs")} == {"batch-2"}
    still_open = con.execute(f"SELECT batch_id FROM llm_batches WHERE status NOT IN "
                             f"({','.join('?' * len(llm.ENDED))})", llm.ENDED).fetchall()
    assert [r[0] for r in still_open] == ["batch-2"]                  # the gone one no longer holds token room


@pytest.mark.parametrize("error", ["connection", "503", "429"])
def test_azure_unavailable_at_submit_uses_no_attempt(con, fake, error):
    import openai
    answers(con, 2)
    fake.create_error = {"connection": lambda: azure_error(openai.APIConnectionError),
                         "503": lambda: azure_error(openai.InternalServerError, 503),
                         "429": lambda: azure_error(openai.RateLimitError, 429)}[error]()
    counts = jobqueue.work(con, "analyse_answer", mode="batch")
    assert counts["deferred"] == 2 and not counts["failed"]
    assert statuses(con) == [("queued", 0)] * 2


def test_an_unexpected_error_in_a_batch_task_releases_the_claim(con, fake, monkeypatch):
    """P10: a bug in the task (not in one item) stops it for the tick without using anyone's attempt."""
    answers(con, 3)
    monkeypatch.setattr(llm, "submit_batches", lambda con, cl, task, jobs: 1 / 0)
    counts = jobqueue.work(con, "analyse_answer", mode="batch")
    assert counts["stopped"] == 1
    assert statuses(con) == [("queued", 0)] * 3


def test_one_item_that_cannot_be_built_or_stored_fails_alone(con, fake, monkeypatch):
    """P10 per item: the others are sent and collected."""
    answers(con, 3)
    ids = [r[0] for r in con.execute("SELECT id FROM jobs WHERE task = 'analyse_answer' ORDER BY id")]
    task = llm.TASKS["analyse_answer"]
    request, store = task["request"], task["store"]
    monkeypatch.setitem(task, "request", lambda con, job: 1 / 0 if job["id"] == ids[0] else request(con, job))
    monkeypatch.setitem(task, "store",
                        lambda con, job, *a: {}["bug"] if job["id"] == ids[1] else store(con, job, *a))
    fake.status = "in_progress"
    jobqueue.work(con, "analyse_answer", mode="batch")
    for _ in range(2):                                              # its other two tries
        due(con)
        jobqueue.work(con, "analyse_answer", mode="batch")
    first = con.execute("SELECT status, last_error FROM jobs WHERE id = ?", (ids[0],)).fetchone()
    assert first["status"] == "failed" and first["last_error"].startswith("request: ZeroDivisionError")
    fake.status = "completed"
    jobqueue.work(con, "analyse_answer", mode="batch")
    second = con.execute("SELECT status, last_error, input_tokens FROM jobs WHERE id = ?", (ids[1],)).fetchone()
    assert second["last_error"].startswith("store: KeyError") and second["input_tokens"] == 100
    assert con.execute("SELECT status FROM jobs WHERE id = ?", (ids[2],)).fetchone()[0] == "done"
    assert con.execute("SELECT COUNT(*) FROM analysis_results WHERE item_type = 'answer'").fetchone()[0] == 1


def test_one_item_prints_the_reply_and_its_status(con, monkeypatch, capsys):
    """llm_analysis.py --item: one sync request, the reply and the status it would be stored with, nothing stored."""
    import llm_analysis
    from connectors import azure_openai

    def reply(body):
        external("azure call")
        return REPLY
    monkeypatch.setattr(azure_openai, "client", lambda: FakeAzure(reply))
    rid = add_answer(con, add_run(con, "2026-11-10"), 1, TEXT)
    llm_analysis.one_item(con, analyse.definition(con, "orchard_hall"), f"a{rid}")
    out = capsys.readouterr().out
    assert "Status if stored: ok" in out and "Tokens: 100 input, 50 output." in out
    assert con.execute("SELECT COUNT(*) FROM analysis_results").fetchone()[0] == 0


# ---- Sync analyses: the pool -------------------------------------------------------------------------------------

import threading
import time

import openai

from llm import definitions

LUNA = "gpt-6-luna-global-standard"


class FakeSync(FakeAzure):
    """A sync deployment: each call takes `delay` seconds; script(body, n) may raise (n: the call's number for that
    item, from 1). Records the calls in flight at each call's start."""

    def __init__(self, delay=0.05, script=None):
        super().__init__(lambda body: REPLY)
        self.delay, self.script, self.lock = delay, script, threading.Lock()
        self.active, self.started, self.per_item = 0, [], {}

    def _create(self, **body):
        item = body["messages"][1]["content"]
        with self.lock:
            self.active += 1
            self.started.append(self.active)
            self.per_item[item] = n = self.per_item.get(item, 0) + 1
        try:
            time.sleep(self.delay)
            if self.script:
                self.script(body, n)
            return super()._create(**body)
        finally:
            with self.lock:
                self.active -= 1


class MainThreadOnly:
    """The connection, asserting every use is on the main thread (the pool's workers must not touch the database)."""

    def __init__(self, con):
        self._con = con

    def __getattr__(self, name):
        assert threading.current_thread() is threading.main_thread(), f"database used from a worker ({name})"
        return getattr(self._con, name)


def status_error(cls, status):
    import importlib.util
    httpx = pytest.importorskip("httpx2" if importlib.util.find_spec("httpx2") else "httpx")
    req = httpx.Request("POST", "https://x.openai.azure.com/openai/v1/chat/completions")
    return cls(f"Error code: {status}", response=httpx.Response(status, text='{"error": "x"}', request=req), body=None)


def add_analysis(con, tmp_path, name, models):
    """A copy of orchard_hall named `name` with these `models`, loaded next to orchard_hall. Returns its definition."""
    root = tmp_path / "analyses"
    if not root.exists():
        shutil.copytree(ANALYSES / "orchard_hall", root / "orchard_hall")
    folder = root / name
    shutil.copytree(ANALYSES / "orchard_hall", folder)
    cfg = (folder / "analysis.yaml").read_text()
    start, end = cfg.index("models:"), cfg.index("quote_fields:")
    lines = "".join(f"  {m}: [{', '.join(v)}]\n" for m, v in models.items())
    (folder / "analysis.yaml").write_text(cfg[:start] + "models:\n" + lines + cfg[end:])
    analyse.sync_definitions(con, root)
    return analyse.definition(con, name)


def switch_all(con, numbers, analyses=("orchard_hall",)):
    for a in analyses:
        for n in numbers:
            con.execute("INSERT INTO prompt_analyses (prompt_id, analysis, since) SELECT id, ?, '2026-11-10' "
                        "FROM prompts WHERE number = ? ON CONFLICT DO NOTHING", (a, n))
    con.commit()


def item_answers(con, n, analyses=("orchard_hall",)):
    """n answers, one per prompt, each text its own ("Item <i>."), switched on for the analyses and swept."""
    run = add_run(con, "2026-11-12")
    for i in range(n):
        add_answer(con, run, i + 1, TEXT + f"\n\nItem {i}.")
    switch_all(con, range(1, n + 1), analyses)
    swept(con)


@pytest.fixture
def sync_fake(monkeypatch):
    holder = FakeSync()
    for name in analyse.ITEM_TASKS.values():
        monkeypatch.setitem(jobqueue.TASKS[name], "setup", lambda: holder)
    monkeypatch.setitem(config.LLM_SYNC, "rate_waits", [0])
    return holder


@pytest.fixture
def luna(con, tmp_path):
    """orchard_hall made sync only, on gpt-6-luna (its batch version replaced)."""
    root = tmp_path / "analyses"
    folder = root / "orchard_hall"
    shutil.copytree(ANALYSES / "orchard_hall", folder)
    cfg = (folder / "analysis.yaml").read_text().replace("  batch: [gpt-4.1-mini-global-batch]\n", "")
    (folder / "analysis.yaml").write_text(cfg.replace("gpt-4.1-mini-global-standard", LUNA))
    analyse.sync_definitions(con, root)
    return analyse.definition(con, "orchard_hall")


def test_the_pool_runs_n_requests_at_once_and_stores_every_result_from_the_main_thread(con, sync_fake, luna):
    full = threading.Event()   # 4 calls in flight at once: until then no call ends, however slowly they are submitted

    def script(body, n):
        if sync_fake.active == 4:
            full.set()
        assert full.wait(5), "the pool never had 4 calls in flight"

    sync_fake.script = script
    item_answers(con, 10)
    counts = jobqueue.work(MainThreadOnly(con), "analyse_answer", workers=4)   # the mode comes from the analysis
    assert max(sync_fake.started) == 4
    assert counts["done"] == 10 and not getattr(sync_fake, "n_batches", 0)
    assert statuses(con) == [("done", 1)] * 10
    assert con.execute("SELECT COUNT(*) FROM analysis_results").fetchone()[0] == 10
    assert {r[0] for r in con.execute("SELECT model FROM jobs")} == {LUNA}
    assert {r[0] for r in con.execute("SELECT input_tokens FROM jobs")} == {100}
    assert not con.execute("SELECT COUNT(*) FROM llm_batches").fetchone()[0]
    # The size by default: config.LLM_SYNC for the deployment.
    assert llm.workers(con, llm.TASKS["analyse_answer"], [luna["version"]]) == 8


def test_a_rate_limit_waits_without_an_attempt_then_releases_the_job_and_shrinks_the_pool(con, sync_fake, luna,
                                                                                          monkeypatch):
    monkeypatch.setitem(config.LLM_SYNC, "grow_after", 2)
    refused = threading.Event()   # item 0's second refusal: the other items' calls wait for it

    def script(body, n):
        content = body["messages"][1]["content"]
        if "Item 0." in content and n <= 2:
            if n == 2:
                refused.set()
            raise status_error(openai.RateLimitError, 429)
        if "Item 1." in content and n == 1:
            raise status_error(openai.RateLimitError, 429)
        if "Item 0." not in content and "Item 1." not in content:
            assert refused.wait(5)

    # The pool's size as the pool sees it, not as the threads happen to overlap: the jobs running right after each
    # claim that filled every free slot (main thread), and None where the refused job is released.
    sizes, claim, release = [], jobqueue.claim, jobqueue.release

    def claim_and_count(con, name, vs, n):
        jobs = claim(con, name, vs, n)
        if jobs and len(jobs) == n:
            sizes.append(con.execute("SELECT COUNT(*) FROM jobs WHERE status = 'running'").fetchone()[0])
        return jobs

    monkeypatch.setattr(jobqueue, "claim", claim_and_count)
    monkeypatch.setattr(jobqueue, "release", lambda con, ids: sizes.append(None) or release(con, ids))
    sync_fake.script = script
    item_answers(con, 16)
    counts = jobqueue.work(con, "analyse_answer", workers=4)
    # Item 1: one refusal, waited out. Item 0: refused again after its wait: released, the pool halves; it ran later.
    assert counts["rate waits"] == 2 and counts["released (rate limit)"] == 1 and counts["pool lowest"] == 2
    assert counts["done"] == 16 and statuses(con) == [("done", 1)] * 16   # neither used an attempt
    before, after = sizes[:sizes.index(None)], sizes[sizes.index(None) + 1:]
    assert set(before) == {4} and after[0] <= 3 and after == sorted(after)   # shrank, then only grew
    assert after[-1] == 4 and all(b - a <= 1 for a, b in zip(after, after[1:]))   # back to full size, one at a time


def test_a_rate_limit_wait_that_would_pass_the_deadline_releases_the_job(con, sync_fake, luna, monkeypatch):
    monkeypatch.setitem(config.LLM_SYNC, "rate_waits", [60])
    sync_fake.script = lambda body, n: (_ for _ in ()).throw(status_error(openai.RateLimitError, 429))
    item_answers(con, 1)
    counts = jobqueue.work(con, "analyse_answer", workers=2, deadline=time.time() + 5)
    assert counts["released (rate limit)"] == 1 and statuses(con) == [("queued", 0)]
    assert len(sync_fake.started) == 1                                   # not claimed again in this run
    # Refused even one at a time after every wait: no more claims either.
    monkeypatch.setitem(config.LLM_SYNC, "rate_waits", [0])
    counts = jobqueue.work(con, "analyse_answer", workers=1)
    assert counts["released (rate limit)"] == 1 and len(sync_fake.started) == 3


def test_a_rejected_reply_and_a_refused_request_use_an_attempt_and_go_to_the_next_model(con, sync_fake, tmp_path):
    other = "gpt-6-luna-2-global-standard"
    add_analysis(con, tmp_path, "orchard_hall_luna", {"sync": [LUNA, other]})
    bad = copy.deepcopy(REPLY)
    bad["values"]["nature"]["quote"] = "It was built by monks in the year 900 as a royal herb garden."
    sync_fake.reply = lambda body: bad if body["model"] == LUNA and "Item 0." in body["messages"][1]["content"] \
        else REPLY

    def script(body, n):
        if body["model"] == LUNA and "Item 1." in body["messages"][1]["content"]:
            raise status_error(openai.BadRequestError, 400)

    sync_fake.script = script
    item_answers(con, 2, analyses=("orchard_hall_luna",))
    counts = jobqueue.work(con, "analyse_answer", workers=2)
    assert counts["queued"] == 2 and not counts["done"]
    jobs = {r["item_key"].split(":")[1]: r for r in con.execute("SELECT * FROM jobs ORDER BY id")}
    first, second = jobs.values()
    assert first["last_error"].startswith(llm.REJECTED) and first["rejected"]
    assert second["last_error"].startswith("HTTP 400") and second["model"] == LUNA
    due(con)
    assert jobqueue.work(con, "analyse_answer", workers=2)["done"] == 2
    assert {(r[0], r[1]) for r in con.execute("SELECT model, attempts FROM jobs")} == {(other, 2)}
    assert "rejected" in sync_fake.bodies[-1]["messages"][-1]["content"] or \
           "rejected" in sync_fake.bodies[-2]["messages"][-1]["content"]   # the reason fed back to the next model


def test_a_stop_finishes_the_calls_in_flight_and_claims_nothing_more(con, sync_fake, luna, monkeypatch):
    handled, late, release = threading.Event(), [], jobqueue.release   # the pool releases the job of the refused call

    def script(body, n):
        if "Item 0." in body["messages"][1]["content"] and n == 1:   # once: claimed again, it would work
            raise status_error(openai.AuthenticationError, 401)
        if not handled.wait(20):   # the good calls end after it, however slow the machine
            late.append(n)

    monkeypatch.setattr(jobqueue, "release", lambda con, ids: (release(con, ids), handled.set())[0])
    sync_fake.script = script
    item_answers(con, 8)
    counts = jobqueue.work(con, "analyse_answer", workers=4)
    assert not late, "the pool didn't handle the 401 within 20 s"
    assert counts["stopped"] == 1 and counts["done"] == 3
    assert statuses(con) == [("done", 1)] * 3 + [("queued", 0)] * 5   # the stopped job used no attempt
    assert len(sync_fake.started) == 4


def test_an_unexpected_error_in_finish_fails_that_job_and_stops_the_task(con, sync_fake, luna, monkeypatch):
    item_answers(con, 6)
    task = llm.TASKS["analyse_answer"]
    store, calls = task["store"], []
    monkeypatch.setitem(task, "store", lambda con, job, *a: calls.append(1) or (
        {}["bug"] if len(calls) == 1 else store(con, job, *a)))
    counts = jobqueue.work(con, "analyse_answer", workers=2)
    assert counts["stopped"] == 1 and counts["failed"] == 1 and counts["done"] == 1
    assert sorted(s for s, _ in statuses(con)) == ["done", "failed"] + ["queued"] * 4


def test_nothing_is_claimed_after_the_deadline_and_the_calls_in_flight_are_stored(con, sync_fake, luna,
                                                                                  monkeypatch):
    clock = [0]   # the queue's clock: the calls themselves move it past the deadline, however long the claim took
    monkeypatch.setattr(jobqueue, "time", SimpleNamespace(time=lambda: clock[0]))
    sync_fake.script = lambda body, n: clock.__setitem__(0, 2)
    item_answers(con, 6)
    counts = jobqueue.work(con, "analyse_answer", workers=2, deadline=1)
    assert counts["done"] == 2
    assert statuses(con) == [("done", 1)] * 2 + [("queued", 0)] * 4
    assert con.execute("SELECT COUNT(*) FROM analysis_results").fetchone()[0] == 2


def test_the_monthly_limit_reached_while_a_call_runs_leaves_no_transaction_open(con, sync_fake, luna, monkeypatch):
    """The first reply reaches the limit, so the pool claims no more and waits for the other call: it has just read
    what was spent, and conftest's no_transaction_while_waiting checks that it waits with no transaction open."""
    waits, again, wait = [], threading.Event(), jobqueue.wait_futures

    def wait_and_tell(*args, **kwargs):
        waits.append(1)
        if len(waits) == 2:
            again.set()
        return wait(*args, **kwargs)
    monkeypatch.setattr(jobqueue, "wait_futures", wait_and_tell)

    def script(body, n):
        if "Item 1." in body["messages"][1]["content"]:
            assert again.wait(5), "the pool never waited for the second call alone"
    sync_fake.script = script
    monkeypatch.setattr(config, "LLM_MONTHLY_LIMIT_USD", 1e-9)
    item_answers(con, 4)
    counts = jobqueue.work(con, "analyse_answer", workers=2)
    assert counts["done"] == 2 and statuses(con) == [("done", 1)] * 2 + [("queued", 0)] * 2


def test_an_error_while_a_call_runs_rolls_back_before_waiting_for_it(con, sync_fake, luna, monkeypatch):
    claim, claims, failed, open_after = jobqueue.claim, [], threading.Event(), []

    def claim_then_fail(con, name, vs, n):
        claims.append(1)
        if len(claims) == 1:
            return claim(con, name, vs, 1)
        con.execute("UPDATE jobs SET priority = priority")
        failed.set()
        raise RuntimeError("the database refused")
    monkeypatch.setattr(jobqueue, "claim", claim_then_fail)

    def script(body, n):
        assert failed.wait(5)
        until = time.time() + 5
        while con.in_transaction and time.time() < until:   # the main thread is on its way to the pool's exit
            time.sleep(0.01)
        open_after.append(con.in_transaction)
    sync_fake.script = script
    item_answers(con, 2)
    with pytest.raises(RuntimeError, match="the database refused"):
        jobqueue.work(con, "analyse_answer", workers=2)
    assert open_after == [False]


def test_a_batch_analysis_and_a_sync_analysis_in_one_task(con, sync_fake, tmp_path):
    luna = add_analysis(con, tmp_path, "orchard_hall_luna", {"sync": [LUNA]})
    own = analyse.definition(con, "orchard_hall")
    assert (definitions.mode(own), definitions.mode(luna)) == ("batch", "sync")
    assert definitions.mode({"name": "x", "config": {}}) is None                       # the task's mode
    assert definitions.mode({"name": "x", "config": {"models": {"batch": ["a"], "sync": ["b"]}}}) == "batch"
    with pytest.raises(ValueError, match="sync only"):
        definitions.models(luna, "answer", sync=False)                                  # never the batch default
    item_answers(con, 2, analyses=("orchard_hall", "orchard_hall_luna"))
    sync_fake.status = "in_progress"
    counts = jobqueue.work(con, "analyse_answer", mode="batch")                         # luna stays sync
    assert (counts["submitted"], counts["done"]) == (2, 2)
    jobs = {(r["item_key"].split(":")[0], r["status"], r["model"]) for r in con.execute("SELECT * FROM jobs")}
    assert jobs == {("orchard_hall", "waiting", "gpt-4.1-mini-global-batch"), ("orchard_hall_luna", "done", LUNA)}
    lines = gzip.decompress(con.execute("SELECT input_gz FROM llm_batches").fetchone()[0]).decode()
    assert lines.count("custom_id") == 2 and LUNA not in lines
    req = analyse.build_request(con, luna, "answer", con.execute("SELECT id FROM responses").fetchone()[0])
    assert req["models"] == {"sync": [LUNA]}
    # --sync runs the batch analysis's queued jobs through the pool too.
    run = add_run(con, "2026-11-13")
    add_answer(con, run, 1, TEXT + "\n\nItem 9.", engine="gemini")
    swept(con)
    assert jobqueue.work(con, "analyse_answer", mode="sync")["done"] == 2
    assert con.execute("SELECT model FROM jobs WHERE status = 'done' AND item_key LIKE 'orchard_hall:%'").fetchone()[0] \
        == "gpt-4.1-mini-global-standard"


# ---- An outage: the wait between tries, the alert, the drain -----------------------------------------------------

def waits(con):
    """Minutes each queued job still waits for its next try, by job id (None: it doesn't)."""
    now = datetime.now(timezone.utc)
    return [r[0] and round((datetime.fromisoformat(r[0]) - now).total_seconds() / 60)
            for r in con.execute("SELECT run_after FROM jobs WHERE status = 'queued' ORDER BY id")]


def drain(con, monkeypatch, seconds=70):   # longer than one batch check (TICK["llm_poll_s"])
    """tick.drain_llm() with its waits counted, not slept. Returns (its summary line, the waits)."""
    slept = []
    monkeypatch.setattr(tick, "FAILED", [])
    return tick.drain_llm(con, time.time() + seconds, sleep=slept.append), slept


def refuse(error):
    return lambda body, n: (_ for _ in ()).throw(error())


OUTAGES = {"lost connection": lambda: azure_error(openai.APIConnectionError),
           "timeout": lambda: azure_error(openai.APITimeoutError),
           "503": lambda: status_error(openai.InternalServerError, 503)}


@pytest.mark.parametrize("outage", OUTAGES)
def test_an_outage_costs_one_try_and_ends_the_drain_with_an_alert(con, sync_fake, luna, monkeypatch, outage):
    sync_fake.script = refuse(OUTAGES[outage])
    item_answers(con, 5)
    line, slept = drain(con, monkeypatch)
    assert len(sync_fake.started) == 5 and statuses(con) == [("queued", 1)] * 5
    assert waits(con) == [30] * 5
    assert "5 sync queued" in line and not slept
    alert = alerts.rejected_keys(con)["azure"]
    assert alert["reason"] == alerts.NOT_REACHABLE and alert["since"]
    # The second try fails too: twice the wait, and the alert keeps its start.
    con.execute("UPDATE scheduler_state SET version = ? WHERE task = ?",
                (json.dumps({"azure": {**alert, "since": "2026-11-12T00:00:00+00:00"}}), alerts.TASK))
    due(con)
    drain(con, monkeypatch)
    assert statuses(con) == [("queued", 2)] * 5 and waits(con) == [60] * 5
    assert alerts.rejected_keys(con)["azure"]["since"] == "2026-11-12T00:00:00+00:00"
    sync_fake.script = None
    due(con)
    drain(con, monkeypatch)
    assert statuses(con) == [("done", 3)] * 5 and alerts.rejected_keys(con) == {}


def test_one_failed_call_among_good_ones_is_no_outage(con, sync_fake, luna):
    def script(body, n):
        if "Item 0." in body["messages"][1]["content"]:
            raise status_error(openai.InternalServerError, 503)

    sync_fake.script = script
    item_answers(con, 4)
    counts = jobqueue.work(con, "analyse_answer", workers=1)
    assert (counts["queued"], counts["done"]) == (1, 3) and alerts.rejected_keys(con) == {}


def test_a_refused_request_shows_that_azure_answers(con, sync_fake, luna):
    alerts.not_reachable(con, "azure", "APITimeoutError")
    sync_fake.script = refuse(lambda: status_error(openai.BadRequestError, 400))
    item_answers(con, 1)
    jobqueue.work(con, "analyse_answer")
    assert alerts.rejected_keys(con) == {}


@pytest.mark.parametrize("status", [401, 403])
def test_a_rejected_key_in_a_sync_call_raises_the_alert_and_uses_no_try(con, sync_fake, luna, monkeypatch, status):
    cls = {401: openai.AuthenticationError, 403: openai.PermissionDeniedError}[status]
    sync_fake.script = refuse(lambda: status_error(cls, status))
    item_answers(con, 6)
    line, slept = drain(con, monkeypatch)
    assert statuses(con) == [("queued", 0)] * 6 and "1 rounds" in line and not slept
    alert = alerts.rejected_keys(con)["azure"]
    assert alert["reason"] == "key rejected" and f"HTTP {status}" in alert["error"]
    sync_fake.script = None
    drain(con, monkeypatch)
    assert statuses(con) == [("done", 1)] * 6 and alerts.rejected_keys(con) == {}


def test_a_rate_limit_or_an_unknown_deployment_is_no_alert(con, sync_fake, luna):
    item_answers(con, 1)
    for error in (lambda: status_error(openai.RateLimitError, 429), lambda: status_error(openai.NotFoundError, 404)):
        sync_fake.script = refuse(error)
        jobqueue.work(con, "analyse_answer")
        assert statuses(con) == [("queued", 0)] and alerts.rejected_keys(con) == {}


@pytest.mark.parametrize("outage", OUTAGES)
def test_a_submission_that_cannot_reach_azure_raises_the_alert(con, fake, outage):
    answers(con, 2)
    fake.create_error = OUTAGES[outage]()
    assert jobqueue.work(con, "analyse_answer", mode="batch")["deferred"] == 2
    assert statuses(con) == [("queued", 0)] * 2
    assert alerts.rejected_keys(con)["azure"]["reason"] == alerts.NOT_REACHABLE
    fake.create_error = None
    assert jobqueue.work(con, "analyse_answer", mode="batch")["submitted"] == 2
    assert alerts.rejected_keys(con) == {}


@pytest.mark.parametrize("outage", OUTAGES)
def test_a_poll_that_cannot_reach_azure_raises_the_alert(con, fake, outage):
    answers(con, 2)
    fake.status = "in_progress"
    jobqueue.work(con, "analyse_answer", mode="batch")
    retrieve = fake.batches.retrieve
    fake.batches.retrieve = lambda batch_id: (_ for _ in ()).throw(OUTAGES[outage]())
    assert jobqueue.work(con, "analyse_answer", mode="batch")["poll failed"] == 1
    assert alerts.rejected_keys(con)["azure"]["reason"] == alerts.NOT_REACHABLE
    fake.batches.retrieve = retrieve
    jobqueue.work(con, "analyse_answer", mode="batch")
    assert alerts.rejected_keys(con) == {}


@pytest.mark.parametrize("where", ["submit", "poll"])
def test_a_rejected_key_in_a_batch_raises_the_alert(con, fake, where):
    answers(con, 2)
    error = azure_error(openai.AuthenticationError, 401)
    if where == "poll":
        fake.status = "in_progress"
        jobqueue.work(con, "analyse_answer", mode="batch")
        fake.batches.retrieve = lambda batch_id: (_ for _ in ()).throw(error)
    fake.create_error = error
    assert jobqueue.work(con, "analyse_answer", mode="batch")["stopped"] == 1
    assert alerts.rejected_keys(con)["azure"]["reason"] == "key rejected"


@pytest.mark.parametrize("file_id", ["file-out", "file-err"])
def test_a_key_rejected_while_a_batch_is_downloaded_raises_the_alert(con, fake, file_id):
    answers(con, 2)
    fake.status = "in_progress"
    jobqueue.work(con, "analyse_answer", mode="batch")
    fake.status, retrieve, content = "completed", fake.batches.retrieve, fake.files.content

    def retrieve_with_errors(batch_id):
        batch = retrieve(batch_id)
        fake.files_store["file-err"], batch.error_file_id = "", "file-err"
        return batch

    def refuse_file(fid):
        if fid == file_id:
            raise azure_error(openai.AuthenticationError, 401)
        return content(fid)

    fake.batches.retrieve, fake.files.content = retrieve_with_errors, refuse_file
    assert jobqueue.work(con, "analyse_answer", mode="batch")["poll failed"] == 1
    assert statuses(con) == [("waiting", 1)] * 2                    # collected once the key works
    assert alerts.rejected_keys(con)["azure"]["reason"] == "key rejected"
    fake.files.content = content
    assert jobqueue.work(con, "analyse_answer", mode="batch")["done"] == 2
    assert alerts.rejected_keys(con) == {}


def test_the_jobs_of_an_expired_batch_wait(con, fake, monkeypatch):
    answers(con, 2)
    fake.status = "in_progress"
    jobqueue.work(con, "analyse_answer", mode="batch")
    fake.status = "expired"
    line, slept = drain(con, monkeypatch)
    assert statuses(con) == [("queued", 1)] * 2 and waits(con) == [30, 30] and fake.n_batches == 1
    assert "1 rounds" in line and len(slept) == 1


def test_a_retry_by_hand_clears_the_wait(con, sync_fake, luna, monkeypatch):
    sync_fake.script = refuse(OUTAGES["503"])
    item_answers(con, 1)
    for _ in range(3):
        drain(con, monkeypatch)
        due(con) if statuses(con)[0][0] == "queued" else None
    assert statuses(con) == [("failed", 3)]
    retries.retry_jobs(con, "editor", [r[0] for r in con.execute("SELECT id FROM jobs")])
    assert statuses(con) == [("queued", 0)] and waits(con) == [None]


def test_the_drain_ends_when_a_round_only_releases_or_defers(con, sync_fake, luna, monkeypatch):
    sync_fake.script = refuse(lambda: status_error(openai.RateLimitError, 429))
    item_answers(con, 3)
    line, slept = drain(con, monkeypatch)
    assert "1 rounds" in line and "3 sync queued" in line and not slept
    assert statuses(con) == [("queued", 0)] * 3
    monkeypatch.setattr(tick.jobqueue, "work", lambda *a, **kw: {
        "released": 1, "released (rate limit)": 1, "rate waits": 4, "deferred": 2, "poll failed": 1})
    line, slept = drain(con, monkeypatch)
    assert "1 rounds" in line and not slept


def test_a_round_that_only_releases_waits_while_a_batch_is_out(con, monkeypatch):
    out = iter([1, 1, 0])   # at the start, after the first round, after the second
    monkeypatch.setattr(tick, "waiting_batches", lambda c, tasks: next(out))
    monkeypatch.setattr(tick, "queued_sync", lambda c, tasks: 1)
    monkeypatch.setattr(tick.jobqueue, "work", lambda *a, **kw: {"released (rate limit)": 1})
    line, slept = drain(con, monkeypatch)
    assert "2 rounds" in line and slept == [config.TICK["llm_poll_s"]]


def test_a_run_by_hand_says_how_many_jobs_wait_and_until_when(con, sync_fake, luna, monkeypatch, capsys):
    import llm_analysis
    item_answers(con, 3)
    monkeypatch.setattr(llm_analysis.db, "connect", lambda: con)
    monkeypatch.setattr(llm_analysis.analyse, "sync_definitions", lambda c: {})
    monkeypatch.setattr("sys.argv", ["llm_analysis.py"])
    sync_fake.script = refuse(OUTAGES["503"])
    llm_analysis.main()
    until = con.execute("SELECT MAX(run_after) FROM jobs").fetchone()[0]
    assert f"[analyse_answer] 3 jobs wait for their next try, the last until {until[:16]} UTC" in capsys.readouterr().out
    due(con)
    sync_fake.script = None
    llm_analysis.main()
    assert "wait for their next try" not in capsys.readouterr().out
