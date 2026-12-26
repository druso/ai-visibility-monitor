"""Quote checks: is each page quote (the passage an engine pointed at, from a #:~:text= fragment) on the fetched
texts of its page? Rebuildable; reads extracted tables and page texts, writes quote_checks."""
import re


def check_quotes(con, page_ids=None):
    """Record whether each page quote (the passage an engine pointed at) is on each text of its source's
    page, or of the page that page is an alias of, for the answers that count; only pairs not checked yet. page_ids:
    only texts of these pages. Returns the number of checks added. The caller commits."""
    where, params = "", []
    if page_ids:
        where, params = f" AND v.page_id IN ({','.join('?' * len(page_ids))})", list(page_ids)
    rows = con.execute(
        "SELECT q.id AS quote_id, q.text, v.id AS text_id FROM quotes q JOIN sources s ON s.id = q.source_id "
        "JOIN current_answers a ON a.answer_id = s.answer_id "
        "JOIN pages p ON p.id = s.page_id JOIN page_texts v ON v.page_id = COALESCE(p.alias_of, p.id) "
        "WHERE q.kind = 'page' AND NOT EXISTS (SELECT 1 FROM quote_checks k WHERE k.quote_id = q.id "
        "AND k.text_id = v.id)" + where, params).fetchall()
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
