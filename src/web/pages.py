"""The pages the answers cite: the list with its search and filters (find_pages), and one with what it says, whom it
names, which answers cite it and what the analyses found on it (get_page)."""
from figures import ask, basis, inputs, jsonify, sources
from figures.fields import CannotAnswer
from questions.content import pages_listed
from questions.reply import Invalid
from storage import health
from web import address, reading
from web.answers import explained

PART = 5_000   # characters of the text shown at once
ROWS = 50      # a page of the list
STATUSES = {"read": "that we have the text of", "not_read": "that couldn't be read", "any": "all"}
SORTS = {"answers": "most cited first", "name": "by address"}


async def show(visit):
    asked = address.read(visit.request, *address.VIEW, *address.SAID, "words", "from_row", "columns", branded=address.KINDS,
                         status=tuple(STATUSES), sort=tuple(SORTS))
    return await reading.show(visit, "pages.html", read, asked)


def read(con, asked):
    common = {"asked": asked, "kinds": address.KINDS, "statuses": STATUSES, "sorts": SORTS,
              "branded": asked.get("branded", "both"), "which": asked.get("status", "read"),
              "sort": asked.get("sort", "answers")}
    if not health.any_ended(con):
        return {**common, "f": None}
    f, start = reading.filters(con, asked, "both"), asked.get("from_row", 0)
    try:
        df, total, notes = pages_listed(con, f, asked.get("words"), common["which"], common["sort"], asked.get("columns"),
                                        asked.get("fields"), start, ROWS)
    except Invalid as e:
        raise CannotAnswer(str(e)) from None
    model = ask.data_model(con)["analyses"]
    items = {i for a in model for x in a["fields"] for i in x["items"]}
    shown = [c for c in df.columns if "." in c]
    return {**common, "f": f, "us": basis.us(f), "choices": reading.choices(con, f, asked),
            "fields": [x["name"] for a in model for x in a["fields"] if x["name"] not in items],
            "columns": shown, "rows": jsonify.records(df)[0], "total": total, "start": start, "size": ROWS, "notes": notes}


def _by_prompt(sources):
    """The uses of a page as [(prompt's number, prompt, uses)], the prompt with most first, its uses newest first."""
    found = {}
    for s in reversed(sources):
        found.setdefault((s["prompt_number"], s["prompt"]), []).append(s)
    return [(number, prompt, uses) for (number, prompt), uses in sorted(found.items(), key=lambda x: (-len(x[1]), x[0][0]))]


async def show_one(visit):
    asked = address.read(visit.request, "perspective", "version", "from_char")
    return await reading.show(visit, "page.html", read_one, asked, address.number(visit.request.path_params["page"]))


def read_one(con, asked, number):
    f, version = inputs.no_window(con, asked.get("perspective")), asked.get("version")
    if number is None or not con.execute("SELECT 1 FROM pages WHERE id = ?", (number,)).fetchone():
        return None
    if version is not None and version not in (known := sources.versions_of(con, number)):
        raise CannotAnswer(f"this page has no version {version}: {', '.join(map(str, known)) or 'it was never read'}")
    found = sources.page(con, f, number, version)
    out = {"asked": asked, "us": basis.us(f), "page": found["page"], "context": found["context"],
           "whose": sources.site_of(con, f, number)}
    if not found["context"]:
        return out
    v, start = found["context"]["version"], asked.get("from_char", 0)
    whole = v["text_md"] or ""
    if start and start >= len(whole):
        raise CannotAnswer(f"from_char {start} is past the end: the text has {len(whole)} characters")
    return {**out, "by_prompt": _by_prompt(found["context"]["sources"]), "version": v, "facts": found["facts"],
            "text": whole[start:start + PART], "start": start, "part": PART, "length": len(whole),
            "results": explained(con, found["results"])}
