"""What was received, as it came: a provider's reply and a page's HTML, unpacked."""
import gzip
import json
import re


def reply(con, reply_id):
    """The provider's reply as JSON text, its characters readable; None when there is no such reply or nothing came."""
    row = con.execute("SELECT raw_json FROM replies WHERE id = ?", (reply_id,)).fetchone()
    return row and row[0] and json.dumps(json.loads(gzip.decompress(row[0])), ensure_ascii=False)


def page_html(con, page_id):
    """The HTML of a page's current text (of the page it is an alias of); None when there is none."""
    row = con.execute("SELECT t.html_gz FROM pages p JOIN pages m ON m.id = COALESCE(p.alias_of, p.id) "
                      "JOIN page_texts t ON t.id = m.current_text_id WHERE p.id = ?", (page_id,)).fetchone()
    return row and row[0] and gzip.decompress(row[0]).decode("utf-8", "replace")


def places(text, words, start=0, around=200):
    """Where these words stand in a text from `start` on, whatever their case: [{at, text}], with `around` characters on
    each side; one entry for those that close together."""
    out, end = [], -1
    for m in re.compile(re.escape(words), re.I).finditer(text, start):
        if m.start() < end:
            continue
        end = m.end() + around
        out.append({"at": m.start(), "text": text[max(0, m.start() - around):end]})
    return out
