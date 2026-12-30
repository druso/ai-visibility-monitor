"""The tools that finish a change or take one back, whatever it is of (changes.py). KINDS is what can be changed: a new kind
is a line here, a tool that prepares it, and its tables in editor.WRITES."""
from typing import Annotated

from pydantic import Field

import changes
from dashboards import edits
from questions.reply import Link

KINDS = {k.table: k for k in (edits.KIND,)}


def apply_change(con, who, prepared: Annotated[int, Field(description="the number that the preview gave")]):
    done = changes.apply(con, KINDS, prepared, who)
    return {**done, "page": Link(done["page"])}


def undo_change(con, who, change: Annotated[int, Field(description=(
        "a change of get_history, by its number: everything from it on is taken back, for that one item"))]):
    return changes.undo(con, KINDS, change, who)
