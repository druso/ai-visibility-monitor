"""LLM tasks on the job queue, through Azure OpenAI (connectors/azure_openai.py): the machinery every LLM task
shares. A task (tasks/analyse.py) registers how to build a job's request and how to check and store its reply; this
module turns requests into chat completions (sync) or batch file lines (batch), validates the replies, and keeps
tokens and attempts on the job.

A request is a dict: name (of the JSON schema), system, user (the message), schema (filled for the item), models
({"sync": [...], "batch": [...]}: attempt 1 uses the first, each retry the next; the last is reused), light_version and
input_hash (what it was filled from, kept on the job when it is sent). A batch's reply is checked against the request as
it was sent (as_sent()): what fills it may have changed since.

Sync jobs run through the queue's pool (jobqueue.work_pool()): prepare() builds the request on the main thread,
call() sends it from a worker thread (no database there), finish() checks and stores the reply on the main thread.
The pool's size is config.LLM_SYNC["workers"] for the deployment. A rate-limit refusal (HTTP 429) that comes through
the client's own retries waits in the worker (LLM_SYNC["rate_waits"]) without using an attempt; still refused, the
job is released (jobqueue.Busy) and the pool shrinks.

A reply that fails validation or the task's check, or a request that errors, sends the job round again on the next
model, up to the task's max_attempts (Azure's content filter fails it at once: Filtered). Only a rejected reply's
reason is fed back to the model (its last_error starts with REJECTED); a request error has no reply to fix. A rejected
reply is kept on the job (jobs.rejected, cut at 8 KB) next to last_error. Auth, permission and not-found errors stop the
run without using an attempt.

What Azure answers to each call of a run (sync requests, submissions, polls) is noted by hear() and recorded once, at
its end, on the main thread: record_access() raises or clears the alert of storage/alerts.py, and gives up the work that
is alerts.GIVE_UP_AFTER old once Azure has refused us for as long: a rejected key, Azure out of reach, or no room for a
single request while no batch of ours is open.

Batches respect Azure's enqueued-token limit per deployment (config.LLM_BATCH): a submission takes only the jobs
that fit next to the deployment's batches still open (any task), and the rest wait, without using an attempt, for a
later tick (jobqueue.Defer). A `token_limit_exceeded` refusal halves the batch and tries again at once (down to one
job); what is still refused, and a batch that fails on that code, is deferred the same way. After one that failed so
with nothing else of ours open, the deployment's next batch has half its jobs (most_after_refusal()).
"""
import gzip
import json
import time
from collections import defaultdict
from datetime import datetime, timezone

import openai

import jobqueue
import config
from connectors import azure_openai
from llm import checks
from storage import alerts, config_tables, db, spend

REJECTED_MAX = 8192
# The batch statuses that free the enqueued tokens. Two are ours, not Azure's: gone (it answered 404) and NO_ROOM
# (failed for the deployment's quota while no batch of ours was open there).
NO_ROOM = alerts.NO_ROOM
ENDED = ("completed", "failed", "expired", "cancelled", "gone", NO_ROOM)


REJECTED = "reply rejected: "   # starts a Rejected's message, so a stored last_error tells a reply from a request error


class Rejected(ValueError):
    """A reply that failed a check; `reply` is its raw text, `reason` why. Its message is REJECTED + reason."""

    def __init__(self, reason, reply):
        super().__init__(REJECTED + reason)
        self.reason = reason
        self.reply = reply


class Filtered(jobqueue.Permanent, azure_openai.RequestFailed):
    """Azure's content filter refused the request or cut off the reply: the same request would be refused again, so
    the job fails at once and only a retry by hand sends it again."""


def feedback(last_error):
    """What a retry tells the model about the previous attempt: a rejected reply's reason, else nothing (a refused
    request, a missing batch line or an expired batch had no reply to fix)."""
    if last_error and last_error.startswith(REJECTED):
        return last_error[len(REJECTED):]
    return None


