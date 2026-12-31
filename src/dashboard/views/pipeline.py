"""Pipeline: is everything connected, start or pause the pipeline, and follow what it does (collections, queue, Azure
batches, logs), with the full export."""
import hashlib

import pandas as pd
import streamlit as st

import config
from dashboard.views import common as c
from operations import quality
from operations import status as ops
from storage import alerts, config_tables, db, export, health, redo_requests, retries, schedule


def _fresh(fn, *args):
    """Uncached: this page shows live state."""
    con = db.connect()
    try:
        return fn(con, *args)
    finally:
        con.close()


def _act(key, action, *args, said):
    """A button's work: action(con, *args), before the page is drawn again. Streamlit calls it with the arguments the
    button was drawn with, so what the person saw is what action() compares with today's data. Whatever happens is
    said (_said(key)): said(its result), or the ConfigError of something that changed since."""
    con = db.connect()
    try:
        st.session_state[key] = ("success", said(action(con, *args)))
    except config_tables.ConfigError as e:
        st.session_state[key] = ("error", f"{str(e)[0].upper()}{str(e)[1:]}.")
    finally:
        con.close()


def _said(key):
    if key in st.session_state:
        kind, text = st.session_state.pop(key)
        (st.success if kind == "success" else st.error)(text)


def _past(editor):
    """The requests about the past: those that wait for an OK or are at work, then the last ones over."""
    st.subheader("The past made again")
    _said("answered")
    rows, over = _fresh(redo_requests.open_requests), _fresh(redo_requests.last_done)
    st.caption("Past records change only when someone asks: from Configuration, below under Failed work, or with "
               "`python src/redo.py`. The LLM analyses that this brings wait here until someone says yes or no.")
    for r in rows:
        _request(r, editor)
    if not rows:
        st.caption("Nothing is waiting or at work.")
    if over:
        with st.expander(f"The last ones over ({len(over)})"):
            st.dataframe(pd.DataFrame(over)[["id", "about", "state", "did", "editor", "requested_at"]],
                         hide_index=True, width="stretch", column_config={
                             "did": st.column_config.TextColumn("what it did", width="large")})


def _request(r, editor):
    """An open request, with yes and no."""
    with st.container(border=True):
        st.markdown(f"**{r['about']}** · {r['state']}")
        st.caption(f"Request {r['id']}, by {r['editor']}, {r['requested_at'][:16]} UTC."
                   + (f" {r['did']}." if r["did"] else ""))
        if r["links"][0]:
            st.caption(f"{redo_requests.links_text(*r['links'])}; given up once no route could be used for "
                       f"{alerts.GIVE_UP_AFTER.days} days.")
        cost = redo_requests.money(r["cost"], r["roughly"])
        if r["waits"]:
            st.markdown(f"**{redo_requests.analyses(r['waits'])}** wait{'s' * (r['waits'] == 1)} for an OK, estimated "
                        f"cost **{cost}**.")
        yes, no = st.columns(2)
        if r["answerable"]:
            yes.button(f"Approve {r['waits']:,} ({cost})", key=f"past_yes_{r['id']}", type="primary",
                       disabled=not editor, icon=":material/check:", on_click=_act,
                       args=("answered", redo_requests.approve, editor, r["id"], r["waits"], r["cost"]),
                       kwargs={"said": lambda n: f"{redo_requests.analyses(n)} approved: the next ticks of a running "
                                                 "pipeline run what was approved."})
        if r["declinable"]:
            no.button("Decline" if r["answerable"] else "Stop", key=f"past_no_{r['id']}", disabled=not editor,
                      icon=":material/close:", on_click=_act,
                      args=("answered", redo_requests.decline, editor, r["id"]),
                      kwargs={"said": lambda n: f"Request {r['id']} is over: {redo_requests.analyses(n)} declined."})


