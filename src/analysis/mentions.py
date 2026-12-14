"""Brand mentions per answer and per page version: which tracked brands a text names, in which order. Rebuildable
from responses.answer_md and page_versions.text_md at any time; rebuilt when the brands change
(analysis.apply_config())."""
from common.brands import brand_mentions, load_brands

VERSION = 2   # bump after changing a matching rule (here or in common/brands.py): the tick then rebuilds mentions


def _in(ids):
    return ",".join("?" * len(ids))


def mentions(con, response_ids=None, brands=None):
    """(Re)write mentions from responses.answer_md, for these answers or all. The caller commits."""
    brands = brands if brands is not None else load_brands(con)
    if response_ids is None:
        con.execute("DELETE FROM mentions")
        rows = con.execute("SELECT id, answer_md FROM responses WHERE answer_md IS NOT NULL").fetchall()
    else:
        ids = list(response_ids)
        con.execute(f"DELETE FROM mentions WHERE response_id IN ({_in(ids)})", ids)
        rows = con.execute(f"SELECT id, answer_md FROM responses WHERE id IN ({_in(ids)}) AND answer_md IS NOT NULL",
                           ids).fetchall()
    con.executemany(
        "INSERT INTO mentions (response_id, brand_id, first_pos, first_char, mention_count, snippet) VALUES (?,?,?,?,?,?)",
        [(r["id"], h["brand_id"], h["first_pos"], h["first_char"], h["count"], h["snippet"])
         for r in rows for h in brand_mentions(r["answer_md"], brands)])
    return len(rows)


def page_mentions(con, version_ids=None, brands=None):
    """(Re)write page_mentions from page_versions.text_md, for these versions or all. The scraper writes them when it
    stores a version; this brings them in line with brands edited since. The caller commits."""
    brands = brands if brands is not None else load_brands(con)
    if version_ids is None:
        con.execute("DELETE FROM page_mentions")
        ids = [r[0] for r in con.execute("SELECT id FROM page_versions WHERE text_md IS NOT NULL ORDER BY id")]
    else:
        ids = list(version_ids)
        if ids:
            con.execute(f"DELETE FROM page_mentions WHERE version_id IN ({_in(ids)})", ids)
    for i in range(0, len(ids), 200):
        chunk = ids[i:i + 200]
        rows = con.execute(f"SELECT id, text_md FROM page_versions WHERE id IN ({_in(chunk)}) AND text_md IS NOT NULL",
                           chunk).fetchall()
        con.executemany(
            "INSERT INTO page_mentions (version_id, brand_id, first_pos, first_char, mention_count, snippet) "
            "VALUES (?,?,?,?,?,?)",
            [(r["id"], h["brand_id"], h["first_pos"], h["first_char"], h["count"], h["snippet"])
             for r in rows for h in brand_mentions(r["text_md"], brands)])
    return len(ids)