def model_for(models, attempt):
    """Attempt 1 uses the first model, each retry the next; the last one is reused."""
    return models[min(max(attempt, 1), len(models)) - 1]


def request_body(req, model, last_error=None):
    """The chat request. last_error: the previous attempt's error; only a rejected reply's reason is fed back."""
    messages = [{"role": "system", "content": req["system"]}, {"role": "user", "content": req["user"]}]
    reason = feedback(last_error)
    if reason:
        messages.append({"role": "user", "content": f"A previous reply to this request was rejected: "
                                                    f"{reason}\nReply again, fixing that."})
    return {"model": model, "messages": messages,
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": req["name"], "strict": True, "schema": req["schema"]}},
            **azure_openai.model_params(model)}


def parse_reply(completion, req, check=None):
    """The validated JSON of a chat completion (a dict, as in a batch output line). check(data) may raise ValueError
    too. Raises Rejected, with the raw reply, or Filtered."""
    choice = completion["choices"][0]
    if choice.get("finish_reason") == azure_openai.CONTENT_FILTER:
        raise Filtered("the reply was cut off by the content filter")
    message = choice["message"]
    raw = message.get("content") or ""
    try:
        if message.get("refusal"):
            raise ValueError(f"the model refused: {message['refusal']}")
        if choice.get("finish_reason") == "length":
            raise ValueError("the reply was cut off at the output token limit")
        try:
            data = checks.clean_nul(json.loads(raw))
        except json.JSONDecodeError as e:
            raise ValueError(f"the reply is not valid JSON ({e})")
        checks.validate(data, req["schema"])
        if check:
            check(data)
        return data
    except Rejected:
        raise
    except ValueError as e:
        raise Rejected(str(e), raw) from None


def keep_rejected(con, job_id, e):
    if isinstance(e, Rejected) and e.reply:
        con.execute("UPDATE jobs SET rejected = ? WHERE id = ?", (e.reply[:REJECTED_MAX], job_id))


def monthly_limit(con):
    """Why no more LLM work may start: config.LLM_MONTHLY_LIMIT_USD is spent, all LLM tasks together. None: it may."""
    limit = config.LLM_MONTHLY_LIMIT_USD
    if limit is None or (spent := spend.jobs_this_month(con, llm=True)) < limit:
        return None
    return f"Azure's monthly limit is reached (${spent:.2f} of ${limit:.2f}): LLM work waits for next month."


def add_usage(con, job_id, model, completion):
    """Tokens and cost of one attempt (cost 0 when the deployment has no price: storage/spend.py fill() adds it once
    it has one)."""
    usage = (completion or {}).get("usage") or {}
    i, o = usage.get("prompt_tokens") or 0, usage.get("completion_tokens") or 0
    jobqueue.add_usage(con, job_id, i, o, config.llm_cost(model, i, o) or 0)


def hear(task, e=None, worked="worked"):
    """Note on the task what a call says of Azure: that it worked (no error, or a refusal of the request itself), that
    the key was rejected, or that Azure couldn't be reached. `e`: the error raised, the SDK's or one raised from it. A
    rate limit and a 404 (a deployment, a batch) say none of these. worked: "taken" for a batch Azure only took in,
    which it may still refuse for its quota. Any thread: it only sets a key."""
    source = next((x for x in (e, e.__cause__) if isinstance(x, openai.APIError)), None) if e else None
    if e and source is None:
        return   # no answer of Azure's: a rate limit waited out in vain, a bug
    status = getattr(source, "status_code", None)
    if status in (401, 403):
        task["said"]["rejected"] = f"HTTP {status}: {source.message}"
    elif isinstance(source, openai.APIConnectionError) or status is not None and (status == 408 or status >= 500):
        task["said"]["unreachable"] = f"{type(source).__name__}: {source.message}"
    elif status not in (404, 429):
        task["said"][worked] = True


