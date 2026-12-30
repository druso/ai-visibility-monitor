"""Answers: the prompt × engine grid, one answer with everything about it (the answer inspector), full-text search.
No Streamlit."""
import json
import re
from contextlib import suppress
from dataclasses import replace

import pandas as pd

from common.words import BadSearch, parse   # noqa: F401: BadSearch, for the callers of search()
from figures import basis, frame
from storage import config_tables, db, marks, schedule

ROLES = {"cited": "Cited", "listed": "Listed, not cited"}
ROLE_UNKNOWN = "Cited or only listed: the reply doesn't tell"   # role NULL


def prompt_grid(con, f):
    """One row per prompt × engine in the window (branded prompts too, flagged): answers (n), answers naming us
    (k), the brand most often named first, and the share."""
    f = basis.every_prompt(f)
    ans = basis.answers(con, f)
    if ans.empty:
        return pd.DataFrame(columns=["prompt_id", "number", "text", "group_code", "branded", "engine", "n", "k",
                                     "share", "first_brand"])
    h = basis.hits(con, f)
    us = set(h.loc[h["brand"] == basis.us(f), "answer_id"])
    ans = ans.assign(named=ans["answer_id"].isin(us))
    g = ans.groupby(["prompt_id", "engine"])
    out = g.agg(n=("answer_id", "nunique"), k=("named", "sum")).reset_index()
    out = out.merge(first_named(con, f), on=["prompt_id", "engine"], how="left")
    out["share"] = out["k"] / out["n"]
    latest = ans.sort_values(["due_at", "answer_id"]).drop_duplicates("prompt_id", keep="last")
    out = out.merge(latest[["prompt_id", "branded"]], on="prompt_id")   # as its latest answer was read
    texts = prompts(con, f)[["prompt_id", "number", "text", "group_code"]]
    out = texts.merge(out, on="prompt_id").sort_values(["number", "engine"], ignore_index=True)
    return out[["prompt_id", "number", "text", "group_code", "branded", "engine", "n", "k", "first_brand", "share"]]


def first_named(con, f, by=("prompt_id", "engine")):
    """The brand most often named first per group of `by`: its columns and first_brand; no row where none was named."""
    first = basis.hits(con, f)
    first = first[(first["first_pos"] == 1) & (first["brand"] != basis.US)][["answer_id", "brand"]]
    named = basis.answers(con, f).merge(first, on="answer_id")
    return named.groupby(list(by))["brand"].agg(lambda s: s.value_counts().index[0]).rename("first_brand").reset_index()


def brand_spans(text, brands):
    """Where a text names these brands ([{name, patterns}]), as [(start, end, name)] in its order: of two that overlap, the
    longer."""
    found = []
    for b in brands:
        for p in b["patterns"]:
            with suppress(re.error):
                found += [(m.start(), m.end(), b["name"]) for m in re.finditer(p, text, re.I) if m.end() > m.start()]
    keep, taken = [], set()
    for s in sorted(found, key=lambda s: (s[0] - s[1], s[0])):
        if taken.isdisjoint(range(s[0], s[1])):
            keep.append(s)
            taken.update(range(s[0], s[1]))
    return sorted(keep)


def prompts(con, f):
    """Every prompt: prompt_id, number, text, group_code, group_name, branded (names us by today's brands,
    config_tables.prompts_naming()), active, intent, weight."""
    df = frame(con, "SELECT p.id AS prompt_id, p.number, p.text, p.group_code, p.group_name, p.active, p.intent, "
                    "p.weight FROM prompts p ORDER BY p.number")
    df.insert(5, "branded", df["prompt_id"].isin(config_tables.prompts_naming(con, f.perspective)).astype(int))
    return df


def prompt_answers(con, f, prompt_id):
    """What came back to a prompt in the window, collections under way and replies without an answer included:
    reply_id, answer_id (None without an answer), collected_on, engine, outcome (health.QUESTIONS), error."""
    sql, params = basis.questions_sql(f)
    df = frame(con, f"SELECT reply_id, answer_id, due_at AS collected_on, engine, outcome, error FROM ({sql}) b "
                    "WHERE prompt_id = ? ORDER BY due_at DESC, reply_id DESC, engine", [*params, prompt_id])
    return df.assign(answer_id=df["answer_id"].astype("Int64"),
                     collected_on=df["collected_on"].map(schedule.shown(con)))


