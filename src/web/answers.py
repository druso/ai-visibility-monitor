"""The answers: the list with its search and filters (find_answers), and one with everything about it (get_answer)."""
from dataclasses import replace

from figures import answers, ask, basis, columns, inputs
from figures.fields import CannotAnswer
from storage import config_tables, health
from web import address, reading, text

ROWS = 50   # a page of the list
SORTS = ("newest", "oldest")


async def show(visit):
    asked = address.read(visit.request, *address.VIEW, *address.SAID, "words", "from_row", branded=address.KINDS, sort=SORTS)
    return await reading.show(visit, "answers.html", read, asked)


def read(con, asked):
    common = {"asked": asked, "kinds": address.KINDS, "sorts": SORTS, "branded": asked.get("branded", "both")}
    if not health.any_ended(con):
        return {**common, "f": None}
    f, words, start = reading.filters(con, asked, "both"), asked.get("words"), asked.get("from_row", 0)
    try:
        found = answers.listed(con, f, words, asked.get("sort") == "oldest")
        looked_in = answers.listed(con, replace(f, fields=None), words) if f.fields else found
    except answers.BadSearch as e:
        raise CannotAnswer(f"words: {e}") from None
    if start and start >= len(found):
        raise CannotAnswer(f"from_row {start} is past the end: there are {len(found)} answers")
    names = inputs.prompt_names(con)
    return {**common, "f": f, "us": basis.us(f), "choices": reading.choices(con, f, asked), "values": _values(con),
            "rows": [{**r, "prompt": names[r["prompt_id"]]} for r in found.iloc[start:start + ROWS].to_dict("records")],
            "total": len(found), "start": start, "size": ROWS,
            "notes": columns.unread_notes(con, inputs.field_names(asked.get("fields")), looked_in["answer_id"], "answer")}


def _values(con):
    """What the analyses can have found, for the form: [(field, [its values])], of the fields with fixed values."""
    return [(x["name"], x["values"]) for a in ask.data_model(con)["analyses"] for x in a["fields"]
            if x["values"] and x["kind"] != "stances"]


async def show_one(visit):
    asked = address.read(visit.request, "perspective")
    return await reading.show(visit, "answer.html", read_one, asked, address.number(visit.request.path_params["answer"]))


def read_one(con, asked, number):
    f = inputs.no_window(con, asked.get("perspective"))
    found = number is not None and answers.answer(con, f, number)
    if not found:
        return None
    s, quotes = found["sources"], found["quotes"].groupby("source_id")[["kind", "text"]].apply(
        lambda q: q.to_dict("records")).to_dict() if len(found["quotes"]) else {}
    sources = [{**r, "quotes": quotes.get(r["source_id"], [])} for r in s.astype(object).where(s.notna(), None).to_dict("records")]
    roles = [(label, [r for r in sources if r["role"] == role])
             for role, label in [*answers.ROLES.items(), (None, answers.ROLE_UNKNOWN)]]
    return {"asked": asked, "us": basis.us(f), "a": found["answer"], "previous": found["previous_id"],
            "brands": found["brands"], "false_matches": found["false_matches"],
            "text": text.markdown(found["answer"]["answer_md"], _marks(con, found)),
            "roles": [(label, rows) for label, rows in roles if rows],
            "organic": found["organic"].astype(object).where(found["organic"].notna(), None).to_dict("records"),
            "cards": {k: v for k, v in answers.cards(con, number).items() if v},
            "results": explained(con, found["results"])}


def _marks(con, found):
    """The brands to mark in the text: those its record has, and the names confirmed as something else."""
    said = {b["name"]: "us" if b["us"] else "other" for b in found["brands"]}
    said |= dict.fromkeys([b["name"] for b in found["brands"] if b["false_match"]] + found["false_matches"], "false")
    return [{**b, "is": said[b["name"]]} for b in config_tables.brands(con) if b["name"] in said]


def explained(con, results):
    """What each analysis returned, with what its fields mean."""
    return [{**r, "means": {k: v.get("text") for k, v in (config_tables.checked_setting(
        con, f"explain.{r['analysis']}") or {}).items()}} for r in results]
