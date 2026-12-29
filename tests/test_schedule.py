"""The rhythm of the collections (storage/schedule.py) and what the tick makes of it: which slot is due and when, one
collection per slot whatever the interval, and what the dashboard and the MCP server say of it. The clock and the
provider are fakes, so nothing depends on when the tests run. Run with:  .venv/bin/pytest"""
import copy
import functools
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import builders
import pytest

import collect
import config
import tick
from collection import reading, redirects, replies
from conftest import DATABASES, database, external, needs_postgres
from tool_calls import call
from connectors import retry
from extraction import store
from figures import actions, answers, basis, evidence, sources
from operations import setup as configuration
from operations import status as ops
from storage import alerts, config_tables, db, health, retries, schedule
from test_extract import BASE, gemini

START = datetime(2026, 11, 2, 17, 45, tzinfo=timezone.utc)   # a Monday
HOUR, DAY = timedelta(hours=1), timedelta(days=1)
MINUTE = timedelta(minutes=1)


# ---- Which slot is due ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("every", ["1 hour", "6 hours", "1 day", "7 days", "45 days"])
def test_the_slots_of_a_rhythm(every):
    step = config.interval(every)
    rhythm = schedule.Rhythm(step, START)

    def turn(last, now):
        return schedule.turn(rhythm, last, now)
    assert turn(None, START - 11 * MINUTE) == (None, START)                       # nothing opens before the start
    assert turn(None, START - 9 * MINUTE) == (START, START + step)                # a tick a bit early
    assert turn(START, START - 9 * MINUTE) == (None, START + step)                # opened: not twice
    assert turn(START, START + step - 11 * MINUTE) == (None, START + step)
    assert turn(START, START + step - 9 * MINUTE) == (START + step, START + 2 * step)
    late = START + step + step / 2                                                # a late tick moves nothing
    assert turn(START, late) == (START + step, START + 2 * step)
    paused = START + 5 * step + 20 * MINUTE                                       # one for the slots missed
    assert turn(START, paused) == (START + 5 * step, START + 6 * step)
    assert turn(START + 5 * step, paused) == (None, START + 6 * step)


def test_the_first_collection_is_due_at_once_without_a_start():
    now = START + timedelta(seconds=7, microseconds=5)
    assert schedule.turn(schedule.Rhythm(DAY, None), None, now) == (now.replace(microsecond=0),
                                                                    now.replace(microsecond=0) + DAY)


def test_another_interval_counts_from_the_last_slot():
    last = START + 14 * DAY
    assert schedule.turn(schedule.Rhythm(3 * DAY, START), last, last + DAY) == (None, last + 3 * DAY)
    assert schedule.turn(schedule.Rhythm(6 * HOUR, START), last, last + 10 * HOUR) == (last + 6 * HOUR, last + 12 * HOUR)


def test_another_start_moves_the_rhythm():
    last, now = START + 14 * DAY, START + 16 * DAY
    later = now + 5 * DAY                                            # nothing opens before it
    assert schedule.turn(schedule.Rhythm(7 * DAY, later), last, now) == (None, later)
    assert schedule.turn(schedule.Rhythm(7 * DAY, later), last, later) == (later, later + 7 * DAY)
    since = last + DAY                                               # past, but after the last slot: due at once
    assert schedule.turn(schedule.Rhythm(7 * DAY, since), last, now) == (since, since + 7 * DAY)
    assert schedule.turn(schedule.Rhythm(7 * DAY, START - DAY), last, now) == (None, last + 7 * DAY)


# ---- The setting ----------------------------------------------------------------------------------------------------

BAD_EVERY = ["30 minutes", "0", "0 hours", "7", 7, "", None, "1.5 days", "-1 days", "days", "1 month", True]
BAD_START = ["2027-01-04", "tomorrow", "2027-02-30T10:00", "2027-01-04T25:00", 5, "0001-01-01T00:00+05:00"]


@pytest.mark.parametrize("value", BAD_EVERY)
def test_an_interval_that_is_refused_says_what_is_accepted(value):
    with pytest.raises(ValueError, match="whole number of hours or days, at least 1 hour, with its unit: 6 hours, 7 d"):
        config.interval(value)


@pytest.mark.parametrize("value", BAD_START)
def test_a_start_that_is_no_time_says_what_is_accepted(value):
    with pytest.raises(ValueError, match="must be a date and time, UTC unless it says otherwise: 2027-01-04T17:45"):
        config.moment(value)