def outputs(con, item_type, item_id):
    """The LLM results of an answer or a page text, per analysis the output that would count: analysis, version, model,
    output, needed (0: the record no longer needs the analysis, so it is in no figure) and out_of_step (1: made from
    what the record no longer says)."""
    return [{**dict(r), "output": json.loads(r["output"])} for r in con.execute(
        "SELECT analysis, version, model, output, needed, out_of_step FROM mark_outputs "
        f"WHERE {marks.COLUMN[item_type]} = ? ORDER BY analysis", (item_id,))]


def answer(con, f, answer_id):
    """Everything about one answer: the answer and its prompt (`replaced_by`: the answer that counts instead, when its
    reply was read again; None: this one counts); brands (with snippet, whether each is us and whether an
    analysis called it a false match), and `false_matches`, the names confirmed as false; sources by role with page,
    owner and quotes; organic results (AI Overview); LLM results; and the id of the answer before it to the same prompt
    on the same engine and provider (None if none)."""
    names_us, us = basis.branded_sql(f, "a.id")
    a = con.execute(
        "SELECT a.id, r.id AS reply_id, r.engine, a.has_answer, a.model, a.answer_md, r.prompt_id, c.due_at, "
        "c.provider, "
        "CASE WHEN r.answer_id = a.id THEN NULL ELSE r.answer_id END AS replaced_by, "
        f"p.number, p.text AS prompt, {names_us} AS branded FROM answers a JOIN replies r ON r.id = a.reply_id "
        "JOIN collections c ON c.id = r.collection_id JOIN prompts p ON p.id = r.prompt_id WHERE a.id = ?",
        (*us, answer_id)).fetchone()
    if not a:
        return None
    a = dict(zip(a.keys(), a))
    a["collected_on"] = schedule.shown(con)(a["due_at"])
    results = outputs(con, "answer", answer_id)
    configs = {(name, version): cfg for name, version, cfg in con.execute("SELECT name, version, config FROM analyses")}
    renamed = config_tables.renamed_brands(con)
    false, main = set(), config_tables.main_analysis(con)
    for r in results:
        fm = json.loads(configs[(r["analysis"], r["version"])]).get("false_match_field")
        if fm and r["analysis"] == main:   # the main analysis's flags only, as on Data quality
            false |= {renamed.get(b, b) for b in r["output"].get(fm, [])}
    brands = [dict(zip(r.keys(), r), us=basis.is_ours(f, r["name"], r["kind"]), false_match=r["name"] in false)
              for r in con.execute("SELECT b.name, m.kind, m.first_pos, m.mention_count, m.snippet FROM mentions m "
                                   "JOIN brands b ON b.id = m.brand_id WHERE m.answer_id = ? ORDER BY m.first_pos",
                                   (answer_id,))]
    confirmed = [r[0] for r in con.execute("SELECT b.name FROM false_matches c JOIN brands b ON b.id = c.brand_id "
                                           "WHERE c.reply_id = ? ORDER BY b.name", (a["reply_id"],))]
    # Not from source_details, which has only the answers that count.
    sources = basis.with_owner(f, frame(
        con, "SELECT s.id AS source_id, s.role, s.marked, s.linked, s.rank, s.page_id, s.title, s.source_name, p.url, "
             f"p.domain, {basis.SITE}, l.page_type FROM sources s JOIN pages p ON p.id = s.page_id "
             "JOIN source_light l ON l.source_id = s.id LEFT JOIN answer_sites w ON w.answer_id = s.answer_id "
             f"AND w.domain = p.domain {basis.SITE_NAMES} WHERE s.answer_id = ? ORDER BY s.role, s.rank", (answer_id,)))
    quotes = frame(con, "SELECT q.source_id, q.kind, q.text FROM quotes q JOIN sources s ON s.id = q.source_id "
                        "WHERE s.answer_id = ? ORDER BY q.source_id, q.kind, q.position", (answer_id,))
    organic = frame(con, "SELECT rank, url, url_key, domain, title FROM organic_results WHERE answer_id = ? "
                         "ORDER BY rank", (answer_id,))
    prev = con.execute(
        "SELECT answer_id FROM current_answers WHERE prompt_id = ? AND engine = ? AND provider = ? "
        "AND (due_at < ? OR (due_at = ? AND reply_id < ?)) AND has_answer = 1 "
        "ORDER BY due_at DESC, reply_id DESC LIMIT 1",
        (a["prompt_id"], a["engine"], a["provider"], a["due_at"], a["due_at"], a["reply_id"])).fetchone()
    return {"answer": a, "brands": brands, "false_matches": confirmed, "sources": sources, "quotes": quotes,
            "organic": organic, "results": results, "previous_id": prev[0] if prev else None}


