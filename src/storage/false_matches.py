"""False matches: a brand the text search found in an answer or a page text that a person says is something else (Data
quality). An LLM analysis with a false_match_field only flags one; a confirmation takes the mention out of the record,
the brands after it move up, and withdrawing it puts it back as it was. A confirmation belongs to the reply or the page
text, so it holds when the reply is read again and when the light analysis is made again (leave_out()). An analysis's
result none of whose trigger brands is left in the record has the status `false_match`: it is in no figure."""
import json

from storage import config_tables, db, marks
from storage.config_tables import ConfigError

# item type: (its column in false_matches, the table of its mentions, the item's column there and in analysis_results)
ITEMS = {"answer": ("reply_id", "mentions", "answer_id"), "page": ("text_id", "page_mentions", "text_id")}
MENTION = ("brand_id", "kind", "first_pos", "mention_count", "snippet")


def _in(ids):
    return ",".join("?" * len(ids))


def lock(con, item_type, keys):
    """Hold these replies or page texts until the transaction ends: whoever writes the mentions of a record takes this
    before it reads the record's confirmations, so a confirmation and a redo of the same record wait for each other
    instead of missing each other. A confirmation holds one record; a pass over many takes them in order of id."""
    db.lock_rows(con, "replies" if item_type == "answer" else "page_texts", keys)


def confirmed(con, item_type, keys):
    """{reply or text id: {brand id: the mention left out, or None}} of the confirmations of these replies or texts."""
    column, out = ITEMS[item_type][0], {}
    for r in con.execute(f"SELECT {column} AS item, brand_id, removed FROM false_matches WHERE {column} IN "
                         f"({_in(keys) or 'NULL'})", list(keys)):
        out.setdefault(r["item"], {})[r["brand_id"]] = json.loads(r["removed"]) if r["removed"] else None
    return out


def leave_out(con, item_type, key, found, false):
    """The mentions found in a record (dicts of MENTION, in order) without those of `false`, its confirmed brands
    (confirmed()): what was left out is kept with the confirmation."""
    for brand_id in false:
        _keep(con, item_type, key, brand_id, next((m for m in found if m["brand_id"] == brand_id), None))
    return _numbered([m for m in found if m["brand_id"] not in false])


def _keep(con, item_type, key, brand_id, mention):
    con.execute(f"UPDATE false_matches SET removed = ? WHERE {ITEMS[item_type][0]} = ? AND brand_id = ?",
                (json.dumps(mention, ensure_ascii=False) if mention else None, key, brand_id))


def _numbered(mentions):
    return [{**m, "first_pos": i} for i, m in enumerate(mentions, 1)]


def write(con, item_type, item_id, mentions):
    """Make these the mentions of an answer or a page text."""
    _, table, column = ITEMS[item_type]
    con.execute(f"DELETE FROM {table} WHERE {column} = ?", (item_id,))
    con.executemany(f"INSERT INTO {table} ({column}, {', '.join(MENTION)}) VALUES (?,?,?,?,?,?)",
                    [(item_id, *(m[c] for c in MENTION)) for m in mentions])


