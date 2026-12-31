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
            "cards": card_tables(answers.cards(con, number)),
            "results": explained(con, found["results"])}


def _marks(con, found):
    """The brands to mark in the text: those its record has, and the names confirmed as something else."""
    said = {b["name"]: "us" if b["us"] else "other" for b in found["brands"]}
    said |= dict.fromkeys([b["name"] for b in found["brands"] if b["false_match"]] + found["false_matches"], "false")
    return [{**b, "is": said[b["name"]]} for b in config_tables.brands(con) if b["name"] in said]


def card_tables(cards):
    """What the answer shows beside its text, as [(kind, rows)] of those it has: a product's offers are rows of their own,
    under its name."""
    offers = [{"product": p.get("name"), **o} for p in cards["products"] for o in p.get("offers") or []]
    of = {**cards, "products": [{k: v for k, v in p.items() if k != "offers"} for p in cards["products"]], "offers": offers}
    return [(kind, [r if kind == "searches" else {k: _plain(k, v) for k, v in r.items()} for r in of[kind]])
            for kind in ("ads", "products", "offers", "places", "searches") if of[kind]]


def _plain(key, v):
    if key in ("placement", "kind"):
        return text.in_words(v)
    return int(v) if isinstance(v, float) and v.is_integer() else v


def explained(con, results):
    """What each analysis returned, with what its fields mean and its main fields apart."""
    return [{**r, "means": {k: v.get("text") for k, v in (config_tables.checked_setting(
        con, f"explain.{r['analysis']}") or {}).items()},
        "main": main_fields(config_tables.checked_setting(con, f"report.{r['analysis']}") or {}, r["output"])}
        for r in results]


def main_fields(report, output):
    """What the analysis's report names, of what it returned: [(field, [(item, said, about, quote)])], item for a field of
    stances, about where a risk says whose it is."""
    out = []
    for section in ("headline", "risks", "stances"):
        named = report.get(section)
        found = named and output.get(named["field"])
        if found is None:
            continue
        if section == "headline" and isinstance(found, (str, int, float)):
            rows = [(None, _said(found), None, None)]
        elif section == "risks" and isinstance(found, list):
            rows = [(None, _said(x.get(named["enum"])), x.get("about"), x.get(named.get("quote", "quote")))
                    for x in found if isinstance(x, dict)] or [(None, "none", None, None)]
        elif section == "stances" and isinstance(found, dict):
            rows = [(text.in_words(item), _said(next((v for k, v in x.items() if "quote" not in k), None)), None,
                     next((v for k, v in x.items() if "quote" in k and v), None))
                    for item, x in found.items() if isinstance(x, dict)]
        else:
            continue
        out.append((named["field"], rows))
    return out


def _said(v):
    if isinstance(v, bool):
        return "yes" if v else "no"
    return text.in_words(v) if isinstance(v, str) else v
