"""The rows tests put into a database by hand, one function per row: it takes the connection and what the test cares
about, fills in the rest and returns the row's id. Any other column goes by its name (`error="boom"`). None commits.

Rows of answers, citations and page texts get their light analysis as they would when they arrive (analysis/light.py);
a test that edits brands, labels or rows afterwards and wants past records read again calls light_again().

A row that a real reply or fetch would make goes through the code that stores it instead (extraction/store.py,
collection/reading.py, tasks/fetch_page.py). `FakeAzure` stands for the OpenAI client."""
import gzip
import hashlib
import json
from contextlib import contextmanager
from types import SimpleNamespace

from conftest import external

from analysis import light
from collection import reading
from common import urls
from llm import definitions
from storage import config_files, config_tables, marks

DATE = "2026-11-02"      # a Monday: the collection's day, when a test names none
FETCHED = "2026-11-03"


def _insert(con, table, row):
    return con.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))}) RETURNING id",
                       list(row.values())).fetchone()[0]


_waiting = None   # inside light_together(): {answer id: whether it is its reply's first}


def _light(con, answer_id, new=False):
    """The light analysis of an answer, at once or at the end of light_together()."""
    if _waiting is None:
        light.answers(con, [answer_id], light.load(con), new=new)
    else:
        _waiting[answer_id] = new or _waiting.get(answer_id, False)


@contextmanager
def light_together(con):
    """The answers made or added to inside get their light analysis once, together, at the end, instead of again after
    each source: for a test that makes many. Nothing inside may read it."""
    global _waiting
    _waiting = waiting = {}
    try:
        yield
    finally:
        _waiting = None
    for new in (True, False):
        light.answers(con, [i for i, first in waiting.items() if first == new], light.load(con), new=new)


def setting(con, key, value):
    """A stored setting, unchecked and not logged."""
    con.execute("DELETE FROM settings WHERE key = ?", (key,))
    con.execute("INSERT INTO settings (key, value) VALUES (?,?)", (key, json.dumps(value)))


def load_analyses(con, root):
    """Make the analyses of this folder the current versions, not logged."""
    for name in config_files.analysis_folders(root):
        d = definitions.load(root / name)
        con.execute("DELETE FROM analyses WHERE name = ? AND version = ?", (name, d["version"]))
        config_tables.add_version(con, name, d["version"], d["config"], d["prompt"], d["schema"])
    con.commit()


def collection(con, date=DATE, **more):
    """An ended scheduled collection of that day, an hour after the last one of the day; ended_at=None: one under
    way."""
    row = {"provider": "oxylabs", **more}
    hour = con.execute("SELECT COUNT(*) FROM collections WHERE provider = ? AND substr(due_at, 1, 10) = ?",
                       (row["provider"], date)).fetchone()[0]
    start = f"{date}T{hour:02}:00:00+00:00"
    return _insert(con, "collections", {"due_at": start, "kind": "scheduled", "started_at": start,
                                        "ended_at": f"{date}T{hour:02}:30:00+00:00", **row})


def reply(con, collection_id, prompt=1, engine="chatgpt", status="queued", **more):
    """One question of a collection, to a prompt (its number) on an engine: the next sample of it."""
    prompt_id = con.execute("SELECT id FROM prompts WHERE number = ?", (prompt,)).fetchone()[0]
    sample = con.execute("SELECT COALESCE(MAX(sample_no), 0) + 1 FROM replies WHERE collection_id = ? "
                         "AND prompt_id = ? AND engine = ?", (collection_id, prompt_id, engine)).fetchone()[0]
    return _insert(con, "replies", {"collection_id": collection_id, "prompt_id": prompt_id, "engine": engine,
                                    "location": "US", "sample_no": sample, "status": status, **more})


def answer(con, collection_id, prompt=1, engine="chatgpt", text=None, has_answer=1, model=None, not_told=None, **more):
    """The answer read from one reply (reply(), read()), with its light analysis. more: the reply's columns."""
    return read(con, reply(con, collection_id, prompt, engine, **more), text, has_answer=has_answer, model=model,
                not_told=not_told)


def received(con, collection_id, raw, prompt=1, engine="chatgpt", **more):
    """A stored reply still to be read (collection/reading.py): what the provider sent."""
    return reply(con, collection_id, prompt, engine, "received", received_at=f"{DATE}T00:20:00+00:00",
                 raw_json=gzip.compress(json.dumps(raw).encode()), **more)


