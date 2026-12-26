"""The rows tests put into a database by hand, one function per row: it takes the connection and what the test cares
about, fills in the rest and returns the row's id. Any other column goes by its name (`error="boom"`). None commits.

A row that a real reply or fetch would make goes through the code that stores it instead (extraction/store.py,
collection/runs.py, tasks/fetch_page.py). `FakeAzure` stands for the OpenAI client."""
import hashlib
import json
from types import SimpleNamespace

from conftest import external

from analysis import mentions
from common import urls

DATE = "2026-11-02"      # a Monday: the run's day, when a test names none
FETCHED = "2026-11-03"


def _insert(con, table, row):
    return con.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))}) RETURNING id",
                       list(row.values())).fetchone()[0]


def run(con, date=DATE, **more):
    """A finished collection of that day."""
    return _insert(con, "runs", {"run_date": date, "provider": "oxylabs", "started_at": f"{date}T00:00:00+00:00",
                                 "status": "done", **more})


def answer(con, run_id, prompt=1, engine="chatgpt", text=None, **more):
    """One engine's answer to a prompt (its number): the next sample of it in the run, with the brands it names."""
    prompt_id = con.execute("SELECT id FROM prompts WHERE number = ?", (prompt,)).fetchone()[0]
    sample = con.execute("SELECT COALESCE(MAX(sample_no), 0) + 1 FROM responses WHERE run_id = ? AND prompt_id = ? "
                         "AND engine = ?", (run_id, prompt_id, engine)).fetchone()[0]
    answer_id = _insert(con, "responses", {
        "run_id": run_id, "prompt_id": prompt_id, "engine": engine, "location": "US", "sample_no": sample,
        "status": "done", "answer_md": text, "extracted_hash": "h" if text else None, **more})
    if text:
        mentions.mentions(con, [answer_id])
    return answer_id


def page(con, url, text=None, links=(), **more):
    """A page by its address (`https://` may be left out); with a text, fetched: version() is its current version."""
    url = url if "://" in url else f"https://{url}"
    page_id = _insert(con, "pages", {"url_key": urls.url_key(url), "url": url, "domain": urls.domain(url),
                                     "first_seen": DATE, "status": "ok" if text else None, **more})
    if text:
        version(con, page_id, text, links)
    return page_id


def version(con, page_id, text, links=(), **more):
    """A text of a page, its current one from now on, with the brands it names and its links (addresses)."""
    version_id = _insert(con, "page_versions", {
        "page_id": page_id, "fetched_at": FETCHED, "content_hash": hashlib.sha256(text.encode()).hexdigest(),
        "word_count": len(text.split()), "text_md": text, "links": json.dumps([{"url": u, "text": ""} for u in links]),
        "route": "direct", **more})
    con.execute("UPDATE pages SET current_version_id = ? WHERE id = ?", (version_id, page_id))
    mentions.page_mentions(con, [version_id])
    return version_id


def current(con, page_id):
    """The id of the page's current version."""
    return con.execute("SELECT current_version_id FROM pages WHERE id = ?", (page_id,)).fetchone()[0]


def source(con, answer_id, page_id, role="cited", url=None, **more):
    """An answer's use of a page, ranked after those it has in that role; `url`: the address as the engine gave it."""
    same = "role IS NULL" if role is None else "role = ?"
    rank = con.execute(f"SELECT COUNT(*) + 1 FROM sources WHERE response_id = ? AND {same}",
                       [answer_id] if role is None else [answer_id, role]).fetchone()[0]
    source_id = _insert(con, "sources", {"response_id": answer_id, "page_id": page_id, "role": role, "rank": rank,
                                         **more})
    url = url or con.execute("SELECT url FROM pages WHERE id = ?", (page_id,)).fetchone()[0]
    con.execute("INSERT INTO source_urls (source_id, url, position) VALUES (?, ?, 1)", (source_id, url))
    return source_id


def organic(con, answer_id, rank, url, **more):
    """One of Google's results around an answer."""
    url = url if "://" in url else f"https://{url}"
    return _insert(con, "organic_results", {"response_id": answer_id, "rank": rank, "url": url,
                                            "url_key": urls.url_key(url), "domain": urls.domain(url), **more})


def job(con, task="analyse_answer", key=None, version="v", status="queued", **more):
    """A job of the queue, with a key of its own when the test names none."""
    key = key or f"job {con.execute('SELECT COUNT(*) + 1 FROM jobs').fetchone()[0]}"
    return _insert(con, "jobs", {"task": task, "item_key": key, "version": version, "status": status, **more})


def result(con, analysis, job_id, fields=(), answer_id=None, version_id=None, output=None, **more):
    """An analysis's reply about an answer or a page version. fields: what the dashboard reads of it, as (record,
    position, field, n, value)."""
    result_id = _insert(con, "analysis_results", {
        "analysis": analysis, "version": "v", "item_type": "answer" if answer_id else "page",
        "response_id": answer_id, "version_id": version_id, "job_id": job_id, "model": "m", "status": "ok",
        "output": json.dumps(output or {}), **more})
    result_fields(con, result_id, fields)
    return result_id


def result_fields(con, result_id, fields):
    """More fields of a result, as result() takes them."""
    con.executemany("INSERT INTO analysis_fields (result_id, record, position, field, n, value) "
                    "VALUES (?, ?, ?, ?, ?, ?)", [(result_id, *f) for f in fields])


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
