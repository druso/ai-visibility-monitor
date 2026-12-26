"""The hand-made database of test_metrics.py (every numerator and denominator counted there), shared with
test_mcp.py."""
import analysis
import builders
from storage import db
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
# orchard_hall results: A1 ok prominence key, A2 ok prominence passing, A6 false_match.


def build(path):
    """The fixture database at `path` (SQLite), committed; returns an open connection to it."""
    c = db.connect(path)
    db.seed(c)
    analyse.sync_definitions(c)
    c.execute("UPDATE prompt_analyses SET since = '2026-01-01'")
    branded = c.execute("SELECT MIN(number) FROM prompts WHERE branded = 1").fetchone()[0]
    assert not c.execute("SELECT branded FROM prompts WHERE number = 1").fetchone()[0]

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
    job = builders.job(c)

    def result(resp, status, prominence, false_matches=()):
        fields = [("", 0, "prominence", 0, prominence)]
        fields += [("false_matches", 0, "", i, b) for i, b in enumerate(false_matches, 1)]
        builders.result(c, "orchard_hall", job, fields, answer_id=resp, status=status,
                        output={"prominence": prominence, "false_matches": list(false_matches)})

    result(ids["A1"], "ok", "key")
    result(ids["A2"], "ok", "passing")
    result(ids["A6"], "false_match", "passing", ["Orchard Hall"])
    c.execute("INSERT INTO confirmed_false_matches (item_type, item_id, brand, editor, at) "
              "VALUES ('answer', ?, 'Orchard Hall', 'test', '2026-11-14')", (ids["A6"],))   # confirmed by hand
    # The SQLite search index (extraction fills it in the app); Postgres derives answer_tsv itself.
    c.execute("INSERT INTO answers_fts (answer_md, answer_id) SELECT answer_md, id FROM answers "
              "WHERE answer_md != ''")
    c.commit()
    analysis.apply_config(c)
    return c