def read(con, reply_id, text=None, **more):
    """An answer read from a reply, the one that counts from now on; an earlier one stays beside it."""
    answer_id = _insert(con, "answers", {"reply_id": reply_id, "parser_version": "v", "has_answer": 1,
                                         "extracted_at": f"{DATE}T00:30:00+00:00", "answer_md": text, **more})
    con.execute("UPDATE replies SET status = 'read', answer_id = ? WHERE id = ?", (answer_id, reply_id))
    first = not con.execute("SELECT 1 FROM answers WHERE reply_id = ? AND id <> ?", (reply_id, answer_id)).fetchone()
    _light(con, answer_id, new=first)
    return answer_id


def light_again(con):
    """Today's light analysis of every page text and every answer that counts, for no request: what they need is worked
    out again, and nothing new is asked for."""
    setup = light.load(con)
    light.texts(con, [r[0] for r in con.execute("SELECT id FROM page_texts ORDER BY id")], setup)
    light.answers(con, [r[0] for r in con.execute("SELECT answer_id FROM current_answers ORDER BY answer_id")], setup)


def read_again(con, everything=True):
    """The stored replies read again for a request, whatever version read them, or only those that src/redo.py would."""
    replies = con.execute("SELECT r.id, r.engine, r.answer_id, c.provider FROM replies r JOIN collections c "
                          "ON c.id = r.collection_id WHERE r.raw_json IS NOT NULL ORDER BY r.id").fetchall() \
        if everything else reading.stale(con, "1 = 1", ())
    return dict(reading.read_again(con, replies, light.load(con), request(con)))


def request(con, kind="extraction", **more):
    """A request about the past whose own work is done."""
    return _insert(con, "redo_requests", {"kind": kind, "editor": "tester", "requested_at": config_tables.now(), **more})


def everything(con, table):
    """The rows of a table, by id."""
    return [dict(r) for r in con.execute(f"SELECT * FROM {table} ORDER BY id")]


def page(con, url, text=None, links=(), **more):
    """A page by its address (`https://` may be left out); with a text, fetched: version() is its current version."""
    url = url if "://" in url else f"https://{url}"
    page_id = _insert(con, "pages", {"url_key": urls.url_key(url), "url": url, "domain": urls.domain(url),
                                     "status": "ok" if text else None, **more})
    if text:
        version(con, page_id, text, links)
    return page_id


def version(con, page_id, text, links=(), **more):
    """A text of a page, its current one from now on, with its light analysis and its links (addresses): the
    citations of the page that have no text yet take it."""
    text_id = _insert(con, "page_texts", {
        "page_id": page_id, "fetched_at": FETCHED, "content_hash": hashlib.sha256(text.encode()).hexdigest(),
        "word_count": len(text.split()), "text_md": text, "links": json.dumps([{"url": u, "text": ""} for u in links]),
        "route": "direct", **more})
    con.execute("UPDATE pages SET current_text_id = ? WHERE id = ?", (text_id, page_id))
    light.page(con, page_id, light.load(con), new=True)
    return text_id


def current(con, page_id):
    """The id of the page's current version."""
    return con.execute("SELECT current_text_id FROM pages WHERE id = ?", (page_id,)).fetchone()[0]


def source(con, answer_id, page_id, role="cited", url=None, **more):
    """An answer's use of a page, ranked after those it has in that role; `url`: the address as the engine gave it."""
    same = "role IS NULL" if role is None else "role = ?"
    rank = con.execute(f"SELECT COUNT(*) + 1 FROM sources WHERE answer_id = ? AND {same}",
                       [answer_id] if role is None else [answer_id, role]).fetchone()[0]
    url = url or con.execute("SELECT url FROM pages WHERE id = ?", (page_id,)).fetchone()[0]
    source_id = _insert(con, "sources", {"answer_id": answer_id, "page_id": page_id, "url": url, "role": role,
                                         "rank": rank, **more})
    _light(con, answer_id, new=True)
    return source_id


def organic(con, answer_id, rank, url, **more):
    """One of Google's results around an answer."""
    url = url if "://" in url else f"https://{url}"
    result_id = _insert(con, "organic_results", {"answer_id": answer_id, "rank": rank, "url": url,
                                                 "url_key": urls.url_key(url), "domain": urls.domain(url), **more})
    _light(con, answer_id)
    return result_id


