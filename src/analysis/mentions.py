"""Brand mentions per answer and per page text: which tracked brands a text names, in which order; and the tracked
brands of an answer's products, ads and places, which are never mentions. Rebuildable from the texts at any time;
rebuilt when the brands change (analysis.apply_config())."""
from common.brands import brand_mentions, load_brands

VERSION = 2   # bump after changing a matching rule (here or in common/brands.py): the tick then rebuilds mentions


def _in(ids):
    return ",".join("?" * len(ids))


def mentions(con, answer_ids=None, brands=None):
    """(Re)write mentions from the text of these answers, or of all that count. The caller commits."""
    brands = brands if brands is not None else load_brands(con)
    if answer_ids is None:
        con.execute("DELETE FROM mentions")
        rows = con.execute("SELECT answer_id, answer_md FROM current_answers WHERE answer_md IS NOT NULL").fetchall()
    else:
        ids = list(answer_ids)
        con.execute(f"DELETE FROM mentions WHERE answer_id IN ({_in(ids)})", ids)
        rows = con.execute(f"SELECT answer_id, answer_md FROM current_answers WHERE answer_id IN ({_in(ids)}) "
                           "AND answer_md IS NOT NULL", ids).fetchall()
    con.executemany(
        "INSERT INTO mentions (answer_id, brand_id, first_pos, mention_count, snippet) VALUES (?,?,?,?,?)",
        [(r["answer_id"], h["brand_id"], h["first_pos"], h["count"], h["snippet"])
         for r in rows for h in brand_mentions(r["answer_md"], brands)])
    return len(rows)


def page_mentions(con, text_ids=None, brands=None):
    """(Re)write page_mentions from page_texts.text_md, for these texts or all. The scraper writes them when it
    stores a text; this brings them in line with brands edited since. The caller commits."""
    brands = brands if brands is not None else load_brands(con)
    if text_ids is None:
        con.execute("DELETE FROM page_mentions")
        ids = [r[0] for r in con.execute("SELECT id FROM page_texts WHERE text_md IS NOT NULL ORDER BY id")]
    else:
        ids = list(text_ids)
        if ids:
            con.execute(f"DELETE FROM page_mentions WHERE text_id IN ({_in(ids)})", ids)
    for i in range(0, len(ids), 200):
        chunk = ids[i:i + 200]
        rows = con.execute(f"SELECT id, text_md FROM page_texts WHERE id IN ({_in(chunk)}) AND text_md IS NOT NULL",
                           chunk).fetchall()
        con.executemany(
            "INSERT INTO page_mentions (text_id, brand_id, first_pos, mention_count, snippet) "
            "VALUES (?,?,?,?,?)",
            [(r["id"], h["brand_id"], h["first_pos"], h["count"], h["snippet"])
             for r in rows for h in brand_mentions(r["text_md"], brands)])
    return len(ids)


OBJECTS = (("products", "product", ("name",)), ("ads", "ad", ("advertiser", "title")), ("places", "place", ("name",)))


def object_brands(con, answer_ids=None, brands=None):
    """(Re)write product_brands, ad_brands and place_brands from the names in products, ads and places, for these
    answers or all. Each text is matched on its own. The caller commits. Returns the number of objects read."""
    brands = brands if brands is not None else load_brands(con)
    ids = list(answer_ids or [])
    where = "" if answer_ids is None else f" WHERE answer_id IN ({_in(ids)})"
    n = 0
    for table, item, texts in OBJECTS:
        rows = con.execute(f"SELECT id, {', '.join(texts)} FROM {table}{where}", ids).fetchall()
        con.execute(f"DELETE FROM {item}_brands WHERE {item}_id IN (SELECT id FROM {table}{where})", ids)
        found = {(r["id"], h["brand_id"]) for r in rows for t in texts for h in brand_mentions(r[t] or "", brands)}
        con.executemany(f"INSERT INTO {item}_brands ({item}_id, brand_id) VALUES (?,?)", sorted(found))
        n += len(rows)
    return n
