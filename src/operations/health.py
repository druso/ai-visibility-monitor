"""The views of the pipeline's health, as the web app's Configuration › Health and the MCP tool get_health show them: what
runs and what waits, how one collection went, what failed, how far the LLM analyses are, what may skew the figures, what it
costs. Each is a dict; a DataFrame in it is a table, the main one under "rows" with what its rows are in "rows_are". `since`:
a day (YYYY-MM-DD) from which on the dated things are listed. No Streamlit."""
import pandas as pd

import config
from figures import basis, inputs
from figures.fields import CannotAnswer
from operations import collection as collection_, quality, status as ops
from storage import health, redo_requests, retries, schedule

MOST = 500   # rows read of a list that only grows


def status(con, since=None):
    s, checks = ops.status(con), ops.checks(con)
    beat = s["heartbeat"]
    listed = ops.collections(con, MOST)
    jobs, _ = ops.jobs(con)
    return {"running": s["enabled"], "ready": ops.ready(checks), "collects_every": s["collect_every"],
            "last_collection": s["last_collection"], "next_collection": s["next_collection"],
            "under_way": health.under_way_line(con), "last_sign_of_life": beat and beat["at"],
            "versions": ops.core_versions(beat)[0],
            "not_ok": [f"{c['check']}: no" + ("" if c.get("address") else f". {c['detail']}")
                       + ("" if c["required"] else " (it runs without)") for c in checks if not c["ok"]]
            + health.unusually_low(con),
            "failed_for_good": len(retries.failed(con)),
            "waiting_or_at_work": [f"{r['jobs']} {r['task']} {r['status']}" for r in jobs.to_dict("records")
                                   if r["status"] not in ("done", "failed")],
            "asked_to_run_again": [f"{r['about'].replace('`', '')}: {r['state']}" for r in redo_requests.open_requests(con)],
            "latest_collection": _latest(con),
            "rows": _since(listed, "due_at", since).rename(columns={"id": "collection", "due_at": "of"}),
            "rows_are": "the collections, latest first"}


def _latest(con):
    """Per provider and engine of each provider's latest ended collection: when it was due, the answers received of those
    asked, the searches that showed no AI Overview, what failed, and whether its sources are in order."""
    history = health.history(con)
    last = {r["provider"]: max((x["due_at"], x["collection_id"]) for x in history if x["provider"] == r["provider"])
            for r in history}
    return pd.DataFrame([
        {"engine": r["engine"], "provider": r["provider"], "of": schedule.minute(r["due_at"]),
         "asked": r["answers"] + r["no_answer"] + r["unreadable"] + r["failed"], "answers": r["answers"],
         "no_ai_overview": r["no_answer"], "failed": r["failed"], "unreadable": r["unreadable"], "sources": _sources(r)}
        for r in history if (r["due_at"], r["collection_id"]) == last[r["provider"]]], dtype=object)


def _sources(row):
    """Whether a collection's sources of an engine are in order, in words (storage/health.py)."""
    if row["state"] in health.FLAGGED:
        return f"{row['state']}: {health.figures(row)}"
    if row["state"] == health.NOT_LOOKED_UP:
        return "not looked up: the settings forbid looking its redirects up"
    if row["low"]:
        return f"unusually low: {row['with_sources']} of {row['told']} answers cite a source"
    return "in order" if row["state"] == "ok" else f"not judged: {row['state']}"