def test_the_texts_of_an_interval_and_a_time():
    for given, text in (("1 hour", "1 hour"), ("6 hours", "6 hours"), ("24 hours", "1 day"), ("36 hours", "36 hours"),
                        ("7 days", "7 days"), (" 45  days ", "45 days")):
        assert schedule.text(config.interval(given)) == text
    for given in ("2026-11-02T17:45", "2026-11-02 17:45:00", "2026-11-02T17:45:00Z", "2026-11-02T18:45:00+01:00", START,
                  START.replace(tzinfo=None)):
        assert schedule.iso(config.moment(given)) == "2026-11-02T17:45:00+00:00"


# ---- The tick -------------------------------------------------------------------------------------------------------

class Clock:
    """Stands for the time everywhere the pipeline reads it; only sleep() and the test move it."""

    def __init__(self, monkeypatch, now):
        self.now = now
        clock = self

        class Datetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return clock.now.astimezone(tz)
        for module in (tick, collect, replies, redirects, reading, store, alerts, config_tables, ops,
                       tick.jobqueue, tick.spend):
            monkeypatch.setattr(module, "datetime", Datetime)
        monkeypatch.setattr(time, "time", lambda: clock.now.timestamp())
        monkeypatch.setattr(time, "sleep", self.sleep)
        monkeypatch.setattr(redirects, "time", SimpleNamespace(monotonic=time.time))
        monkeypatch.setattr(tick, "drain_llm", functools.partial(tick.drain_llm, sleep=self.sleep))

    def sleep(self, seconds):
        external("sleep")
        self.now += timedelta(seconds=seconds)


class Provider:
    """An adapter that takes every question and answers it `after(n)` later (n: how many it took before; None: never).
    `takes`: from the first question on, an exception it refuses all with."""
    after = staticmethod(lambda n: HOUR / 2)
    takes = None

    def __init__(self, clock):
        self.clock, self.sent = clock, []   # sent: (reply id, when)

    def submit(self, rows):
        external("submit")
        if self.takes:
            return [(r["id"], None, self.takes) for r in rows]
        self.sent += [(r["id"], self.clock.now) for r in rows]
        n = len(self.sent) - len(rows)
        return [(r["id"], str(n + i), None) for i, r in enumerate(rows)]

    def fetch(self, request_id, rows):
        external("fetch")
        reply_id, at = self.sent[int(request_id)]
        assert [r["id"] for r in rows] == [reply_id]
        wait = self.after(int(request_id))
        if wait is None or self.clock.now < at + wait:
            return None
        raw = copy.deepcopy(gemini(BASE))
        raw["results"][0]["json"]["markdown_text"] = f"Orchard Hall, says answer {request_id}."
        return [(reply_id, raw, None)]


class World:
    """An instance: its database, its clock, and Oxylabs; add(name) sets up another provider."""

    def __init__(self, con, monkeypatch):
        self.con, self.clock, self.adapters = con, Clock(monkeypatch, START), {}
        self.keys = set()
        monkeypatch.setattr(replies, "PROVIDERS", self.adapters)
        monkeypatch.setattr(replies, "authorize", lambda provider: provider in self.keys)
        monkeypatch.setattr(config, "ENGINES", ["gemini"])
        monkeypatch.setattr(tick.jobqueue, "TASKS", {})
        con.execute("UPDATE prompts SET active = 0 WHERE number > 2")
        config_tables.set_scheduler(con, "tester", True)
        self.oxylabs = self.add("oxylabs")

    def add(self, name):
        self.keys.add(name)
        self.adapters[name] = Provider(self.clock)
        return self.adapters[name]

    def rhythm(self, every, start=START):
        schedule.save(self.con, "tester", every, start and schedule.iso(start))

    def tick(self, at=None):
        self.clock.now = at or self.clock.now
        summary = tick.tick(self.con, False)
        assert not tick.FAILED
        return summary

    def run(self, until, skip=lambda at: False, cron=15 * MINUTE):
        """The cron: a tick every 15 minutes, none while the last one is going or when skip(its time). Returns the times
        of those that ran."""
        ran, at = [], self.clock.now
        while at < until:
            if at >= self.clock.now and not skip(at):
                ran.append(at)
                self.tick(at)
            at += cron
        self.clock.now = max(self.clock.now, until)
        return ran

    def slots(self, provider="oxylabs", kind="scheduled"):
        return [datetime.fromisoformat(r[0]) for r in self.con.execute(
            "SELECT due_at FROM collections WHERE provider = ? AND kind = ? ORDER BY id", (provider, kind))]


@pytest.fixture(params=DATABASES)
def world(request, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", None)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")   # where collect.main() connects
    monkeypatch.setattr(tick, "FAILED", [])
    with database(request.param, tmp_path / "t.db") as con:
        db.seed(con)
        yield World(con, monkeypatch)


def one(con, sql, *params):
    return con.execute(sql, params).fetchone()[0]