def analysis(con, name, cfg=None, schema=None, prompt="", version="v"):
    """A version of an analysis, its current one from now on: of every answer and page, unless cfg says otherwise."""
    cfg = {"applies_to": ["answer", "page"], "trigger": "always",
           "message": {"answer": "{{content}}", "page": "{{content}}"}, **(cfg or {})}
    config_tables.add_version(con, name, version, cfg, prompt, schema or {})
    return version


def job(con, task="analyse_answer", key=None, version="v", status="queued", **more):
    """A job of the queue, with a key of its own when the test names none."""
    key = key or f"job {con.execute('SELECT COUNT(*) + 1 FROM jobs').fetchone()[0]}"
    return _insert(con, "jobs", {"task": task, "item_key": key, "version": version, "status": status, **more})


def mark(con, analysis, answer_id=None, text_id=None, version=None, **more):
    """The mark of an analysis on an answer or a page text: the one it has (marks.mark()), else one made by hand, still
    needed. version: the one it wants; the analysis's current one when the test names none."""
    column, item = ("answer_id", answer_id) if answer_id else ("text_id", text_id)
    row = con.execute(f"SELECT id FROM marks WHERE analysis = ? AND {column} = ?", (analysis, item)).fetchone()
    version = version or con.execute("SELECT version FROM current_analyses WHERE name = ?", (analysis,)).fetchone()[0]
    if not row:
        cited = con.execute("SELECT MAX(r.collection_id) FROM replies r JOIN answers a ON a.reply_id = r.id LEFT JOIN "
                            "sources s ON s.answer_id = a.id LEFT JOIN source_light l ON l.source_id = s.id "
                            f"WHERE {'a.id' if answer_id else 'l.text_id'} = ?", (item,)).fetchone()[0]
        return _insert(con, "marks", {"analysis": analysis, column: item, "needed": 1, "wanted_version": version,
                                      "collection_id": cited or 0, **more})
    more = {"wanted_version": version, **more}
    con.execute(f"UPDATE marks SET {', '.join(f'{k} = ?' for k in more)} WHERE id = ?", (*more.values(), row[0]))
    return row[0]


def output(con, analysis, rows=(), answer_id=None, text_id=None, reply=None, version=None, **more):
    """An analysis's output about an answer or a page text, in step with it, with its done job and its mark. rows: what
    the dashboard reads of it, as (record, position, field, n, value)."""
    item_type, item = ("answer", answer_id) if answer_id else ("page", text_id)
    mark_id = mark(con, analysis, answer_id, text_id, version)
    version = con.execute("SELECT wanted_version FROM marks WHERE id = ?", (mark_id,)).fetchone()[0]
    row = con.execute("SELECT config, prompt, schema FROM analyses WHERE name = ? AND version = ?",
                      (analysis, version)).fetchone()
    parts = {"config": json.loads(row["config"]), "prompt": row["prompt"], "schema": json.loads(row["schema"])}
    made = {"light_version": light.version(con),
            "input_hash": marks.input_hash(parts, item_type, marks.contexts(con, item_type, [item])[item])}
    job_id = job(con, f"analyse_{item_type}", str(mark_id), version, "done", model="m", **made)
    output_id = _insert(con, "outputs", {"mark_id": mark_id, "version": version, **made, "job_id": job_id, "model": "m",
                                         "output": json.dumps(reply or {}), **more})
    fields(con, output_id, rows)
    return output_id


def fields(con, output_id, rows):
    """More fields of an output, as output() takes them."""
    con.executemany("INSERT INTO analysis_fields (output_id, record, position, field, n, value) "
                    "VALUES (?, ?, ?, ?, ?, ?)", [(output_id, *r) for r in rows])


# ---- The LLM -------------------------------------------------------------------------------------------------------

def completion(reply, tokens):
    return {"choices": [{"message": {"content": json.dumps(reply)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": tokens[0], "completion_tokens": tokens[1]}}


class FakeAzure:
    """The bits of the OpenAI client the tasks use. reply(body) -> the reply dict for a request body."""

    def __init__(self, reply, tokens=(100, 50)):
        self.tokens = tokens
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
        return SimpleNamespace(model_dump=lambda: completion(self.reply(body), self.tokens))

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
            body = (completion(self.reply(req["body"]), self.tokens) if status == 200
                    else {"error": {"message": "server busy"}})
            out.append(json.dumps({"custom_id": req["custom_id"], "response": {"status_code": status, "body": body}}))
        self.files_store["file-out"] = "\n".join(out)
        return SimpleNamespace(id=batch_id, status=self.status, output_file_id="file-out", error_file_id=None,
                               input_file_id=self.batch_input, request_counts=None, errors=self.batch_errors)
