"""The one way to change something from an assistant: prepare() checks what is asked, keeps it under a number and says what
it would do; apply() does it, once, for whoever prepared it; undo() prepares going back to before a change of the log.
Nothing else writes. What can be changed is a Kind, which its own package defines: nothing here knows any
(docs/development.md, "Changes from an assistant")."""
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from operations.setup import what_changed
from storage import config_tables, db

VALID_HOURS = 24
KEPT_DAYS = 7   # so that one too old, or applied, is refused by name


class Refused(ValueError):
    """A change that isn't prepared or applied: the message says why and what to do instead."""


@dataclass(frozen=True)
class Kind:
    """Something that can be changed: rows of a table, each a state (a dict that JSON can hold), or None when it isn't
    there."""
    table: str          # its table, and its name in the change log
    read: Callable      # (con, key) -> state or None
    write: Callable     # (con, key, state); None deletes. Doesn't commit
    preview: Callable   # (con, key, before, after, check) -> dict: what else to say. With check, raises when `after` is wrong
    page: Callable      # (key, state) -> the path of the web page that shows it


def prepare(con, kind, key, after, who, check=True):
    """Keeps the change under a number, writing nothing else, and says what it would do. check: refuse a wrong state;
    without it, for a state that was there before, only say so."""
    before = kind.read(con, key)
    if before == after:
        raise Refused(f"nothing would change: {key} {'is like this already' if after else 'is not there'}")
    said = kind.preview(con, key, before, after, check)
    number = con.execute("INSERT INTO prepared_changes (at, editor, table_name, key, old, new) VALUES (?,?,?,?,?,?) RETURNING id",
                         (config_tables.now(), who, kind.table, key, _json(before), _json(after))).fetchone()[0]
    con.execute("DELETE FROM prepared_changes WHERE at < ?", (_ago(days=KEPT_DAYS),))   # after the new one: SQLite gives a freed number again
    return {"prepared": number, "nothing_changed_yet": f"apply_change with prepared {number} does it, within {VALID_HOURS} hours",
            "would": _does(before, after), "item": key, "changes": what_changed(before, after), **said}


def apply(con, kinds, number, who):
    """Does what was prepared and logs it, all in one transaction, which the caller commits. kinds: {table: Kind}."""
    db.lock_rows(con, "prepared_changes", [number])
    r = con.execute("SELECT at, editor, table_name, key, old, new, applied_at FROM prepared_changes WHERE id = ?",
                    (number,)).fetchone()
    if r is None:
        raise Refused(f"nothing is prepared under {number}: prepare the change first, its reply gives the number")
    if r["editor"] != who:
        raise Refused(f"{number} was prepared by someone else: prepare the change yourself")
    if r["applied_at"]:
        raise Refused(f"{number} was applied already, at {r['applied_at']}")
    if r["at"] < _ago(hours=VALID_HOURS):
        raise Refused(f"{number} was prepared more than {VALID_HOURS} hours ago: prepare it again")
    kind, key, before, after = kinds[r["table_name"]], r["key"], _value(r["old"]), _value(r["new"])
    db.lock_table(con, kind.table)
    if kind.read(con, key) != before:
        raise Refused(f"{key} was changed since {number} was prepared: read it again and prepare the change again")
    kind.write(con, key, after)
    config_tables.log(con, who, kind.table, key, before, after)
    change = con.execute("SELECT MAX(id) FROM config_changes WHERE table_name = ? AND key = ?", (kind.table, key)).fetchone()[0]
    con.execute("UPDATE prepared_changes SET applied_at = ? WHERE id = ?", (config_tables.now(), number))
    return {"done": _does(before, after), "item": key, "change": change, "page": kind.page(key, after),
            "next": f"undo_change with change {change} prepares going back"}


def undo(con, kinds, change, who):
    """prepare()s the state from before a change of the log. The later ones of the same thing go too, and are named."""
    r = con.execute("SELECT table_name, key, old FROM config_changes WHERE id = ?", (change,)).fetchone()
    if r is None:
        raise Refused(f"no change {change} in the log: get_history lists them")
    if r["table_name"] not in kinds:
        raise Refused(f"change {change} is of {r['table_name']}, which can't be undone from here, only {', '.join(kinds)}")
    later = con.execute("SELECT id, at, editor FROM config_changes WHERE table_name = ? AND key = ? AND id > ? ORDER BY id",
                        (r["table_name"], r["key"], change)).fetchall()
    out = prepare(con, kinds[r["table_name"]], r["key"], _value(r["old"]), who, check=False)
    return {**out, **({"also_undone": [f"change {x['id']}, by {x['editor']} at {x['at']}" for x in later]} if later else {})}


def _does(before, after):
    return "create" if before is None else "delete" if after is None else "change"


def _ago(**time):
    return (datetime.now(timezone.utc) - timedelta(**time)).isoformat(timespec="seconds")


def _json(value):
    return None if value is None else json.dumps(value, ensure_ascii=False)


def _value(text):
    return None if text is None else json.loads(text)
