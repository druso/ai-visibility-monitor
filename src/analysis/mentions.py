"""Brand mentions per answer and per page text: which tracked brands a text names, in which order, less the confirmed
false matches; and the tracked brands of an answer's question, products, ads and places, which are never mentions. Each
is kept with the brand's kind of the day. Part of the light analysis (light.py), which calls all of it."""
from common.brands import brand_mentions
from storage import false_matches

VERSION = 2   # bump after changing a matching rule (here or in common/brands.py): light.version() then changes


def _in(ids):
    return ",".join("?" * len(ids))


def _found(text, setup):
    """The mentions in a text, as false_matches.MENTION names them."""
    return [{"brand_id": h["brand_id"], "kind": setup.kinds[h["brand_id"]], "first_pos": h["first_pos"],
             "mention_count": h["count"], "snippet": h["snippet"]} for h in brand_mentions(text or "", setup.brands)]


def mentions(con, item_type, rows, setup):
    """(Re)write the mentions of these answers or page texts: rows of (its id, the id its confirmed false matches go by,
    its text). The caller commits."""
    false_matches.lock(con, item_type, [key for _, key, _ in rows])
    confirmed = false_matches.confirmed(con, item_type, [key for _, key, _ in rows])
    for item_id, key, text in rows:
        found = _found(text, setup)
        if key in confirmed:
            found = false_matches.leave_out(con, item_type, key, found, confirmed[key])
        false_matches.write(con, item_type, item_id, found)


def question_brands(con, answers, setup):
    """(Re)write question_brands of these answers: rows of (answer id, its question). The caller commits."""
    con.execute(f"DELETE FROM question_brands WHERE answer_id IN ({_in(answers)})", [a for a, _ in answers])
    con.executemany("INSERT INTO question_brands (answer_id, brand_id, kind) VALUES (?,?,?)",
                    [(a, m["brand_id"], m["kind"]) for a, question in answers for m in _found(question, setup)])


OBJECTS = (("products", "product", ("name",)), ("ads", "ad", ("advertiser", "title")), ("places", "place", ("name",)))


def object_brands(con, answer_ids, setup):
    """(Re)write product_brands, ad_brands and place_brands from the names in the products, ads and places of these
    answers. Each text is matched on its own. The caller commits."""
    ids = list(answer_ids)
    where = f"WHERE answer_id IN ({_in(ids)})"
    for table, item, texts in OBJECTS:
        rows = con.execute(f"SELECT id, {', '.join(texts)} FROM {table} {where}", ids).fetchall()
        con.execute(f"DELETE FROM {item}_brands WHERE {item}_id IN (SELECT id FROM {table} {where})", ids)
        found = {(r["id"], m["brand_id"], m["kind"]) for r in rows for t in texts for m in _found(r[t], setup)}
        con.executemany(f"INSERT INTO {item}_brands ({item}_id, brand_id, kind) VALUES (?,?,?)", sorted(found))
