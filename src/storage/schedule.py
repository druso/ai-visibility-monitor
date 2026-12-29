"""The rhythm of the scheduled collections, and when each provider's next one opens. The rhythm is the
setting `schedule` (Configuration › Schedule): `every`, whole hours or days, and `start`, the time it counts from; what
it lacks, config.SCHEDULE. All times are UTC. Nothing here opens a collection: tick.py does.

Each provider counts from the later of `start` and the time its last scheduled collection stands for (its due_at). Its
slot is the latest whole interval after that, not later than now + SLACK, and is due while the provider has no
scheduled collection for it. So a late tick or a collection by hand moves nothing, and slots missed while paused are
skipped, not caught up. Without a `start` a collection is due at once, and the tick that opens it keeps its time as
`start` (keep_start())."""
from collections import namedtuple
from datetime import datetime, timedelta, timezone

import config
from storage import config_tables, db

SLACK = timedelta(minutes=10)   # a collection is due this much before its slot: ticks start a few seconds early or late
DAY = timedelta(days=1)
AT_ONCE = "at once"             # with the next running tick
CHANGED = "Not saved: the schedule was changed after this page showed it. The fields have it as it is now: look again."

Rhythm = namedtuple("Rhythm", "every start")   # timedelta, datetime or None
Turn = namedtuple("Turn", "due next")          # the slot to open now (None: none is due), and the one after it


def rhythm(con):
    s = {**config.SCHEDULE, **(config_tables.setting(con, "schedule") or {})}
    return Rhythm(config.interval(s["every"]), config.moment(s["start"]) if s["start"] else None)


def turn(rhythm_, last, now):
    """A provider's Turn. last: the time its last scheduled collection stands for, or None."""
    every, start = rhythm_
    if start is None:
        due = now.replace(microsecond=0)
        return Turn(due, due + every)
    origin = max(start, last) if last else start
    if now + SLACK < origin:
        return Turn(None, origin)
    slot = origin + (now + SLACK - origin) // every * every
    return Turn(None if slot == last else slot, slot + every)


def last_slots(con):
    """{provider: the time its last scheduled collection stands for}."""
    return {r[0]: datetime.fromisoformat(r[1]) for r in con.execute(
        "SELECT provider, MAX(due_at) FROM collections WHERE kind = 'scheduled' GROUP BY provider")}


def turns(con, providers, now, rhythm_=None):
    """{provider: Turn}, in the rhythm set or in this one."""
    rhythm_, last = rhythm_ or rhythm(con), last_slots(con)
    return {p: turn(rhythm_, last.get(p), now) for p in providers}


def next_collection(turns_):
    """When the next collection of these Turns opens: a time (ISO 8601) or AT_ONCE."""
    return AT_ONCE if any(t.due for t in turns_.values()) else iso(min(t.next for t in turns_.values()))


def ends_wait(turns_):
    """When a long wait must end for the next tick to open the slot after these Turns' in time; None without any."""
    return min(t.next for t in turns_.values()) - SLACK if turns_ else None


def iso(when):
    """As due_at and `start` are stored."""
    return when.astimezone(timezone.utc).isoformat(timespec="seconds")


# ---- Changing it ----------------------------------------------------------------------------------------------------

def save(con, editor, every, start=None):
    """Set the rhythm, from the texts tracking.yaml takes. Logged and committed. Raises config_tables.ConfigError."""
    r = parse(every, start)
    config_tables.set_setting(con, editor, "schedule", {"every": text(r.every), "start": r.start and iso(r.start)})


def save_over(con, editor, was, every, start=None):
    """save(), if the stored setting still is `was` (config_tables.setting()), what the editor was shown; else raises
    config_tables.ConfigError: a tick keeps its first collection's time there, and without it the next would be at
    once."""
    db.lock_table(con, "settings")
    if config_tables.setting(con, "schedule") != was:
        con.rollback()
        raise config_tables.ConfigError(CHANGED)
    save(con, editor, every, start)
    con.commit()   # nothing to change: the lock goes


def parse(every, start=None):
    """The Rhythm of these texts; an empty start is none. Raises config_tables.ConfigError."""
    out = []
    for name, read, value in (("every", config.interval, every), ("start", config.moment, start or None)):
        try:
            out.append(None if name == "start" and value is None else read(value))
        except ValueError as e:
            raise config_tables.ConfigError(f"{name} {e}") from None
    return Rhythm(*out)


def keep_start(con, start):
    """Count from the first collection's time from now on, unless a start was set meanwhile. Logged and committed, with
    the collections opened for it."""
    db.lock_table(con, "settings")
    stored = config_tables.setting(con, "schedule") or {}
    if not stored.get("start"):
        config_tables.set_setting(con, "tick", "schedule", {**stored, "start": iso(start)})


# ---- As text --------------------------------------------------------------------------------------------------------

def text(every):
    """An interval as the setting writes it: "7 days", "1 day", "6 hours"."""
    n, unit = (every // DAY, "day") if every % DAY == timedelta(0) else (every // timedelta(hours=1), "hour")
    return f"{n} {unit}{'' if n == 1 else 's'}"


def collect_every(con):
    return text(rhythm(con).every)


def phrase(con):
    """The rhythm in a sentence: "every 7 days", "every day"."""
    return "every " + collect_every(con).removeprefix("1 ")


def minute(due_at):
    """A collection's time as the Pipeline page shows it, "2026-11-02 17:45"; AT_ONCE stays."""
    return due_at[:16].replace("T", " ")


def shown(con):
    """How lists show the collection of an answer: a function of its due_at, giving its date, and the time too when
    collections are less than a day apart."""
    return minute if rhythm(con).every < DAY else lambda due_at: due_at[:10]