def confirm(con, editor, item_type, item_id, brand, confirmed_=True):
    """Confirm (or withdraw) that `brand`, found by the text search in this answer or page text, is not that brand:
    only this record changes. Logged and committed. Returns True if something changed."""
    if item_type not in ITEMS:
        raise ConfigError(f"unknown item type {item_type!r}")
    key_column, table, column = ITEMS[item_type]
    brand_id = _brand_ids(con).get(brand)
    if brand_id is None:
        raise ConfigError(f"no brand named {brand!r}")
    item_id, key = int(item_id), int(item_id)
    if item_type == "answer":   # the reply's
        row = con.execute("SELECT reply_id FROM answers WHERE id = ?", (item_id,)).fetchone()
        if not row:
            raise ConfigError(f"no answer {item_id}")
        key = row[0]
    lock(con, item_type, [key])
    if item_type == "answer":   # the one that counts of it, now that no other reading can replace it
        item_id = con.execute("SELECT answer_id FROM replies WHERE id = ?", (key,)).fetchone()[0]
    false = confirmed(con, item_type, [key]).get(key, {})
    if (brand_id in false) == confirmed_:
        con.commit()   # lets go of the record
        return False
    # Every mention the text search found, in order: those left out stand where they were among all of them.
    found = [dict(zip(MENTION, r)) for r in con.execute(
        f"SELECT {', '.join(MENTION)} FROM {table} WHERE {column} = ? ORDER BY first_pos", (item_id,))]
    for m in sorted((m for m in false.values() if m), key=lambda m: m["first_pos"]):
        found.insert(m["first_pos"] - 1, m)
    log_key = f"{item_type}:{item_id}:{brand}"
    if confirmed_:
        con.execute(f"INSERT INTO false_matches ({key_column}, brand_id, editor, at) VALUES (?,?,?,?)",
                    (key, brand_id, editor, config_tables.now()))
        config_tables.log(con, editor, "false_matches", log_key, None, {"confirmed": True})
        false = {**false, brand_id: None}
    else:
        con.execute(f"DELETE FROM false_matches WHERE {key_column} = ? AND brand_id = ?", (key, brand_id))
        config_tables.log(con, editor, "false_matches", log_key, {"confirmed": True}, None)
        false = {b: m for b, m in false.items() if b != brand_id}
    write(con, item_type, item_id, leave_out(con, item_type, key, _numbered(found), false))
    restatus(con, item_type, [item_id])
    marks.mark(con, item_type, [item_id])
    con.commit()
    return True


# ---- The LLM analyses' results --------------------------------------------------------------------------------------

def _brand_ids(con):
    """{name: brand id}, by the names brands have and had, the deleted ones' too."""
    ids = {r["name"]: r["id"] for r in con.execute("SELECT id, name FROM brands")}
    return {**{old: ids[new] for old, new in config_tables.renamed_brands(con).items() if new in ids}, **ids}


def trigger_brands(cfg):
    """The tracked brands an analysis config's trigger names (`trigger: always` names none)."""
    trigger = cfg.get("trigger")
    return list(trigger.get("brands") or []) if isinstance(trigger, dict) else []


def status(con, item_type, item_id, cfg, ids=None):
    """A result's status: `false_match` when a trigger brand of the analysis is a confirmed false match in the item and
    the item names none (nothing real triggered it); else `ok`. Also when today's patterns no longer find that brand."""
    key_column, table, column = ITEMS[item_type]
    ids = ids or _brand_ids(con)
    trigger = {ids[b] for b in trigger_brands(cfg) if b in ids}
    left = {r[0] for r in con.execute(f"SELECT brand_id FROM {table} WHERE {column} = ?", (item_id,))}
    key = "?" if item_type == "page" else "(SELECT reply_id FROM answers WHERE id = ?)"
    false = {r[0] for r in con.execute(f"SELECT brand_id FROM false_matches WHERE {key_column} = {key}", (item_id,))}
    return "false_match" if trigger & false and not trigger & left else "ok"


def restatus(con, item_type, item_ids):
    """Give the results about these answers or page texts their status again, after their mentions changed."""
    key_column, _, column = ITEMS[item_type]
    key = "r.text_id" if item_type == "page" else "(SELECT a.reply_id FROM answers a WHERE a.id = r.answer_id)"
    rows = con.execute(
        f"SELECT r.id, r.{column} AS item, r.status, d.config FROM analysis_results r "
        "JOIN analyses d ON d.name = r.analysis AND d.version = r.version "
        f"WHERE r.{column} IN ({_in(item_ids) or 'NULL'}) AND (r.status = 'false_match' OR EXISTS "
        f"(SELECT 1 FROM false_matches f WHERE f.{key_column} = {key}))", list(item_ids)).fetchall()
    ids = _brand_ids(con) if rows else None
    for r in rows:
        now = status(con, item_type, r["item"], json.loads(r["config"]), ids)
        if now != r["status"]:
            con.execute("UPDATE analysis_results SET status = ? WHERE id = ?", (now, r["id"]))