def hear_no_room(con, task, model, n_jobs, error):
    """Azure refused these jobs for its quota. Returns whether no batch of ours is open there; it is then noted when it
    was a single one."""
    alone = not enqueued(con, model)
    if alone and n_jobs == 1:
        task["said"]["no room"] = f"{model}: {error}"
    return alone


def record_access(con, task):
    """The end of a run (main thread): the alert for what its calls said, and after a refusal give_up(). A rejected key
    wins over calls that worked before it; one call that worked is enough for Azure to be reachable; a batch that was
    only taken in doesn't tell that there is room. Without a key, or with the monthly limit reached, the days that Azure
    has refused us start again."""
    said = dict(task["said"])
    task["said"].clear()
    refused = True
    if "rejected" in said:
        alerts.key_rejected(con, "azure", said["rejected"])
    elif "worked" in said:
        alerts.key_ok(con, "azure")
        refused = False
    elif "no room" in said:
        alerts.no_room(con, "azure", said["no room"])
    elif "taken" in said:
        refused = False
        if alerts.rejected_keys(con).get("azure", {}).get("reason") != alerts.NO_ROOM:
            alerts.key_ok(con, "azure")
    elif "unreachable" in said:
        alerts.not_reachable(con, "azure", said["unreachable"])
    else:
        refused = False
    if refused:
        give_up(con, task)
    if "held" in said or monthly_limit(con):   # on our side: these days are no refusal of Azure's
        alerts.start_again(con, "azure")
    con.commit()   # reading the alerts opened a transaction


def give_up(con, task):
    """Azure refused us again: once it has for alerts.GIVE_UP_AFTER, the task's queued jobs as old as that fail, with the
    reason, until someone queues them again. Not while the monthly limit holds them or the pipeline is paused: they
    weren't refused. The caller commits."""
    refused_for = alerts.refused_for(con, "azure")
    if refused_for < alerts.GIVE_UP_AFTER or not config_tables.scheduler_enabled(con) or monthly_limit(con):
        return
    entry, before = alerts.rejected_keys(con)["azure"], datetime.now(timezone.utc) - alerts.GIVE_UP_AFTER
    n = con.execute("UPDATE jobs SET status = 'failed', last_error = ?, run_after = NULL, updated_at = ? "
                    "WHERE task = ? AND status = 'queued' AND created_at <= ?",
                    (f"Azure has refused us since {entry['first'][:16]} UTC ({entry['reason']}: {entry['error']})",
                     jobqueue.now(), task["name"], before.strftime("%Y-%m-%d %H:%M:%S"))).rowcount
    if n:
        print(f"[{task['name']}] {n} jobs given up: Azure has refused us since {entry['first'][:16]} UTC. Queue them "
              f"again on the Pipeline page once it works.")


def stop(e):
    return jobqueue.Stop(f"Azure OpenAI rejected the request ({e.status_code}): {e.message.rstrip('.')}. Check "
                         f"AZURE_OPENAI_ENDPOINT, AZURE_API_KEY and the deployment names (analysis.yaml `models`, "
                         f"config.TASKS).")


def call(cl, req, model, last_error=None):
    """One sync chat completion, as a dict."""
    try:
        return cl.chat.completions.create(**request_body(req, model, last_error)).model_dump()
    except azure_openai.CONFIG_ERRORS as e:
        raise stop(e) from e
    except openai.APIStatusError as e:
        failed = Filtered if e.code == azure_openai.CONTENT_FILTER else azure_openai.RequestFailed
        raise failed(azure_openai.describe(e)) from e


def rate_limited(e):
    """A refusal for the deployment's rate limit (HTTP 429), as the SDK raises it or as call() wraps it."""
    return isinstance(e, openai.RateLimitError) or isinstance(e.__cause__, openai.RateLimitError) \
        or str(e).startswith("HTTP 429")


