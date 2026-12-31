"""The tool for whether it all works: the views of operations/health.py as a reply."""
from typing import Annotated, Literal

import pandas as pd
from pydantic import Field

from figures import inputs
from questions import scope
from questions.reply import Link, carries_web_text, head, rows
from operations import health

View = Literal["status", "collection", "failures", "analyses", "quality", "costs"]
WHOLE = ("latest_collection", "progress", "engines", "per_month", "quotes_found_on_the_page")   # tables that `limit` doesn't cut
QUOTING = ("failures", "analyses")   # why a reply of the model was rejected quotes it
NEXT = {"failures": "An editor has them tried again on the Pipeline page. What still retries by itself is only in "
                    "latest_errors, which also has errors of work done since.",
        "analyses": "get_analysis_setup, include scores: how reliable each is"}


def get_health(con, view: Annotated[View, Field(description=(
                   "status: is it running, what waits, alerts; collection: how one went, answers, sources, pages and brands; "
                   "failures: what failed for good and what trying again costs; analyses: how far each LLM analysis is; quality: "
                   "what may skew the figures; costs"))] = "status",
               collection: Annotated[int | None, Field(description="view collection: its id. Default: the last that ended")] = None,
               compare_to: Annotated[int | None, Field(description="view collection: another one, set beside it")] = None,
               since: Annotated[str | None, Field(description=f"ISO date: from this day on (views {', '.join(health.DATED)})")] = None,
               limit: scope.Limit = 20, from_row: scope.FromRow = 0):
    found = health.view(con, view, collection, compare_to, since)
    f = found.pop("f", None)
    out = {"view": view, "link": Link(inputs.address("/configuration/health", view=None if view == "status" else view,
                                                     collection=collection, compare_to=compare_to, since=since, from_row=from_row)),
           **(head(f) if f else {}),
           **{k: rows(v, None if k in WHOLE else limit, from_row if k == "rows" else 0) if isinstance(v, pd.DataFrame) else v
              for k, v in found.items()}, **({"next": NEXT[view]} if view in NEXT else {})}
    return carries_web_text(out) if view in QUOTING else out


TOOLS = [get_health]