def _failed(editor):
    st.subheader("Failed work")
    _said("retried")
    rows = _fresh(retries.failed)
    # Streamlit keeps a selection as row numbers: a list with other lines is another table, with none selected.
    table = "failed_work_" + hashlib.sha256(repr([(r["what"], r["id"]) for r in rows]).encode()).hexdigest()[:12]
    before = st.session_state.get("failed_table")
    st.session_state["failed_table"] = table
    if before not in (None, table) and _selected(st.session_state.get(before)):
        st.warning("The list has changed, and what was selected with it: select again.")
    if not rows:
        return st.caption("Nothing to try again.")
    st.caption("What failed for good, and nothing tries again by itself: replies of the latest collection (an older one "
               "buys nothing more), links that led to no page, pages whose automatic retries are used up, crashed page "
               "fetches and LLM analyses. Trying again starts the attempts over; a page gets one more fetch. LLM "
               "analyses that a link's reply brings wait for an OK above.")
    event = st.dataframe(pd.DataFrame(rows)[["what", "item", "reason", "at", "attempts", "price"]], hide_index=True,
                         width="stretch", on_select="rerun", selection_mode="multi-row", key=table,
                         column_config={"item": st.column_config.TextColumn(width="large"),
                                        "reason": st.column_config.TextColumn(width="large"),
                                        "price": st.column_config.TextColumn("trying again costs")})
    picked = [rows[i] for i in _selected(event)]
    label = f"Try the {len(picked)} selected again" if picked else f"Try all {len(rows)} again"
    st.button(f"{label} ({retries.total(picked or rows)})", disabled=not editor, key="failed_again",
              icon=":material/replay:", on_click=_try_again, args=(editor, picked or rows, not picked))


def _selected(event):
    return event["selection"]["rows"] if event else []


def _try_again(editor, shown, everything):
    st.session_state.pop("failed_table", None)   # whatever happens, the page says it: no word about the selection too
    _act("retried", retries.again_as_shown, editor, shown, everything, said=lambda done: (
        ", ".join(f"{what} {n}" for what, n in done.items()) or "Nothing")
        + " queued: the next ticks of a running pipeline do the work.")