def workers(con, task, versions):
    """The pool's size for these sync versions: config.LLM_SYNC["workers"] of their first sync deployment (the
    smallest when they use several)."""
    sizes = []
    for v in versions:
        try:
            models = task["sync_models"](con, v)
        except Exception:   # an analysis that can't be read: its jobs fail on their own in prepare()
            continue
        sizes.append(config.LLM_SYNC["workers"].get(models[0], config.LLM_SYNC["default_workers"]))
    return min(sizes) if sizes else config.LLM_SYNC["default_workers"]


def keep_sent(con, job_id, req):
    """Keep on the job what its request was filled from."""
    con.execute("UPDATE jobs SET light_version = ?, input_hash = ? WHERE id = ?",
                (req["light_version"], req["input_hash"], job_id))


def as_sent(req, job, line):
    """The request of a job as its batch sent it. req: as it would be built now; line: the one sent."""
    req = {**req, "light_version": job["light_version"]}
    if req["input_hash"] == job["input_hash"]:
        return req
    body = line["body"]
    return {**req, "input_hash": job["input_hash"],
            "schema": body["response_format"]["json_schema"]["schema"],
            "context": {**req["context"], "content": body["messages"][1]["content"]}}


def prepare(con, task, job):
    """Main thread: the job's request and the model of this attempt (stored on the job)."""
    req = task["request"](con, job)
    model = model_for(req["models"]["sync"], job["attempts"])
    con.execute("UPDATE jobs SET model = ? WHERE id = ?", (model, job["id"]))
    keep_sent(con, job["id"], req)
    return {"req": req, "model": model, "last_error": job["last_error"]}


def call_waiting(cl, prepared, deadline=None, note=lambda key: None, sleep=time.sleep):
    """Worker thread: one sync call, waiting out rate-limit refusals (config.LLM_SYNC["rate_waits"]; each counted
    with note("rate waits")). Still refused after the waits, or when the next wait would pass the deadline: raises
    jobqueue.Busy. Other errors raise as call() raises them."""
    for wait in (*config.LLM_SYNC["rate_waits"], None):
        try:
            return call(cl, prepared["req"], prepared["model"], prepared["last_error"])
        except (azure_openai.RequestFailed, openai.APIError) as e:
            if not rate_limited(e):
                raise
            if wait is None or (deadline is not None and time.time() + wait > deadline):
                raise jobqueue.Busy(f"rate limit on {prepared['model']}", last=wait is not None) from e
            note("rate waits")
            sleep(wait)


def heard(task, fn, *args, worked="worked"):
    """fn(*args), a call to Azure, and what it says noted for record_access() (hear()). Any thread."""
    try:
        out = fn(*args)
    except Exception as e:
        hear(task, e, worked)
        raise
    hear(task, worked=worked)
    return out


def finish(con, task, job, prepared, completion):
    """Main thread: the tokens, then the reply checked and stored. Raises Rejected for the queue to retry."""
    req, model = prepared["req"], prepared["model"]
    add_usage(con, job["id"], model, completion)
    con.commit()   # keep the token count even if the reply is then rejected
    try:
        data = parse_reply(completion, req, lambda d: task["check"](con, job, d, req))
    except Rejected as e:
        keep_rejected(con, job["id"], e)
        con.commit()   # the queue rolls back before it requeues the job
        raise
    task["store"](con, job, data, req, model)
    return None   # the result is in the task's own tables


def enqueued(con, model):
    """Estimated tokens of the deployment's batches still open on Azure, whichever task sent them: not ended as last
    polled, and still awaited by a job (a batch nobody polls any more can't hold room forever)."""
    rows = con.execute("SELECT b.input_gz FROM llm_batches b WHERE b.model = ? "
                       f"AND b.status NOT IN ({','.join('?' * len(ENDED))}) "
                       "AND EXISTS (SELECT 1 FROM jobs j WHERE j.external_id = b.batch_id AND j.status = 'waiting')",
                       (model, *ENDED)).fetchall()
    return sum(azure_openai.tokens(gzip.decompress(bytes(r[0])).decode()) for r in rows if r[0])


