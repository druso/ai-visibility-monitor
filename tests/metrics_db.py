"""The hand-made database of test_metrics.py (every numerator and denominator counted there), shared with
test_mcp.py."""
import json

import analysis
from storage import db
from tasks import analyse

# Window: 4 weeks to 2026-11-08 (2026-10-12 .. 2026-11-08). Non-branded prompt 1, branded prompt B.
#   A1 chatgpt  done       "Orchard Hall, then Rosewood Gardens"  cites orchardhall.com (ours) and rosewoodgardens.com
#   A2 gemini   done       "Rosewood Gardens, then Orchard Hall"  cites guide.example/x (a page naming Orchard Hall)
#   A3 chatgpt  done       "Hidden Garden"                 no sources
#   A6 gemini   done       "Orchard Hall Nightclub, Ohio"   orchard_hall analysis: false match on Orchard Hall
#   A4 aio      no_answer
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
    branded = c.execute("SELECT id FROM prompts WHERE branded = 1 ORDER BY number").fetchone()[0]
    p1 = c.execute("SELECT id FROM prompts WHERE number = 1").fetchone()[0]
    assert c.execute("SELECT branded FROM prompts WHERE id = ?", (p1,)).fetchone()[0] == 0

    def run(day):
        return c.execute("INSERT INTO runs (run_date, provider, started_at) VALUES (?, 'oxylabs', ?) RETURNING id",
                         (day, day)).fetchone()[0]

    sample = iter(range(1, 100))

    def answer(run_id, prompt, engine, status, text=None):
        return c.execute("INSERT INTO responses (run_id, prompt_id, engine, location, sample_no, status, answer_md, "
                         "extracted_hash) VALUES (?,?,?,'US',?,?,?,'h') RETURNING id",
                         (run_id, prompt, engine, next(sample), status, text)).fetchone()[0]

    r, x = run("2026-11-02"), run("2026-11-09")
    ids = {
        "A1": answer(r, p1, "chatgpt", "done", "Visit the Orchard Hall, then Rosewood Gardens."),
        "A2": answer(r, p1, "gemini", "done", "Rosewood Gardens is calmer; the Orchard Hall is bigger."),
        "A3": answer(r, p1, "chatgpt", "done", "The Hidden Garden is old."),
        "A6": answer(r, p1, "gemini", "done", "The Orchard Hall Nightclub in Ohio is lovely."),
        "A4": answer(r, p1, "google_ai_overview", "no_answer"),
        "A5": answer(r, p1, "chatgpt", "failed"),
        "B1": answer(r, branded, "chatgpt", "done", "The Orchard Hall is in Marlow."),
        "X1": answer(x, p1, "chatgpt", "done", "The Orchard Hall."),
    }

    def page(url, domain, text=None):
        pid = c.execute("INSERT INTO pages (url_key, url, domain, first_seen) VALUES (?,?,?, '2026-11-02') "
                        "RETURNING id", (url, "https://" + url, domain)).fetchone()[0]
        if text:
            vid = c.execute("INSERT INTO page_versions (page_id, fetched_at, content_hash, word_count, text_md, route) "
                            "VALUES (?, '2026-11-03', ?, 9, ?, 'direct') RETURNING id", (pid, url, text)).fetchone()[0]
            c.execute("UPDATE pages SET current_version_id = ? WHERE id = ?", (vid, pid))
        return pid

    ours, rose = page("orchardhall.com/", "orchardhall.com"), page("rosewoodgardens.com/", "rosewoodgardens.com")
    guide = page("guide.example/x", "guide.example", "The best gardens: the Orchard Hall and others.")
    for resp, pg, rank in ((ids["A1"], ours, 1), (ids["A1"], rose, 2), (ids["A2"], guide, 1)):
        c.execute("INSERT INTO sources (response_id, source_type, page_id, rank) VALUES (?, 'cited', ?, ?)",
                  (resp, pg, rank))
    job = c.execute("INSERT INTO jobs (task, item_key, version) VALUES ('analyse_answer', 'k', 'v') "
                    "RETURNING id").fetchone()[0]

    def result(resp, status, prominence, false_matches=()):
        out = {"prominence": prominence, "false_matches": list(false_matches)}
        rid = c.execute("INSERT INTO analysis_results (analysis, version, item_type, response_id, job_id, model, "
                        "status, output) VALUES ('orchard_hall', 'v', 'answer', ?, ?, 'm', ?, ?) RETURNING id",
                        (resp, job, status, json.dumps(out))).fetchone()[0]
        c.execute("INSERT INTO analysis_fields (result_id, record, position, field, n, value) "
                  "VALUES (?, '', 0, 'prominence', 0, ?)", (rid, prominence))
        for i, b in enumerate(false_matches, 1):
            c.execute("INSERT INTO analysis_fields (result_id, record, position, field, n, value) "
                      "VALUES (?, 'false_matches', 0, '', ?, ?)", (rid, i, b))

    result(ids["A1"], "ok", "key")
    result(ids["A2"], "ok", "passing")
    result(ids["A6"], "false_match", "passing", ["Orchard Hall"])
    c.execute("INSERT INTO confirmed_false_matches (item_type, item_id, brand, editor, at) "
              "VALUES ('answer', ?, 'Orchard Hall', 'test', '2026-11-14')", (ids["A6"],))   # confirmed by hand
    # The SQLite search index (extraction fills it in the app); Postgres derives answer_tsv itself.
    c.execute("INSERT INTO answers_fts (answer_md, response_id) SELECT answer_md, id FROM responses "
              "WHERE answer_md != ''")
    c.commit()
    analysis.apply_config(c)
    return c
