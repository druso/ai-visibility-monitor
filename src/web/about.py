"""About this project: what the project is for, how it works, how far it is, what to be careful about (get_overview)."""
import config
from figures import definitions, inputs
from operations import status
from storage import schedule
from web import address, reading


async def show(visit):
    address.read(visit.request)
    return await reading.show(visit, "about.html", read)


def read(con):
    s = status.status(con)
    return {"project": status.project(con, inputs.no_window(con)), "every": schedule.phrase(con), "running": s["enabled"],
            "next": s["next_collection"] and schedule.minute(s["next_collection"]), "countries": config.LOCATIONS,
            "engines": config.ENGINES, "terms": definitions.TERMS}