def most_after_refusal(con, model):
    """How many jobs the deployment's next batch may have when it took the last one in and then refused it for its quota
    with nothing else of ours open there: half as many, down to one. None: no such refusal."""
    last = con.execute("SELECT status, n_jobs FROM llm_batches WHERE model = ? "
                       "ORDER BY submitted_at DESC, n_jobs LIMIT 1", (model,)).fetchone()
    return max(1, last["n_jobs"] // 2) if last and last["status"] == NO_ROOM else None


def pack(lines, room, limit):
    """How many lines, from the first, fit in `room` estimated tokens. A single line larger than the whole limit
    goes alone when nothing is open (room == limit): Azure decides."""
    n, used = 0, 0
    for line in lines:
        t = azure_openai.tokens(line)
        if used + t > room and not (n == 0 and room >= limit):
            break
        n, used = n + 1, used + t
    return n


def submit_batches(con, cl, task, jobs):
    """Upload claimed jobs as batch files, one per model (jobs of several analyses may share one), each only as large
    as the deployment's enqueued-token room. Raises jobqueue.Defer when jobs are left over (after committing the
    batches sent)."""
    by_model = defaultdict(list)
    for job in jobs:
        try:   # one item whose request can't be built fails alone
            with db.savepoint(con):
                req = task["request"](con, job)
        except Exception as e:
            jobqueue.item_failed(con, job, "request", e)
            continue
        by_model[model_for(req["models"]["batch"], job["attempts"])].append((job, req))
    con.commit()   # those failures stand, whatever happens to the rest
    waiting = {}   # model -> jobs left for a later tick
    for model, group in by_model.items():
        lines = [json.dumps({"custom_id": f"job-{j['id']}-{j['attempts']}", "method": "POST",
                             "url": "/v1/chat/completions", "body": request_body(req, model, j["last_error"])},
                            ensure_ascii=False) for j, req in group]
        limit = azure_openai.enqueued_limit(model)
        n = min(pack(lines, limit - enqueued(con, model), limit), most_after_refusal(con, model) or len(lines))
        con.commit()   # no transaction during the upload
        b = None
        while n:
            try:
                b = heard(task, azure_openai.submit_batch, cl, lines[:n], worked="taken")
                break
            except azure_openai.CONFIG_ERRORS as e:
                raise stop(e) from e
            except azure_openai.Unavailable as e:
                raise jobqueue.Defer(f"Azure unavailable ({str(e)[:200]}): the jobs not sent wait for the next tick, "
                                     f"without using an attempt.") from e
            except azure_openai.QuotaFull as e:
                # Azure counts more than our estimate, or someone else uses the deployment: halve and try again now.
                print(f"[{task['name']}] Azure refused {n} jobs (~{azure_openai.tokens(chr(10).join(lines[:n])):,} "
                      f"tokens) on {model}: enqueued-token limit.")
                hear_no_room(con, task, model, n, e)
                con.commit()
                if n == 1:
                    n = 0
                else:
                    n //= 2
        if n < len(group):
            waiting[model] = len(group) - n
        group, lines = group[:n], lines[:n]
        if b is None:
            continue
        jobqueue.wait(con, [j["id"] for j, _ in group], b.id, model)
        for j, req in group:
            keep_sent(con, j["id"], req)
        con.execute("INSERT INTO llm_batches (batch_id, task, model, n_jobs, submitted_at, status, input_gz) "
                    "VALUES (?,?,?,?,?,?,?) ON CONFLICT (batch_id) DO NOTHING",
                    (b.id, task["name"], model, len(group), jobqueue.now(), b.status,
                     gzip.compress(("\n".join(lines) + "\n").encode())))
        con.commit()
        print(f"[{task['name']}] Submitted batch {b.id}: {len(group)} jobs on {model} "
              f"(~{azure_openai.tokens(chr(10).join(lines)):,} tokens).")
    if waiting:
        raise jobqueue.Defer("Enqueued-token limit: " + ", ".join(f"{n} jobs wait for room on {m}"
                                                                 for m, n in waiting.items()) + " (next tick).")


def collect(con, task, job, line, sent):
    """Store or requeue one job from its batch output line (None if missing). sent: the line of its request. Returns the
    job's new status."""
    response = (line or {}).get("response") or {}
    body = response.get("body") or {}
    add_usage(con, job["id"], job["model"], body)
    try:
        if not line:
            raise ValueError("no result for this request in the batch output")
        if line.get("error") or response.get("status_code") != 200:
            err = line.get("error") or body.get("error") or {}
            failed = Filtered if err.get("code") == azure_openai.CONTENT_FILTER else ValueError
            raise failed(f"HTTP {response.get('status_code')}: {err.get('message') or err}")
        req = as_sent(task["request"](con, job), job, sent)
        data = parse_reply(body, req, lambda d: task["check"](con, job, d, req))
        task["store"](con, job, data, req, job["model"])
        jobqueue.complete(con, job)
        return "done"
    except ValueError as e:
        keep_rejected(con, job["id"], e)
        return jobqueue.fail(con, job, e, permanent=isinstance(e, jobqueue.Permanent))


def record(con, b, output=None):
    """Update the batch's row in llm_batches from Azure's batch object (and its raw output, once collected)."""
    c = b.request_counts
    counts = json.dumps({"total": c.total, "completed": c.completed, "failed": c.failed}) if c else None
    errors = "; ".join(e.message for e in (b.errors.data if b.errors else []) if e.message) or None
    ended = b.status in ENDED
    con.execute("UPDATE llm_batches SET status = ?, polled_at = ?, request_counts = ?, errors = ?, "
                "finished_at = COALESCE(finished_at, ?), output_gz = COALESCE(?, output_gz) WHERE batch_id = ?",
                (b.status, jobqueue.now(), counts, errors, jobqueue.now() if ended else None,
                 gzip.compress(output.encode()) if output is not None else None, b.id))
    con.commit()


def poll_batch(con, cl, task, batch_id, jobs):
    """Check one Azure batch. Once it has ended, store or requeue each of its jobs, committing one by one (a job holds
    the record it writes about, and what is done stays done if the run is killed), and delete its files on Azure."""
    counts = defaultdict(int)
    try:
        b = cl.batches.retrieve(batch_id)
        if not azure_openai.quota_full(b):
            hear(task)
    except openai.NotFoundError:
        # The batch is gone (e.g. the Azure resource was switched): its jobs go back to the queue, no attempt used.
        n = jobqueue.release(con, [j["id"] for j in jobqueue.still_waiting(con, jobs)])
        con.execute("UPDATE llm_batches SET status = 'gone', polled_at = ?, finished_at = COALESCE(finished_at, ?) "
                    "WHERE batch_id = ?", (jobqueue.now(), jobqueue.now(), batch_id))
        con.commit()
        print(f"[{task['name']}] Batch {batch_id} gone on Azure (404): its {n} jobs are queued again.")
        return {"released": n}
    except openai.APIError as e:
        hear(task, e)
        if isinstance(e, azure_openai.CONFIG_ERRORS):
            raise stop(e) from e
        raise
    record(con, b)
    if b.status == "completed":
        out, err = (heard(task, azure_openai.file_text, cl, f) for f in (b.output_file_id, b.error_file_id))
        record(con, b, output=out + err)
        lines = {**azure_openai.parse_lines(err), **azure_openai.parse_lines(out)}
        sent = azure_openai.parse_lines(gzip.decompress(bytes(con.execute(
            "SELECT input_gz FROM llm_batches WHERE batch_id = ?", (batch_id,)).fetchone()[0])).decode())
        for job in jobs:
            if not jobqueue.still_waiting(con, [job]):
                con.commit()
                continue
            custom_id = f"job-{job['id']}-{job['attempts']}"
            try:   # one reply that can't be stored (a bug) fails alone; the others are collected
                with db.savepoint(con):
                    status = collect(con, task, job, lines.get(custom_id), sent.get(custom_id))
            except Exception as e:
                line = lines.get(custom_id) or {}
                add_usage(con, job["id"], job["model"], (line.get("response") or {}).get("body"))   # rolled back with the rest
                status = jobqueue.item_failed(con, job, "store", e)
            con.commit()
            counts[status] += 1
        azure_openai.delete_files(cl, b)
        print(f"[{task['name']}] Batch {batch_id} collected: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    elif azure_openai.quota_full(b):
        counts["deferred"] += jobqueue.release(con, [j["id"] for j in jobqueue.still_waiting(con, jobs)])
        if hear_no_room(con, task, jobs[0]["model"], len(jobs), "the batch was refused by the enqueued-token limit"):
            con.execute("UPDATE llm_batches SET status = ? WHERE batch_id = ?", (NO_ROOM, batch_id))
        con.commit()   # no transaction while the files are deleted
        azure_openai.delete_files(cl, b)
        print(f"[{task['name']}] Batch {batch_id} refused by the enqueued-token limit; its {len(jobs)} jobs wait "
              f"for room (no attempt used).")
    elif b.status in ENDED:
        errors = "; ".join(e.message for e in (b.errors.data if b.errors else []) if e.message) or b.status
        for job in jobqueue.still_waiting(con, jobs):
            counts[jobqueue.fail(con, job, f"batch {b.status}: {errors}")] += 1
        print(f"[{task['name']}] Batch {batch_id} {b.status}: {errors}. Its {len(jobs)} jobs go round again.")
    else:
        c = b.request_counts
        print(f"[{task['name']}] Batch {batch_id} {b.status}" + (f": {c.completed}/{c.total} done" if c else ""))
    return counts


TASKS = {}   # name -> the registered spec


def register(name, *, versions, sweep, wanted, later, request, check, store, modes=None, sync_models=None):
    """Register an LLM task with the queue. versions(con) -> the versions with queued jobs; modes(con) -> {version:
    "sync" or "batch"} for versions not on the task's mode; sweep, wanted, later: as jobqueue.register(); request(con,
    job) -> the request (module docstring); check(con, job, data, request) raises ValueError on a reply that breaks a
    rule the schema can't express; store(con, job, data, request, model) writes the result; sync_models(con, version)
    -> the version's sync deployments (the pool's size)."""
    task = {"name": name, "request": request, "check": check, "store": store, "sync_models": sync_models,
            "said": {}}   # what Azure answered in the run under way (hear())
    TASKS[name] = task

    def setup():
        task["said"].clear()   # of a run that crashed
        cl = azure_openai.client()
        if cl is None:
            task["said"]["held"] = True
        return cl

    jobqueue.register(
        name,
        version=versions,
        modes=modes,
        sweep=sweep,
        wanted=wanted,
        later=later,
        errors=(ValueError, openai.APIError),
        setup=setup,
        workers=(lambda con, vs: workers(con, task, vs)) if sync_models else None,
        prepare=lambda con, cl, job: prepare(con, task, job),
        call=lambda cl, prepared, deadline, note: heard(task, call_waiting, cl, prepared, deadline, note),
        finish=lambda con, cl, job, prepared, completion: finish(con, task, job, prepared, completion),
        submit=lambda con, cl, jobs: submit_batches(con, cl, task, jobs),
        poll=lambda con, cl, batch_id, jobs: poll_batch(con, cl, task, batch_id, jobs),
        hold=monthly_limit,
        ended=lambda con: record_access(con, task))