def check_replies(world, provider):
    """Every question sent once, and answered into its own collection."""
    ids = [i for i, _ in provider.sent]
    assert len(ids) == len(set(ids)) and one(world.con, "SELECT MAX(attempts) FROM replies") == 1
    for n, (reply_id, _) in enumerate(provider.sent):
        assert one(world.con, "SELECT a.answer_md FROM replies r JOIN answers a ON a.id = r.answer_id WHERE r.id = ?",
                   reply_id) == f"Orchard Hall, says answer {n}."


def test_hourly_with_replies_that_take_three_hours(world):
    world.rhythm("1 hour")
    world.oxylabs.after = lambda n: 3 * HOUR
    world.run(START + 12 * HOUR)
    assert world.slots() == [START + i * HOUR for i in range(12)]
    assert one(world.con, "SELECT COUNT(*) FROM collections WHERE ended_at IS NULL") == 3   # several at the same time
    config_tables.set_scheduler(world.con, "tester", False)                  # paused, then no slot is due for long
    world.rhythm("1 hour", world.clock.now + 30 * DAY)
    world.run(START + 16 * HOUR)
    assert one(world.con, "SELECT COUNT(*) FROM collections WHERE ended_at IS NULL") == 0
    assert len(world.oxylabs.sent) == 24 == one(world.con, "SELECT COUNT(*) FROM replies WHERE status = 'read'")
    check_replies(world, world.oxylabs)


def test_hourly_a_reply_that_never_comes_ends_its_collection_a_day_later(world):
    """One that is no longer the provider's latest: given up after REPLY_WAIT_S, not asked again."""
    world.rhythm("1 hour")
    world.oxylabs.after = lambda n: None if n == 0 else 10 * MINUTE
    world.run(START + 23 * HOUR)
    assert one(world.con, "SELECT COUNT(*) FROM collections WHERE ended_at IS NULL AND id = 1")
    world.run(START + 25 * HOUR)
    status, attempts, error = world.con.execute("SELECT status, attempts, error FROM replies WHERE id = 1").fetchone()
    assert (status, attempts) == ("failed", 1) and "no reply 24 h after it was sent" in error
    assert one(world.con, "SELECT ended_at FROM collections WHERE id = 1") and len(world.oxylabs.sent) == 50


def test_questions_an_older_collection_never_sent_are_not_sent_after_the_next_opens(world):
    world.rhythm("1 hour")
    world.oxylabs.takes = ConnectionError("down")
    world.run(START + 2 * HOUR)
    world.oxylabs.takes = None
    world.run(START + 3 * HOUR)
    by = dict(world.con.execute("SELECT collection_id, MIN(error) FROM replies WHERE status = 'failed' "
                                "GROUP BY collection_id").fetchall())
    assert set(by) == {1, 2} and all(e.startswith("not sent before the next collection") for e in by.values())
    assert one(world.con, "SELECT COUNT(*) FROM collections WHERE ended_at IS NULL") == 0
    assert len(world.oxylabs.sent) == 2


def test_a_provider_added_later_joins_the_slots(world):
    world.rhythm("6 hours")
    world.run(START + 13 * HOUR)
    late = world.add("brightdata")
    late.after = lambda n: None
    world.run(START + 25 * HOUR)
    assert world.slots() == [START + i * 6 * HOUR for i in range(5)]
    assert world.slots("brightdata") == [START + i * 6 * HOUR for i in range(2, 5)]


def test_a_provider_without_a_key_holds_up_nobody_and_keeps_its_slot_due(world):
    world.rhythm("1 day")
    world.tick()
    assert world.slots() == [START] and world.slots("brightdata") == []
    turns = schedule.turns(world.con, config.PROVIDERS, START + HOUR)
    assert turns["brightdata"].due == START and turns["oxylabs"].due is None
    world.oxylabs.sent.clear()
    assert "collection opened" not in world.tick(START + HOUR)                # nor does it make each tick say so
    assert set(tick.open_due(world.con, START + HOUR, False)[1]) == {"oxylabs"}   # nor end its wait for batches
    world.keys.clear()
    assert "collection opened (none)" in world.tick(START + DAY)
    assert tick.open_due(world.con, START + DAY, False)[1] == {}
    assert world.slots() == [START]
    world.keys.add("oxylabs")
    world.tick(START + DAY + 2 * HOUR)
    assert world.slots() == [START, START + DAY]


def test_without_any_key_a_tick_says_a_collection_is_due_only_when_one_is(world, capsys):
    world.keys.clear()
    world.rhythm("7 days", START + 5 * DAY)
    assert "collection opened" not in world.tick()
    out = capsys.readouterr().out
    assert "is due" not in out and f"Next collection: {schedule.iso(START + 5 * DAY)}." in out
    assert "collection opened (none)" in world.tick(START + 5 * DAY)


