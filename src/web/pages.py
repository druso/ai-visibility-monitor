"""One cited page: what it says, whom it names, which answers cite it, what the analyses found on it (get_page)."""
from figures import basis, inputs, sources
from figures.fields import CannotAnswer
from web import address, reading
from web.answers import explained

PART = 5_000   # characters of the text shown at once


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
    return {**out, "version": v, "facts": found["facts"], "text": whole[start:start + PART], "start": start,
            "part": PART, "length": len(whole), "results": explained(con, found["results"])}
