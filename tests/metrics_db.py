"""The hand-made database of test_metrics.py (every numerator and denominator counted there), shared with
test_mcp.py."""
import builders
from storage import config_tables, db, false_matches
from tasks import analyse

# Window: 4 weeks to 2026-11-08 (2026-10-12 .. 2026-11-08). Non-branded prompt 1, branded prompt B.
#   A1 chatgpt  done       "Orchard Hall, then Rosewood Gardens"  cites orchardhall.com (ours) and rosewoodgardens.com
#   A2 gemini   done       "Rosewood Gardens, then Orchard Hall"  cites guide.example/x (a page naming Orchard Hall)
#   A3 chatgpt  done       "Hidden Garden"                 no sources
#   A6 gemini   done       "Orchard Hall Nightclub, Ohio"   orchard_hall analysis: false match on Orchard Hall
#   A4 aio      no AI Overview shown
#   A5 chatgpt  failed
#   B1 chatgpt  done (branded prompt) "Orchard Hall"
#   X1 chatgpt  done 2026-11-09 (next week, outside) "Orchard Hall"
# orchard_hall outputs: A1 prominence key, A2 prominence passing, A6 a confirmed false match: no longer needed. B1 and
# X1 are due.


def build(path):
    """The fixture database at `path` (SQLite; None: the app's database), committed; returns an open connection to it."""
    c = db.connect(path)
    db.seed(c)
    analyse.sync_definitions(c)
    naming = config_tables.prompts_naming(c)
    numbers = dict(c.execute("SELECT number, id FROM prompts ORDER BY number").fetchall())
    branded = next(n for n, i in numbers.items() if i in naming)
    assert numbers[1] not in naming

    def answer(collection, prompt, engine, status, text=None):
        if status == "failed":
            return builders.reply(c, collection, prompt, engine, "failed", error="boom")
        return builders.answer(c, collection, prompt, engine, text, has_answer=int(status == "done"))

    r, x = builders.collection(c), builders.collection(c, "2026-11-09")
    ids = {
        "A1": answer(r, 1, "chatgpt", "done", "Visit the Orchard Hall, then Rosewood Gardens."),
        "A2": answer(r, 1, "gemini", "done", "Rosewood Gardens is calmer; the Orchard Hall is bigger."),
        "A3": answer(r, 1, "chatgpt", "done", "The Hidden Garden is old."),
        "A6": answer(r, 1, "gemini", "done", "The Orchard Hall Nightclub in Ohio is lovely."),
        "A4": answer(r, 1, "google_ai_overview", "no answer"),
        "A5": answer(r, 1, "chatgpt", "failed"),
        "B1": answer(r, branded, "chatgpt", "done", "The Orchard Hall is in Marlow."),
        "X1": answer(x, 1, "chatgpt", "done", "The Orchard Hall."),
    }

    ours, rose = builders.page(c, "orchardhall.com"), builders.page(c, "rosewoodgardens.com")
    guide = builders.page(c, "guide.example/x", "The best gardens: the Orchard Hall and others.")
    for resp, page in ((ids["A1"], ours), (ids["A1"], rose), (ids["A2"], guide)):
        builders.source(c, resp, page)

    def output(resp, prominence, false_matches=()):
        fields = [("", 0, "prominence", 0, prominence)]
        fields += [("false_matches", 0, "", i, b) for i, b in enumerate(false_matches, 1)]
        builders.output(c, "orchard_hall", fields, answer_id=resp,
                        reply={"prominence": prominence, "false_matches": list(false_matches)})

    output(ids["A1"], "key")
    output(ids["A2"], "passing")
    output(ids["A6"], "passing", ["Orchard Hall"])
    false_matches.confirm(c, "test", "answer", ids["A6"], "Orchard Hall")
    # The SQLite search index (extraction fills it in the app); Postgres derives answer_tsv itself.
    if path:
        c.execute("INSERT INTO answers_fts (answer_md, answer_id) SELECT answer_md, id FROM answers "
                  "WHERE answer_md != ''")
    c.commit()
    return c