def test_a_rejected_key_opens_one_collection_per_slot(world):
    world.rhythm("1 hour")
    world.oxylabs.takes = retry.KeyRejected("HTTP 401: bad key")
    world.run(START + 3 * HOUR)
    assert world.slots() == [START, START + HOUR, START + 2 * HOUR]
    assert [r[0] for r in world.con.execute("SELECT COUNT(*) FROM replies WHERE status = 'queued' "
                                            "GROUP BY collection_id")] == [2]   # the latest waits for a key
    world.oxylabs.takes = None
    world.tick()
    assert len(world.oxylabs.sent) == 2


def run_collect(world, monkeypatch, *args):
    world.con.commit()   # the test's own reads: collect.py works on its connection
    monkeypatch.setattr(sys, "argv", ["collect.py", *args])
    collect.main()


@pytest.mark.parametrize("after", [10 * MINUTE, 3 * HOUR])
def test_by_hand_between_two_slots_the_next_one_is_unchanged(world, monkeypatch, after):
    """It holds the ticks' lock, so it ends in time for the next slot, and the ticks go on with what is left."""
    world.rhythm("6 hours")
    world.run(START + 4 * HOUR + MINUTE)
    world.oxylabs.after = lambda n: after
    run_collect(world, monkeypatch)
    assert world.clock.now <= START + 6 * HOUR - 9 * MINUTE
    (by_hand,) = world.slots(kind="manual")
    assert by_hand == START + 4 * HOUR + MINUTE
    world.run(START + 11 * HOUR)
    assert world.slots() == [START, START + 6 * HOUR]
    check_replies(world, world.oxylabs)
    assert one(world.con, "SELECT COUNT(*) FROM collections WHERE ended_at IS NULL") == 0


def test_by_hand_when_a_slot_is_due_it_sends_and_leaves_the_rest_to_the_ticks(world, monkeypatch):
    world.rhythm("6 hours")
    world.tick()
    world.oxylabs.after = lambda n: 20 * MINUTE
    world.clock.now = START + 6 * HOUR - 5 * MINUTE
    run_collect(world, monkeypatch)
    assert world.clock.now < START + 6 * HOUR - 4 * MINUTE and len(world.oxylabs.sent) == 4
    world.run(START + 11 * HOUR)
    assert world.slots() == [START, START + 6 * HOUR]
    check_replies(world, world.oxylabs)


@pytest.fixture
def slow_redirects(world, monkeypatch):
    """A collection of earlier with 20 replies, each waiting for a redirect whose lookup takes 10 minutes."""
    monkeypatch.setitem(config.REDIRECTS, "obey_robots", False)
    monkeypatch.setattr(reading, "read", lambda *args: "read")
    c = builders.collection(world.con, "2026-11-01", ended_at=None)
    for i in range(20):
        reply = builders.reply(world.con, c, status="received", received_at="2026-11-01T01:00:00+00:00")
        world.con.execute("INSERT INTO reply_redirects (reply_id, url) VALUES (?, ?)",
                          (reply, f"https://www.google.com/goto?url={i}"))

    def lookup(self, url):
        world.clock.sleep(600)
        return "https://guide.example/gardens", None, 0
    monkeypatch.setattr(redirects.Resolver, "lookup", lookup)
    return lambda: one(world.con, "SELECT COUNT(*) FROM reply_redirects WHERE status = 'pending'")


@pytest.mark.parametrize("before, left", [(65 * MINUTE, 14), (5 * MINUTE, 20)])
def test_by_hand_the_lookups_of_redirects_end_before_the_next_slot_too(world, monkeypatch, slow_redirects, before, left):
    """None is looked up once the slot is due."""
    world.rhythm("6 hours", START + 6 * HOUR)
    world.clock.now = START + 6 * HOUR - before
    run_collect(world, monkeypatch, "--resume")
    assert slow_redirects() == left
    assert world.clock.now < START + 6 * HOUR


def test_by_hand_while_the_pipeline_is_paused_every_redirect_is_looked_up(world, monkeypatch, slow_redirects):
    world.rhythm("1 hour")
    config_tables.set_scheduler(world.con, "tester", False)
    run_collect(world, monkeypatch, "--resume")
    assert slow_redirects() == 0


def test_by_hand_while_the_pipeline_is_paused_it_polls_to_the_end(world, monkeypatch):
    world.rhythm("1 hour")
    config_tables.set_scheduler(world.con, "tester", False)
    world.oxylabs.after = lambda n: 3 * HOUR
    run_collect(world, monkeypatch)
    assert one(world.con, "SELECT COUNT(*) FROM collections WHERE ended_at IS NULL") == 0
    assert world.slots() == []


