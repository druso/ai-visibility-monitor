"""The guide: how to work with the data, and what is known about improving AI visibility. One topic a file (guide/<topic>.md:
kind, about, reviewed, then the text), written as docs/guide_sources.md says, which also holds the evidence. Also the line a
reply carries to point to a topic, since what a tool's reply says is followed more than what was said at the start."""
from datetime import date, timedelta
from functools import cache
from pathlib import Path
from typing import Annotated

from pydantic import Field

from questions.reply import Invalid

TOPICS_DIR = Path(__file__).parent.parent / "guide"
OLD_AFTER = timedelta(days=183)   # since a topic's review, after which its reply says so

# The topic that goes with each action rule (figures/actions.py), and the one that judges what was done.
RULE_TOPICS = {
    **dict.fromkeys(("own_the_source", "strengthen_page", "fix_broken_page", "displace_competitor"), "own_pages"),
    **dict.fromkeys(("get_onto_page", "lift_on_page", "counter_risk", "reseller_cited"), "earned_mentions"),
    "seo_gap": "engines",
}
JUDGE = "check_an_action"

# Ends the reply of a practice topic: without it, assistants answered from the text alone, reading nothing of the project.
GROUND = ("This is general knowledge, not yet an answer. First run the Here calls of the claims you will use, and say what "
          "this project's own data shows for each, or that it can't show it.")


@cache
def topics():
    """{name: {kind, about, reviewed, text}}, those on the data first."""
    found = {}
    for path in TOPICS_DIR.glob("*.md"):
        header, text = path.read_text(encoding="utf-8").split("\n\n", 1)
        found[path.stem] = {**dict(line.split(": ", 1) for line in header.splitlines()), "text": text.strip()}
    return dict(sorted(found.items(), key=lambda x: (x[1]["kind"], x[0])))


def reply(topic, today):
    """What get_guide says on this day."""
    known = topics()
    if topic is None:
        return {"topics": [{"topic": name, **{k: t[k] for k in ("kind", "about", "reviewed")}}
                           for name, t in known.items()], "next": "with topic: one in full"}
    if topic not in known:
        raise Invalid(f"no guide topic {topic!r}. Topics: {', '.join(known)}")
    t = known[topic]
    old = today - date.fromisoformat(t["reviewed"]) > OLD_AFTER
    return {"topic": topic, "kind": t["kind"], "reviewed": t["reviewed"],
            **({"old": f"not reviewed since {t['reviewed']}: say so"} if old else {}), "text": t["text"],
            **({"next": GROUND} if t["kind"] == "practice" else {})}


def get_guide(con, topic: Annotated[str | None, Field(description="one topic, in full; without it, the list")] = None):
    return reply(topic, date.today())


def before_advice(rules):
    """The line of a reply that lists actions of these rules, or nothing."""
    if not rules:
        return {}
    named = ", ".join(dict.fromkeys(RULE_TOPICS[r] for r in rules))
    return {"guide": f"Before advising on these: get_guide {named}. To judge one afterwards: {JUDGE}."}


def point(*lines):
    """The reply's `guide` key from the lines that apply, or nothing."""
    said = " ".join(line for line in lines if line)
    return {"guide": said} if said else {}


TOOLS = [get_guide]
