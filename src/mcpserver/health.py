"""The tool for whether it all works: what runs and what waits, how one collection went, what failed, how far the LLM
analyses are, what may skew the figures, what it costs."""
from typing import Annotated, Literal

from pydantic import Field

import config
from figures import basis, inputs
from mcpserver import scope
from mcpserver.reply import Invalid, carries_web_text, head, rows
from operations import collection as collection_, quality, status as ops
from storage import health, redo_requests, retries

View = Literal["status", "collection", "failures", "analyses", "quality", "costs"]
SINCE = ("status", "failures", "analyses", "costs")   # the views that list things with a date


def get_health(con, view: Annotated[View, Field(description=(
                   "status: is it running, what waits, alerts; collection: how one went, answers, sources, pages and brands; "
                   "failures: what failed for good and what trying again costs; analyses: how far each LLM analysis is; quality: "
                   "what may skew the figures; costs"))] = "status",
               collection: Annotated[int | None, Field(description="view collection: its id. Default: the last that ended")] = None,
               compare_to: Annotated[int | None, Field(description="view collection: another one, set beside it")] = None,
               since: Annotated[str | None, Field(description=f"ISO date: from this day on (views {', '.join(SINCE)})")] = None,
               limit: scope.Limit = 20, from_row: scope.FromRow = 0):
    inputs.is_since(since)
    if since and view not in SINCE:
        raise Invalid(f"since goes with the views {', '.join(SINCE)}")
    if (collection is not None or compare_to is not None) and view != "collection":
        raise Invalid("collection and compare_to go with view collection")
    if view == "collection":
        return {"view": view, **_collection(con, collection, compare_to, limit)}
    return {"view": view, **{"status": _status, "failures": _failures, "analyses": _analyses, "quality": _quality,
                             "costs": _costs}[view](con, since, limit, from_row)}


# ---- status ----------------------------------------------------------------------------------------------------------

def _status(con, since, limit, from_row):
    s, checks = ops.status(con), ops.checks(con)
    beat = s["heartbeat"]
    listed = ops.collections(con, 500)
    listed = listed[listed["due_at"] >= since] if since else listed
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
            "rows": rows(listed.rename(columns={"id": "collection", "due_at": "of"}), limit, from_row),
            "rows_are": "the collections, latest first"}


# ---- collection ------------------------------------------------------------------------------------------------------

def _collection(con, id_, compare_to, limit):
    f = inputs.no_window(con)
    reports = []
    for wanted in (id_, *([compare_to] if compare_to is not None else [])):
        row = collection_.pick(con, wanted)
        if row is None:
            raise Invalid(f"no collection {wanted}: view status lists them" if wanted is not None else "no collection yet")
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
    without = [{"prompt": names[r.pop("prompt_id")], **r} for r in out.pop("without_an_answer")]
    tables = {k: rows(out.pop(k), limit) for k in ("engines", "brands", "cited", "page_types", "pages")}
    return {"us": basis.us(f), **out, "notes": notes, **tables, "without_an_answer": rows(without, limit)}


# ---- The other views -------------------------------------------------------------------------------------------------

def _failures(con, since, limit, from_row):
    found = [r for r in retries.failed(con) if not since or (r["at"] or "") >= since]
    listed = [{"what": r["what"], "id": r["id"], "about": r["item"], "reason": r["reason"], "at": r["at"],
               "attempts": r["attempts"], "again": r["price"]} for r in found]
    return carries_web_text({   # a rejected reply's reason quotes it
        "trying_all_again": f"{retries.total(found)}" if found else "nothing failed for good",
        "what_trying_again_does": {k: v for k, v in retries.KINDS.items() if any(r["what"] == k for r in found)},
        "rows": rows(listed, limit, from_row),
        "latest_errors": rows(ops.job_errors(con, limit).drop(columns="model")),
        "next": "An editor has them tried again on the Pipeline page. What still retries by itself is only in "
                "latest_errors, which also has errors of work done since."})


def _analyses(con, since, limit, from_row):
    done = quality.llm_marks(con)
    rejected = quality.rejections(con, 500).drop(columns="rejected")
    rejected = rejected[rejected["updated_at"] >= since] if since else rejected
    return carries_web_text({"progress": rows(done, 60), "month": _month(con),
                             "test_scores": "get_analysis_setup, include scores",
                             "rows": rows(rejected, limit, from_row),
                             "rows_are": "replies of the model that a check refused, latest first"})


def _quality(con, _since, limit, from_row):
    f = basis.every_prompt(inputs.filters(con))
    false = quality.false_matches(con, f)
    thin = ops.thin_pages(con)
    return {**head(f), "engines": rows(quality.answers_by_engine(con, f)),
            "quotes_found_on_the_page": rows(quality.page_quotes(con, f)),
            "false_matches": rows(false[(false["flagged"] > 0) | (false["confirmed"] > 0)], limit),
            "pages_by_state": ops.pages(con), "sites_hard_to_read": rows(quality.scraping(con, limit)),
            "rows": rows(thin, limit, from_row),
            "rows_are": f"pages read with under {config.SCRAPER['min_words']} words, which no page analysis reads"}


def _costs(con, since, limit, from_row):
    per_month, per_collection = ops.costs(con)
    if since and len(per_month):
        per_month = per_month[per_month.index >= since[:7]]
        per_collection = per_collection[per_collection.index >= since]
    return {"llm_this_month": _month(con), "per_month": rows(per_month.reset_index()),
            "rows": rows(per_collection.reset_index(), limit, from_row), "rows_are": "per collection, latest first",
            "note": "Recorded from the providers' replies, or estimated from list prices."}


def _month(con):
    m = ops.azure_month(con)
    return (f"${m['spent']:.2f} spent on LLM analyses this month, " + ("with no limit" if m["limit"] is None else
            f"of a limit of ${m['limit']:.2f}" + (": reached, so they wait for next month" if m["reached"] else "")))


TOOLS = [get_health]