def test_the_first_collection_sets_the_start(world, heard):
    now = START + 7 * MINUTE
    assert ops.status(world.con)["next_collection"] == schedule.AT_ONCE
    world.tick(now)
    assert world.slots() == [now] and schedule.rhythm(world.con).start == now
    assert ops.status(world.con)["next_collection"] == schedule.iso(now + 7 * DAY)
    assert one(world.con, "SELECT editor FROM config_changes WHERE key = 'schedule'") == "tick"
    world.tick(now + 15 * MINUTE)
    assert world.slots() == [now]


def test_the_start_of_the_settings_file_is_kept_until_it_comes(world, monkeypatch):
    monkeypatch.setattr(config, "SCHEDULE", {"every": "1 day", "start": START + HOUR})   # as YAML reads it
    world.run(START + 45 * MINUTE)
    assert world.slots() == []
    world.run(START + 26 * HOUR)
    assert world.slots() == [START + HOUR, START + 25 * HOUR]
    assert config_tables.setting(world.con, "schedule") is None


@pytest.mark.parametrize("where", ["keep_start", "open_collections"])
def test_a_tick_killed_while_opening_leaves_nothing_and_the_next_opens_once(world, monkeypatch, where):
    """The collections and the start they set are one transaction."""
    world.add("brightdata")
    owner = {"keep_start": schedule, "open_collections": replies}[where]
    real, calls = getattr(owner, where), []

    def killed(*args, **kw):
        calls.append(1)
        if where == "open_collections" and len(calls) == 1:
            return real(*args, **kw)
        raise KeyboardInterrupt
    with monkeypatch.context() as mp:
        mp.setattr(owner, where, killed)
        with pytest.raises(KeyboardInterrupt):
            world.tick()
    world.con.rollback()   # as the database does when the process is gone
    assert one(world.con, "SELECT COUNT(*) FROM collections") == 0 and schedule.rhythm(world.con).start is None
    world.tick(START + 15 * MINUTE)
    world.tick(START + 30 * MINUTE)
    assert world.slots() == world.slots("brightdata") == [START + 15 * MINUTE]


def test_a_dry_run_opens_nothing(world, capsys):
    assert "collection opened (none)" in tick.tick(world.con, True)
    assert "2 questions" in capsys.readouterr().out
    assert world.slots() == [] and schedule.rhythm(world.con).start is None


def test_the_wait_for_batches_ends_in_time_for_the_next_slot(world, monkeypatch):
    """Batches out for ever: each slot is still opened by the tick of its hour, also after a tick that came late."""
    monkeypatch.setattr(tick, "waiting_batches", lambda con, tasks: 1)
    monkeypatch.setattr(tick, "queued_sync", lambda con, tasks: 0)
    monkeypatch.setattr(tick.jobqueue, "TASKS", {name: {} for name in tick.marks.TASKS.values()})
    monkeypatch.setattr(tick.jobqueue, "sweep", lambda con, name, **kw: 0)
    monkeypatch.setattr(tick.jobqueue, "work", lambda con, name, **kw: {})
    world.rhythm("1 hour")
    ran = world.run(START + 4 * HOUR, lambda at: at == START + HOUR)
    opened = [datetime.fromisoformat(r[0]) for r in world.con.execute("SELECT started_at FROM collections ORDER BY id")]
    assert opened == [START + i * HOUR for i in (0, 1.25, 2, 3)]
    assert ran == opened                                            # the wait fills the hour but for its end
    world.rhythm("7 days", START + 8 * HOUR)                        # a slot far away: the whole wait
    world.tick(START + 4 * HOUR)
    assert world.clock.now >= START + 4 * HOUR + timedelta(seconds=config.TICK["llm_drain_s"] - 120)


@pytest.mark.parametrize("every, days, cron", [("1 hour", 1, 15), ("6 hours", 4, 30), ("1 day", 9, 90),
                                               ("7 days", 37, 360)])