def collection(con, id_=None, compare_to=None):
    """How a collection went (none given: the last that ended), and with `compare_to` another one beside it."""
    f, reports = inputs.no_window(con), []
    for wanted in (id_, *([compare_to] if compare_to is not None else [])):
        row = collection_.pick(con, wanted)
        if row is None:
            raise CannotAnswer(f"no collection {wanted}: view status lists them" if wanted is not None else "no collection yet")
        reports.append(collection_.report(con, f, row))
    out, names = reports[0], inputs.prompt_names(con)
    if compare_to is not None:
        out = collection_.side_by_side(*reports)
    notes = ["One collection gives counts and examples, not rates.",
             "no_answer is normal for Google AI Overview: Google showed none.",
             "An engine without sources is a fault of ours, never a finding."]
    if not out["collection"]["ended_at"]:
        notes.insert(0, "It is still under way: these figures will move.")
    if any(r.get("unusually_low") for r in out["engines"]):
        notes.insert(0, f"unusually_low: under {config.SOURCE_HEALTH['low_share']:.0%} of the answers cite a source, where every "
                        "engine normally does in more: its replies may be read wrongly.")
    out["without_an_answer"] = [{"prompt": names[r["prompt_id"]], **{k: v for k, v in r.items() if k != "prompt_id"}}
                                for r in out["without_an_answer"]]
    return {"us": basis.us(f), **out, "notes": notes,
            **{k: pd.DataFrame(out[k], dtype=object) for k in collection_.KEYS}}


def failures(con, since=None):
    found = [r for r in retries.failed(con) if not since or (r["at"] or "") >= since]
    return {"trying_all_again": f"{retries.total(found)}" if found else "nothing failed for good",
            "what_trying_again_does": {k: v for k, v in retries.KINDS.items() if any(r["what"] == k for r in found)},
            "rows": pd.DataFrame([{"what": r["what"], "id": r["id"], "about": r["item"], "reason": r["reason"], "at": r["at"],
                                   "attempts": r["attempts"], "again": r["price"]} for r in found], dtype=object),
            "rows_are": "what failed for good", "latest_errors": ops.job_errors(con, MOST).drop(columns="model")}


def analyses(con, since=None):
    return {"month": _month(con), "progress": quality.llm_marks(con),
            "rows": _since(quality.rejections(con, MOST).drop(columns="rejected"), "updated_at", since),
            "rows_are": "replies of the model that a check refused, latest first"}


def data_quality(con, _since=None):
    """Of the default window, whose Filters are under "f"."""
    f = basis.every_prompt(inputs.filters(con))
    false = quality.false_matches(con, f)
    return {"f": f, "engines": quality.answers_by_engine(con, f), "quotes_found_on_the_page": quality.page_quotes(con, f),
            "false_matches": false[(false["flagged"] > 0) | (false["confirmed"] > 0)],
            "pages_by_state": ops.pages(con), "sites_hard_to_read": quality.scraping(con, MOST), "rows": ops.thin_pages(con),
            "rows_are": f"pages read with under {config.SCRAPER['min_words']} words, which no page analysis reads"}


def costs(con, since=None):
    per_month, per_collection = ops.costs(con)
    if since and len(per_month):
        per_month = per_month[per_month.index >= since[:7]]
        per_collection = per_collection[per_collection.index >= since]
    return {"llm_this_month": _month(con), "per_month": per_month.reset_index(), "rows": per_collection.reset_index(),
            "rows_are": "per collection, latest first",
            "note": "Recorded from the providers' replies, or estimated from list prices."}


def _since(df, column, since):
    return df[df[column] >= since] if since else df


def _month(con):
    m = ops.azure_month(con)
    return (f"${m['spent']:.2f} spent on LLM analyses this month, " + ("with no limit" if m["limit"] is None else
            f"of a limit of ${m['limit']:.2f}" + (": reached, so they wait for next month" if m["reached"] else "")))


VIEWS = {"status": status, "collection": collection, "failures": failures, "analyses": analyses, "quality": data_quality,
         "costs": costs}
DATED = ("status", "failures", "analyses", "costs")   # those that take `since`


def view(con, name, collection_id=None, compare_to=None, since=None):
    """One of VIEWS with what was asked of it. Raises CannotAnswer."""
    inputs.is_since(since)
    if since and name not in DATED:
        raise CannotAnswer(f"since goes with the views {', '.join(DATED)}")
    if name == "collection":
        return collection(con, collection_id, compare_to)
    if collection_id is not None or compare_to is not None:
        raise CannotAnswer("collection and compare_to go with view collection")
    return VIEWS[name](con, since)
