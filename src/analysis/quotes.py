"""Quote checks: is each page quote (the passage an engine pointed at, from a #:~:text= fragment) on the text its
citation was read with? Checked once per citation and text; reads extracted tables and page texts, writes
quote_checks."""
import re


def check_quotes(con, answer_ids=None, text_ids=None):
    """Check the page quotes of these answers, of the citations read with these texts, or all: only what isn't checked
    yet. Returns the number of checks added. The caller commits."""
    column, ids = ("s.answer_id", answer_ids) if answer_ids is not None else ("l.text_id", text_ids)
    where = "" if ids is None else f"AND {column} IN ({','.join('?' * len(ids)) or 'NULL'})"
    rows = con.execute(
        "SELECT q.id AS quote_id, q.text, l.text_id FROM quotes q JOIN sources s ON s.id = q.source_id "
        "JOIN source_light l ON l.source_id = s.id WHERE q.kind = 'page' AND l.text_id IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM quote_checks k WHERE k.quote_id = q.id AND k.text_id = l.text_id) "
        f"{where}", list(ids or [])).fetchall()
    texts = {}
    for vid in {r["text_id"] for r in rows}:
        texts[vid] = plain_text(con.execute("SELECT text_md FROM page_texts WHERE id = ?", (vid,)).fetchone()[0])
    con.executemany("INSERT INTO quote_checks (quote_id, text_id, found) VALUES (?,?,?) ON CONFLICT DO NOTHING",
                    [(r["quote_id"], r["text_id"], int(quote_found(r["text"], texts[r["text_id"]])))
                     for r in rows])
    return len(rows)


def plain_text(text):
    """Text for quote matching: no Markdown markup, straight quotes, single spaces, lower case."""
    text = re.sub(r"[*_`#|>\[\]]+", " ", text or "").translate(str.maketrans("‘’“”", "''\"\""))
    return " ".join(text.split()).lower()


def quote_found(quote, text):
    """Each part of a page quote ("start … end") is in the page's text, as plain_text()."""
    return all(plain_text(p) in text for p in quote.split("…") if p.strip())