def test_days_of_ticks_give_one_collection_per_slot(world, monkeypatch, every, days, cron):
    """Late and missing ticks, a pause over several slots, slow replies and a collection by hand."""
    world.rhythm(every)
    step = config.interval(every)
    world.oxylabs.after = lambda n: (10 + 47 * n % 200) * MINUTE
    middle, end = START + days * DAY / 2, START + days * DAY
    pause = (middle, middle + 2.4 * step)

    def skip(at):
        n = (at - START) // (cron * MINUTE)
        return pause[0] <= at < pause[1] or n % 7 == 3 or n % 31 in (8, 9)
    ran = world.run(middle - 40 * MINUTE, skip, cron * MINUTE)
    run_collect(world, monkeypatch)
    ran += world.run(end, skip, cron * MINUTE)
    expected = sorted({START + (at + schedule.SLACK - START) // step * step for at in ran})
    assert world.slots() == expected and len(expected) >= 3
    world.rhythm(every, world.clock.now + 60 * DAY)
    world.run(end + DAY)
    assert one(world.con, "SELECT COUNT(*) FROM collections WHERE ended_at IS NULL") == 0
    assert len(world.oxylabs.sent) == 2 * (len(expected) + 1)
    check_replies(world, world.oxylabs)


# ---- What is shown --------------------------------------------------------------------------------------------------

F = basis.Filters("oxylabs", "2026-11-08", 1)


@pytest.fixture(params=DATABASES)
def shown(request, tmp_path, monkeypatch):
    """Two collections of a day, the later one read first: an answer each to prompt 1, citing a page."""
    monkeypatch.setattr(config, "DATABASE_URL", None)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    with database(request.param, tmp_path / "t.db") as con:
        db.seed(con)
        page = builders.page(con, "https://guide.example/gardens", "Orchard Hall is open.")
        ids = {}
        for hour in (18, 6):
            c = builders.collection(con, due_at=f"2026-11-02T{hour:02}:00:00+00:00")
            ids[hour] = builders.answer(con, c, text="Orchard Hall is lovely.")
            builders.source(con, ids[hour], page)
        if not db.is_postgres():
            con.execute("INSERT INTO answers_fts (answer_md, answer_id) SELECT answer_md, id FROM answers")
        con.commit()
        yield SimpleNamespace(con=con, ids=ids, page=page)


@pytest.mark.parametrize("every, times", [("6 hours", ["2026-11-02 18:00", "2026-11-02 06:00"]),
                                          ("23 hours", ["2026-11-02 18:00", "2026-11-02 06:00"]),
                                          ("1 day", ["2026-11-02"] * 2), ("7 days", ["2026-11-02"] * 2)])
def test_lists_show_the_time_when_the_rhythm_is_under_a_day(shown, every, times):
    con, ids = shown.con, shown.ids
    schedule.save(con, "tester", every)
    both = [ids[18], ids[6]]
    by_time = [actions.evidence(con, both), answers.prompt_answers(con, F, 1)]             # the latest first, always
    as_shown = [evidence.brand_answers(con, F, basis.US), evidence.citations(con, F, "page", shown.page)]
    for df in by_time + (as_shown if len(set(times)) == 2 else []):
        assert (df["answer_id"].tolist(), df["collected_on"].tolist()) == (both, times)
    for df in [*as_shown, answers.listed(con, F, "lovely")]:                               # a search
        assert dict(zip(df["answer_id"], df["collected_on"])) == dict(zip(both, times))
    assert [answers.answer(con, F, i)["answer"]["collected_on"] for i in both] == times
    assert answers.answer(con, F, ids[18])["previous_id"] == ids[6]                      # by time, not by id
    assert answers.answer(con, F, ids[6])["previous_id"] is None
    con.execute("DELETE FROM question_brands")
    con.execute("INSERT INTO question_brands (answer_id, brand_id, kind) SELECT ?, MIN(id), ? FROM brands",
                (ids[18], config_tables.OWN_KINDS[0]))
    assert answers.prompt_grid(con, F)["branded"].tolist() == [1]                        # as the latest one was asked
    assert [s["collected_on"] for s in sources.page(con, F, shown.page)["context"]["sources"]] == times[::-1]
    assert basis.answers(con, replace(F, branded=None))["collected_on"].tolist() == ["2026-11-02"] * 2   # what figures group by


def test_a_site_is_as_the_latest_answer_of_the_day_had_it(shown):
    con, ids = shown.con, shown.ids
    for hour, type_, role in ((18, config.UNCLASSIFIED, "reseller"), (6, "guide", None)):
        con.execute("UPDATE answer_sites SET site_type = ?, site_role = ? WHERE answer_id = ?",
                    (type_, role, ids[hour]))
    assert basis.page_sites(con, F)["domain_role"].tolist() == ["reseller"]
    assert sources._sources(con, F)["answer_id"].tolist() == [ids[18], ids[6]]
    assert configuration.unlabelled(con)["domain"].tolist() == ["guide.example"]


def test_an_actions_answers_are_by_time_whatever_their_engines(shown):
    con, both = shown.con, [shown.ids[18], shown.ids[6]]
    con.execute("UPDATE replies SET engine = 'gemini' WHERE answer_id = ?", both[:1])   # after the other's, by name
    assert actions.evidence(con, both)["answer_id"].tolist() == both


def test_the_pipelines_tables_name_each_collection_by_its_time(shown):
    con = shown.con
    assert ops.collections(con)["due_at"].tolist() == ["2026-11-02 06:00", "2026-11-02 18:00"]
    assert ops.source_health(con)["due_at"].tolist() == ["2026-11-02 18:00", "2026-11-02 06:00"]
    c = builders.collection(con, due_at="2026-11-03T00:00:00+00:00")
    builders.reply(con, c, status="failed", error="refused")
    assert "oxylabs, 2026-11-03 00:00, chatgpt: " in retries.failed(con)[0]["item"]


def test_other_spending_counts_under_the_collection_started_by_then(con_costs):
    con = con_costs
    _, per_collection = ops.costs(con)
    assert per_collection["azure USD"].to_dict() == {"2026-11-02 12:00 (2)": 4, "2026-11-02 06:00 (1)": 2,
                                                     "before the first": 1}
    assert list(per_collection.index)[0] == "2026-11-02 12:00 (2)"


@pytest.fixture
def con_costs(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", None)
    with database("sqlite", tmp_path / "t.db") as con:
        db.seed(con)
        for hour in (6, 12):   # the second one opened a few minutes before its slot
            builders.collection(con, due_at=f"2026-11-02T{hour:02}:00:00+00:00",
                                started_at=f"2026-11-02T{hour - 1:02}:51:00+00:00")
        for i, (at, cost) in enumerate((("05:50", 1), ("11:50", 2), ("11:55", 4))):
            builders.job(con, "analyse_answer", str(i), status="done", cost=cost, input_tokens=1, output_tokens=1,
                         updated_at=f"2026-11-02T{at}:30+00:00")
        yield con


def test_several_collections_under_way_are_said_together(shown):
    con = shown.con
    schedule.save(con, "tester", "1 hour")
    for hour in (20, 21):
        c = builders.collection(con, due_at=f"2026-11-02T{hour}:00:00+00:00", ended_at=None)
        builders.reply(con, c, status="pending")
    assert health.under_way_line(con) == ("2 collections are under way, of 2 November 20:00 to 2 November 21:00: 0 of 2 "
                                          "replies are in. The figures don't count them yet.")
    con.execute("UPDATE collections SET ended_at = due_at WHERE due_at LIKE '%T20:%'")
    assert health.under_way_line(con).startswith("The collection of 2 November 21:00 is under way: 0 of 1 replies")


@pytest.fixture
def heard(world, monkeypatch):
    """The dashboard knows the ticks' keys by their heartbeat: Oxylabs' only."""
    monkeypatch.setattr(config, "secret", lambda name: "k" if name == tick.KEYS["oxylabs"] else None)
    tick.heartbeat(world.con, True)


def test_the_tools_say_the_rhythm_and_the_next_collection(world, heard):
    world.rhythm("6 hours")
    out = call(world.con, "get_overview")
    assert (out["collects_every"], out["next_collection"]) == ("6 hours", "at once")
    world.tick()
    assert call(world.con, "get_overview")["next_collection"] == schedule.iso(START + 6 * HOUR)
    out = call(world.con, "get_health")
    assert (out["last_collection"], out["next_collection"]) == (schedule.iso(START), schedule.iso(START + 6 * HOUR))


@pytest.mark.parametrize("kind", DATABASES)
def test_a_schedule_is_not_saved_over_one_stored_meanwhile(kind, tmp_path):
    with database(kind, tmp_path / "t.db") as con:
        db.seed(con)
        schedule.keep_start(con, START)                                       # a tick, after the page showed no start
        with pytest.raises(config_tables.ConfigError, match="look again"):
            schedule.save_over(con, "tester", None, "1 day")
        assert not con.in_transaction
        kept = config_tables.setting(con, "schedule")
        assert kept == {"start": schedule.iso(START)}
        schedule.save_over(con, "tester", kept, "1 day", kept["start"])
        assert schedule.rhythm(con) == schedule.Rhythm(DAY, START)
        schedule.save_over(con, "tester", config_tables.setting(con, "schedule"), "1 day", "")   # cleared on purpose
        assert schedule.rhythm(con).start is None
        schedule.save(con, "tester", "1 day", schedule.iso(START + DAY))      # an editor, while a tick opens the first
        schedule.keep_start(con, START)
        assert schedule.rhythm(con).start == START + DAY


@needs_postgres
def test_a_save_waits_for_a_tick_storing_the_first_start_and_is_refused(tmp_path):
    """The check and the write are one: a start stored between them would be lost."""
    with database("postgres", tmp_path / "t.db") as con:
        db.seed(con)
        con.commit()
        other = db.connect()
        try:
            other.execute("INSERT INTO settings (key, value) VALUES ('schedule', ?)",
                          ('{"start": "2026-11-02T17:45"}',))
            with ThreadPoolExecutor(1) as pool:
                saved = pool.submit(schedule.save_over, con, "tester", None, "1 day")
                waiting = "SELECT COUNT(*) FROM pg_stat_activity WHERE pid = ? AND wait_event_type = 'Lock'"
                while not saved.done() and not other.execute(waiting, (con.raw.info.backend_pid,)).fetchone()[0]:
                    other.execute("SELECT pg_stat_clear_snapshot()")   # else the view stays as it was first read
                other.commit()
                with pytest.raises(config_tables.ConfigError, match="look again"):
                    saved.result(30)
        finally:
            other.close()


@pytest.fixture
def page(tmp_path, monkeypatch):
    """Configuration › Schedule, for an editor: page.at (run it first) on page.con's database."""
    from streamlit.testing.v1 import AppTest
    monkeypatch.setattr(config, "DATABASE_URL", None)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(config, "PROVIDERS", ["oxylabs"])
    con = db.connect()
    db.seed(con)

    def script():
        import streamlit as st

        from dashboard.views import configuration
        st.session_state["editor"] = "tester"
        configuration.schedule("tester")
    yield SimpleNamespace(con=con, at=AppTest.from_function(script, default_timeout=60))
    con.close()


@pytest.mark.parametrize("when", ["before the click", "during the save"])
def test_the_configuration_page_keeps_a_start_stored_after_it_was_drawn(page, monkeypatch, when):
    """Else the next collection would be at once again, and paid twice."""
    con, at = page.con, page.at.run()
    every, start = at.text_input(key="cfg_every"), at.text_input(key="cfg_start")
    assert (every.value, start.value) == ("7 days", "") and not at.warning
    if when == "before the click":
        schedule.keep_start(con, START)
    else:
        real = schedule.save_over

        def save_over(*args):
            monkeypatch.setattr(schedule, "save_over", real)
            other = db.connect()   # the page runs in a thread of its own
            schedule.keep_start(other, START)
            other.close()
            return real(*args)
        monkeypatch.setattr(schedule, "save_over", save_over)
    every.set_value("1 day")
    at.button(key="cfg_schedule_save").click().run()
    assert not at.exception and [w.value for w in at.warning] == [schedule.CHANGED]
    assert schedule.rhythm(con) == schedule.Rhythm(7 * DAY, START)
    assert [at.text_input(key=k).value for k in ("cfg_every", "cfg_start")] == ["7 days", "2026-11-02 17:45:00"]
    at.text_input(key="cfg_every").set_value("1 day")
    at.button(key="cfg_schedule_save").click().run()                          # looked again
    assert not at.exception and not at.warning
    assert schedule.rhythm(con) == schedule.Rhythm(DAY, START)
    at.text_input(key="cfg_start").set_value("").run()
    at.button(key="cfg_schedule_save").click().run()                          # cleared on purpose
    assert not at.exception and not at.warning and at.text_input(key="cfg_start").value == ""
    assert schedule.rhythm(con) == schedule.Rhythm(DAY, None)


def test_the_configuration_page_says_when_the_next_would_open_before_saving(page):
    con = page.con
    slot = datetime.now(timezone.utc).replace(microsecond=0) - 2 * DAY
    schedule.save(con, "tester", "7 days", schedule.iso(slot))
    builders.collection(con, due_at=schedule.iso(slot))
    con.commit()
    at = page.at.run()

    def said():
        assert not at.exception
        return next(m.value for m in at.markdown if m.value.startswith("With this, the next collection would open"))
    assert "every 7 days" in at.markdown[0].value and schedule.minute(schedule.iso(slot + 7 * DAY)) in said()
    at.text_input(key="cfg_every").set_value("1 day").run()
    assert "**at once**, once the pipeline is started" in said()
    future = slot + 30 * DAY
    at.text_input(key="cfg_start").set_value(f"{future:%Y-%m-%d %H:%M}").run()
    assert f"{future:%Y-%m-%d %H:%M}" in said()
    assert config_tables.setting(con, "schedule")["every"] == "7 days"          # nothing is saved yet
    con.rollback()
    at.text_input(key="cfg_every").set_value("30 minutes").run()
    assert "at least 1 hour" in at.error[0].value and at.button(key="cfg_schedule_save").disabled
    at.text_input(key="cfg_every").set_value("12 hours").run()
    at.button(key="cfg_schedule_save").click().run()
    assert not at.exception
    assert config_tables.setting(con, "schedule") == {"every": "12 hours",
                                                      "start": f"{future:%Y-%m-%dT%H:%M}:00+00:00"}


# ---- No day or week in the code -------------------------------------------------------------------------------------

def test_no_code_assumes_a_day_or_a_week():
    src = Path(config.__file__).parent
    found = {(str(p.relative_to(src)), m.group()) for p in src.rglob("*") if p.suffix in (".py", ".sql", ".sh")
             for m in re.finditer(r"\b86_?400\b|\brun_date\b|\bcollect_every_days\b", p.read_text(encoding="utf-8"))}
    assert found == {(p, "run_date") for p in ("llm/templates.py", "llm/evaluate.py", "storage/marks.py")}, \
        "run_date is the analyses' template variable, and nothing else"