def render(f=None):
    st.title("Pipeline")
    try:
        checks = _fresh(ops.checks)
    except Exception as e:   # the database itself is unreachable: say so, nothing else can work
        st.error(f"The settings app can't use the database ({db.location()}): {type(e).__name__}: {e}")
        return
    state, rhythm = _fresh(ops.status), _fresh(schedule.phrase)
    if state["enabled"]:
        st.success(f"**Running.** Each tick (every 15 min) collects when due ({rhythm}), "
                   "retries failures and works the queue (page fetches, LLM analyses).", icon=":material/play_circle:")
    else:
        st.warning("**Paused.** Ticks only record their heartbeat, load the analyses' definitions and read past "
                   "records again when asked to: no collection, no queue work, no spend.",
                   icon=":material/pause_circle:")
    given_up = (f"LLM work that has waited {alerts.GIVE_UP_AFTER.days} days is given up once Azure has refused us for "
                "as long, until it is queued again under Failed work, below.")
    pages_given_up = (f" A page that has waited {alerts.GIVE_UP_AFTER.days} days for it is given up once it has "
                      "refused us for as long.")
    for provider, v in state["rejected_keys"].items():
        of_pages = pages_given_up if provider == "oxylabs" else ""
        if v.get("reason") == "quota used up":
            st.error(f"**{provider}: quota used up** since {v['since'][:16]} UTC ({v['error']}). Its work waits, "
                     "untouched, and each tick tries again with one request; it carries on once the plan renews or "
                     f"is raised.{of_pages}", icon=":material/money_off:")
        elif v.get("reason") == alerts.NOT_REACHABLE:
            st.warning(f"**{provider} can't be reached** since {v['since'][:16]} UTC, last met {v['last'][:16]} UTC "
                       f"({v['error']}). There is nothing to fix on our side: this clears at the next call that works. "
                       f"Queued work is tried again by itself; {given_up}", icon=":material/cloud_off:")
        elif v.get("reason") == alerts.NO_ROOM:
            st.warning(f"**{provider} takes no work** since {v['since'][:16]} UTC, last tried {v['last'][:16]} UTC: it "
                       f"refuses a single request for its quota while none of our batches is open ({v['error']}). "
                       f"Check the deployment's quota. Each tick tries again; {given_up}", icon=":material/block:")
        else:
            st.error(f"**{provider} rejected its key** since {v['since'][:16]} UTC ({v['error']}). Its work waits, "
                     "untouched, and each tick tries again; fix the key (Railway variables) and it carries on. "
                     + (given_up if provider == "azure" else of_pages.strip()),
                     icon=":material/key_off:")
    for a in _fresh(ops.source_health_alerts):
        (st.error if a["state"] in ("no sources", health.UNREADABLE) else st.warning)(
            f"**Source health: {a['line']}.** See Source health below.", icon=":material/link_off:")
    cols = st.columns(3)
    cols[0].metric("Collection slot", schedule.minute(state["last_collection"] or "none yet"),
                   help="The time (UTC) the last scheduled collection stands for: whole intervals after the schedule's "
                        "start. A late tick or a collection by hand doesn't move it.")
    cols[1].metric("Next collection", schedule.minute(state["next_collection"]),
                   help=f"The slot plus the interval ({rhythm}: Configuration › Schedule), UTC, give or "
                        "take 10 minutes. If none can open then (no key), the next tick tries again.")
    beat = state["heartbeat"]
    cols[2].metric("Last tick heartbeat", (beat or {}).get("at", "none yet")[:16],
                   help="The cron service (python src/tick.py) runs every 15 minutes and records this even while paused.")
    line, differ = ops.core_versions(beat)
    if differ:
        st.warning(f"{line}.", icon=":material/difference:")
    else:
        st.caption(f"{line}.")

    st.subheader("Checks")
    st.dataframe(pd.DataFrame([{"": "✅" if x["ok"] else ("❌" if x["required"] else "⚠️"), "check": x["check"],
                                "detail": x["detail"]} for x in checks]),
                 hide_index=True, width="stretch",
                 column_config={"": st.column_config.TextColumn(width="small"),
                                "detail": st.column_config.TextColumn(width="large")})
    if st.button("Check again", icon=":material/refresh:"):
        st.rerun()

    st.subheader("Start or pause")
    editor = c.editor_form("pipeline")
    ok = ops.ready(checks)
    left, right = st.columns(2)
    with left:
        start = st.button("Start the pipeline", type="primary", disabled=not (editor and ok) or state["enabled"],
                          icon=":material/play_arrow:",
                          help="Every required check must pass. The next collection opens as said above; every tick "
                               "fetches cited pages and runs LLM analyses.")
    with right:
        pause = st.button("Pause the pipeline", disabled=not editor or not state["enabled"],
                          icon=":material/pause:", help="The next tick stops: a tick already running finishes.")
    if not ok:
        st.caption("Start is disabled until every required check passes.")
    if start or pause:
        con = db.connect()
        try:
            config_tables.set_scheduler(con, editor, bool(start))
        finally:
            con.close()
        st.rerun()
    if state["enabled"]:
        st.caption(f"Collection {rhythm} (Configuration › Schedule); ticks every 15 minutes on "
                   "the Railway cron service. Changes are logged (Configuration › Change log).")

    st.subheader("Collections")
    collections = _fresh(ops.collections)
    if collections.empty:
        st.caption("No collection yet.")
    else:
        if line := _fresh(health.under_way_line):
            st.caption(f":material/hourglass_top: {line}")
        st.dataframe(collections, hide_index=True, width="stretch")
        latest = int(collections.iloc[0]["id"])
        by = _fresh(ops.replies, latest)
        st.caption(f"Collection {latest}: replies by engine and state")
        st.dataframe(by.pivot_table(index="engine", columns="status", values="n", fill_value=0), width="stretch")

    st.subheader("Source health")
    sh = _fresh(ops.source_health)
    if sh.empty:
        st.caption("No collection has ended yet.")
    else:
        pct = st.column_config.NumberColumn(format="percent")
        st.dataframe(sh, hide_index=True, width="stretch", column_config={
            "share": pct, "base_share": pct,
            "per_answer": st.column_config.NumberColumn("sources per answer", format="%.1f"),
            "base_per_answer": st.column_config.NumberColumn(format="%.1f")})
        rule = config.SOURCE_HEALTH
        st.caption(f"Per ended collection and engine, over its answers: the share of answers citing a source and "
                   f"cited sources per answer, against the median of the engine's previous {rule['baseline_runs']} "
                   f"unflagged collections. Flagged under {rule['fall']:.0%} of it (from {rule['min_runs']} earlier "
                   "ones), with no source at all, when more than a third of the replies can't be read, or when an "
                   "answer doesn't tell which pages it cites (roles unknown). Fewer than "
                   f"{rule['min_answers']} answers aren't judged, nor sources the settings forbid looking up.")

    st.subheader("Costs")
    azure = _fresh(ops.azure_month)
    if azure["reached"]:
        st.warning(f"**Azure's monthly limit is reached** ({azure['spent']:.2f} of {azure['limit']:.2f} USD). LLM work "
                   "waits for next month; collection carries on.", icon=":material/money_off:")
    st.metric("Azure this month", f"{azure['spent']:.2f} USD"
              + (f" of {azure['limit']:.2f}" if azure["limit"] is not None else ", no limit set"),
              help="LLM work waits for next month (UTC) once the limit is reached: llm_monthly_limit_usd in "
                   "settings.yaml. Collection has no limit.")
    per_month, per_collection = _fresh(ops.costs)
    if per_month.empty:
        st.caption("Nothing spent yet.")
    else:
        for col, table in zip(st.columns(2), (per_month, per_collection)):
            col.dataframe(table, width="stretch", column_config={
                k: st.column_config.NumberColumn(format="$%.3f" if k.endswith("USD") else "%d") for k in table})
        st.caption("Estimates: the configured price of each request (Oxylabs, Bright Data) and of Azure's token counts, "
                   "recorded as the replies arrive. Page fetches and LLM work count under the latest collection "
                   "started by then.")

    st.subheader("Queue")
    jobs, spent = _fresh(ops.jobs)
    if jobs.empty:
        st.caption("No queue jobs yet.")
    else:
        table = jobs.pivot_table(index="task", columns="status", values="jobs", aggfunc="sum", fill_value=0)
        table = table.join(spent.set_index("task"), how="left")
        st.dataframe(table, width="stretch")
        errors = _fresh(ops.job_errors)
        if len(errors):
            with st.expander(f"Recent errors ({len(errors)}): a queued job with an error is waiting for its retry"):
                st.dataframe(errors, hide_index=True, width="stretch")
    st.caption("LLM analyses: how far the answers and pages that need each one are")
    c.llm_marks(_fresh(quality.llm_marks))
    st.caption("Pages by scraper status")
    st.dataframe(_fresh(ops.pages).set_index("status").T, width="stretch")
    thin = _fresh(ops.thin_pages)
    if len(thin):
        with st.expander(f"Thin pages ({len(thin)}): fetched, but under {config.SCRAPER['min_words']} words of text"):
            st.caption("Page analyses skip them. Usually a bot or paywall page, or a page built in the browser that "
                       "the rendered route couldn't read either; `python src/scraper.py --refetch-page <id or URL>` "
                       "tries again.")
            st.dataframe(thin, hide_index=True, width="stretch")

    _past(editor)
    _failed(editor)

    st.subheader("Azure OpenAI batches")
    b = _fresh(ops.batches)
    st.dataframe(b, hide_index=True, width="stretch") if len(b) else st.caption("No batch yet.")

    st.subheader("Logs")
    logs = _fresh(ops.logs)
    if logs.empty:
        st.caption("No run logged yet.")
    else:
        event = st.dataframe(logs, hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row",
                             key="logs_table")
        rows = event.selection.rows if event and event.selection else []
        if rows:
            st.code(_fresh(ops.log, int(logs.iloc[rows[0]]["id"]))["text"] or "(empty)", language=None)
        else:
            st.caption("Select a run to read its output.")

    st.subheader("Download the logs")
    st.caption("A zip with every run's log (logs/runs/) and every Azure batch's request and result lines "
               "(batches/). It holds no database: there is no backup of production. A full export of the database "
               "is `python src/export.py export <zip>` from a laptop (best effort).")
    if st.button("Prepare download", icon=":material/archive:"):
        with st.spinner("Collecting the logs…"):
            st.session_state["logs_zip"] = export.build_logs_export()
    if "logs_zip" in st.session_state:
        st.download_button(f"Download zip ({len(st.session_state['logs_zip']) / 1e6:.1f} MB)",
                           st.session_state["logs_zip"], mime="application/zip",
                           file_name=f"geo_logs_{pd.Timestamp.now(tz='UTC'):%Y%m%dT%H%MZ}.zip")