def search(con, f, words):
    """The base set's answers with these words (common/words.py) in their text: answer_id, snippet (the words in **bold**),
    the best match first. Postgres also finds a word's other forms (English); SQLite, as written."""
    terms = parse(words)
    if db.is_postgres():
        query = " && ".join(("!!" if t.without else "") + "(" + " || ".join(["phraseto_tsquery('english', ?)"] * len(t.any))
                            + ")" for t in terms)
        sql = (f"SELECT id AS answer_id, ts_headline('english', answer_md, tsq, "
               f"'StartSel=**, StopSel=**, MaxWords=24, MinWords=12') AS snippet "
               f"FROM answers, (SELECT {query} AS tsq) q WHERE answer_tsv @@ tsq ")
        order, match = "ORDER BY ts_rank(answer_tsv, tsq) DESC, id", [w for t in terms for w in t.any]
        column = "id"
    else:
        def said(without):
            return ["(" + " OR ".join('"' + w.replace('"', '""') + '"' for w in t.any) + ")" for t in terms
                    if t.without == without]
        sql = ("SELECT answer_id, snippet(answers_fts, 0, '**', '**', '…', 24) AS snippet "
               "FROM answers_fts WHERE answers_fts MATCH ? ")
        order, match, column = "ORDER BY rank, answer_id", [" NOT ".join([" AND ".join(said(False)), *said(True)])], "answer_id"
    base, params = basis.base_sql(f)
    return frame(con, f"{sql} AND {column} IN (SELECT answer_id FROM ({base}) b) {order}", [*match, *params])


def listed(con, f, words=None, oldest=False):
    """The base set's answers as a list, the newest first: answer_id, collected_on (as lists show it), engine, prompt_id,
    branded (its prompt names us), names_us and, with words to find, snippet."""
    ans, h = basis.answers(con, f), basis.hits(con, f)
    if words:
        ans = ans.merge(search(con, f, words), on="answer_id")
    ans = ans.assign(names_us=ans["answer_id"].isin(h.loc[h["brand"] == basis.us(f), "answer_id"]))
    ans = ans.sort_values(["due_at", "answer_id"], ascending=oldest, ignore_index=True)
    ans["collected_on"] = ans["due_at"].map(schedule.shown(con))
    return ans[["answer_id", "collected_on", "engine", "prompt_id", "branded", "names_us", *(["snippet"] if words else [])]]


def comparing(con, f, brands=None):
    """The prompts of the window that name both us and a competitor (one of `brands`, if given), so that ask which is
    better: their ids. No figure of the prompts that don't name us has them."""
    ids = basis.answers(con, replace(f, branded=1, brands=None, fields=None))[["answer_id", "prompt_id"]]
    named = frame(con, "SELECT q.answer_id, b.name FROM question_brands q JOIN brands b ON b.id = q.brand_id "
                       "WHERE q.kind = 'competitor'")
    if brands:
        named = named[named["name"].isin(brands)]
    return sorted(ids.loc[ids["answer_id"].isin(named["answer_id"]), "prompt_id"].unique().tolist())


CARDS = ("ads", "products", "places")


def cards(con, answer_id):
    """What an answer shows beside its text: {ads, products (each with its offers), places, searches}, each a list of dicts
    in its order, with the tracked brands in them."""
    def rows(sql):
        return frame(con, sql, (answer_id,)).to_dict("records")
    out = {}
    for table in CARDS:
        one = table[:-1]
        named = {}
        for i, brand in con.execute(f"SELECT x.{one}_id, b.name FROM {one}_brands x JOIN brands b ON b.id = x.brand_id "
                                    f"JOIN {table} t ON t.id = x.{one}_id WHERE t.answer_id = ? ORDER BY b.name", (answer_id,)):
            named.setdefault(i, []).append(brand)
        out[table] = [{**r, "brands": named.get(r["id"])} for r in rows(
            f"SELECT * FROM {table} WHERE answer_id = ? ORDER BY placement, position")]
    offers = {}
    for o in rows("SELECT o.* FROM offers o JOIN products p ON p.id = o.product_id WHERE p.answer_id = ? "
                  "ORDER BY o.product_id, o.position"):
        offers.setdefault(o.pop("product_id"), []).append(
            {k: o[k] for k in ("merchant", "price", "price_before", "currency", "url") if pd.notna(o[k])})
    for p in out["products"]:
        p["offers"] = offers.get(p["id"])
    inner = {"id", "answer_id", "position", "url_key", "domain"}
    out = {k: [{c: v for c, v in r.items() if c not in inner} for r in v] for k, v in out.items()}
    return {**out, "searches": [r["text"] for r in rows("SELECT text FROM search_queries WHERE answer_id = ? ORDER BY position")]}
