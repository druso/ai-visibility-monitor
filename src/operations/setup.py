"""Reads behind the Configuration page: the tables as they are, a brand's patterns tested on stored answers and pages
before saving, brand candidates from the LLM analyses, the most used unlabelled domains, the change log. Writes go
through storage/config_tables.py. No Streamlit."""
import dataclasses
import json
import re
from collections import Counter, defaultdict

import pandas as pd
import yaml

import config
from analysis import light, pages
from common import brands as cb
from common import light_rules, urls
from figures import frame
from storage import config_tables, redo_requests


def brands(con):
    """Every brand with its kind, patterns (one per line), answers and cited page versions naming it (all time), and
    the analyses naming it (a rename or delete is refused while one does)."""
    df = frame(con, "SELECT b.name, b.kind, b.patterns, "
                    "(SELECT COUNT(*) FROM mentions m JOIN current_answers a ON a.answer_id = m.answer_id "
                    " WHERE m.brand_id = b.id) AS answers, "
                    "(SELECT COUNT(*) FROM page_mentions m JOIN page_texts v ON v.id = m.text_id "
                    " WHERE m.brand_id = b.id AND v.replaced_by IS NULL) AS pages FROM brands b "
                    "WHERE b.deleted_at IS NULL")
    df["patterns"] = ["\n".join(json.loads(p)) for p in df["patterns"]]
    used = config_tables.analysis_brands(con)
    df["analyses"] = [", ".join(used.get(n, [])) for n in df["name"]]
    order = {k: i for i, k in enumerate(config_tables.KINDS)}
    return df.sort_values(["kind", "name"], key=lambda s: s.map(order) if s.name == "kind" else s,
                          ignore_index=True)


def _texts(con, limit):
    """The latest answered answers and current page versions: kind, id, label, text."""
    ans = frame(con, "SELECT 'answer' AS kind, a.answer_id AS id, p.number, a.engine, a.answer_md AS text "
                     "FROM current_answers a JOIN prompts p ON p.id = a.prompt_id WHERE a.has_answer = 1 "
                     "ORDER BY a.answer_id DESC LIMIT ?", (limit,))
    ans["label"] = [f"#{n} {e}" for n, e in zip(ans["number"], ans["engine"])]
    pages = frame(con, "SELECT 'page' AS kind, v.id, p.url AS label, v.text_md AS text FROM pages p "
                       "JOIN page_texts v ON v.id = p.current_text_id WHERE v.text_md IS NOT NULL "
                       "ORDER BY p.id DESC LIMIT ?", (limit,))
    return pd.concat([ans[["kind", "id", "label", "text"]], pages[["kind", "id", "label", "text"]]],
                     ignore_index=True)


def test_patterns(con, patterns, current=None, limit=500):
    """New patterns tried on the latest `limit` answers and `limit` page versions, against the brand's current ones
    (`current`: its name, None for a new brand). Returns {'answers': n texts searched, 'pages': n, 'matched':
    {'answer': k, 'page': k}, 'before': {...} (current patterns), 'rows': DataFrame of the texts whose match changes
    or (new brand) matches: kind, label, change ('added' | 'removed' | 'matched'), snippet}."""
    config_tables.check_brand("test", "own", patterns)
    new = [(0, "new", [re.compile(p, re.I) for p in patterns])]
    old = None
    if current:
        row = con.execute("SELECT patterns FROM brands WHERE name = ?", (current,)).fetchone()
        old = [(0, "old", [re.compile(p, re.I) for p in json.loads(row[0])])] if row else None
    t = _texts(con, limit)
    rows, matched, before = [], {"answer": 0, "page": 0}, {"answer": 0, "page": 0}
    for kind, label, text in zip(t["kind"], t["label"], t["text"]):
        a = cb.brand_mentions(text, new)
        b = cb.brand_mentions(text, old) if old else []
        matched[kind] += bool(a)
        before[kind] += bool(b)
        if a and not b:
            rows.append((kind, label, "added" if old else "matched", a[0]["snippet"]))
        elif b and not a:
            rows.append((kind, label, "removed", b[0]["snippet"]))
    return {"answers": int((t["kind"] == "answer").sum()), "pages": int((t["kind"] == "page").sum()),
            "matched": matched, "before": before if old else None,
            "rows": pd.DataFrame(rows, columns=["kind", "label", "change", "snippet"])}


def missed_brands(con):
    """(the main analysis, its field that lists the brands our text search missed), as its report settings name it; None
    for what there isn't."""
    name = config_tables.main_analysis(con)
    report = config_tables.checked_setting(con, f"report.{name}") or {}
    return name, report.get(config_tables.MISSED_BRANDS)


def candidates_off(con):
    """Why there can be no brand candidate, or None."""
    name, field = missed_brands(con)
    if field:
        return None
    if not name:
        return "There is no main analysis to list them (Configuration › Analyses)."
    return f"The analysis `{name}` lists no missed brands (`{config_tables.MISSED_BRANDS}` in its report settings)."


def candidates(con, limit=40):
    """Brand candidates: the names in the main analysis's list of missed brands (a second analysis of the same items
    doubles none) that no tracked brand's patterns match, counted: name, answers, pages, last_seen (the latest
    result's date)."""
    analysis, field = missed_brands(con)
    df = frame(con, "SELECT af.value AS name, CASE WHEN o.answer_id IS NULL THEN 'page' ELSE 'answer' END AS item_type, "
                    "o.created_at FROM analysis_fields af JOIN current_outputs o ON o.output_id = af.output_id "
                    "WHERE af.record = ? AND o.analysis = ?", (field, analysis))
    if df.empty:
        return pd.DataFrame(columns=["name", "answers", "pages", "last_seen"])
    tracked = cb.load_brands(con)
    df["name"] = df["name"].str.strip()
    known = {n: bool(cb.brand_mentions(n, tracked)) for n in df["name"].unique()}
    df = df[~df["name"].map(known)]
    out = df.groupby("name").agg(answers=("item_type", lambda s: int((s == "answer").sum())),
                                 pages=("item_type", lambda s: int((s == "page").sum())),
                                 last_seen=("created_at", lambda s: str(max(s))[:10])).reset_index()
    out["n"] = out["answers"] + out["pages"]
    return out.sort_values(["n", "name"], ascending=[False, True]).drop(columns="n").head(limit).reset_index(drop=True)


def earlier_settings(con, date_from=None):
    """The past answers, from a day on, that were read with other brands, labels, site types, page words or rules than
    today's, since an edit applies to new answers: redo_requests.light_preview()."""
    today = light_rules.version(config_tables.light_settings(*config_tables.light_tables(con)))
    return redo_requests.light_preview(con, redo_requests.scope(date_from), today)


def read_otherwise(con, roles, words):
    """The stored listings (each source of an answer) that would be read otherwise with these roles of the site types,
    {type: role}, and these page words than with today's: {'listings', 'pages', 'answers', 'changes': the kinds of
    change with their listings, most first}. A listing reads otherwise when its page's type or its site's role does."""
    setup = light.load(con)
    draft = dataclasses.replace(setup, roles=roles, words=words, sites={})
    rows = con.execute(
        "SELECT s.answer_id, t.id AS page_id, t.url, t.domain, l.text_id, v.title, v.meta_types, v.published, "
        "x.words FROM current_answers a JOIN sources s ON s.answer_id = a.answer_id "
        "JOIN source_light l ON l.source_id = s.id JOIN pages p ON p.id = s.page_id "
        "JOIN pages t ON t.id = COALESCE(p.alias_of, p.id) LEFT JOIN page_texts v ON v.id = l.text_id "
        "LEFT JOIN text_light x ON x.text_id = l.text_id").fetchall()

    def content(r):
        return r["text_id"] and {"title": r["title"], "meta_types": json.loads(r["meta_types"] or "[]"),
                                 "published": r["published"], "words": r["words"], "heading_brands": 0}

    def said(by, r, content_):
        role = by.site(r["domain"])[1]
        return pages.page_type(r["url"], role, by.words, content_)[0], role
    # How many brands a page's headings name takes its whole text: read only for one whose type hangs on it.
    unsure, first = {}, {}
    for r in rows:
        if (k := (r["page_id"], r["text_id"])) not in first:
            first[k] = before, after = said(setup, r, content(r)), said(draft, r, content(r))
            if r["text_id"] and before != after:
                unsure[k] = r
    light.load_contents(con, [r["text_id"] for r in unsure.values()], setup)
    for k, r in unsure.items():
        first[k] = said(setup, r, setup.contents[r["text_id"]]), said(draft, r, setup.contents[r["text_id"]])
    hit = [(r, *first[r["page_id"], r["text_id"]]) for r in rows]
    hit = [(r, before, after) for r, before, after in hit if before != after]
    kinds = Counter(f"{a[0]} → {b[0]}" if a[0] != b[0] else f"role {a[1] or 'none'} → {b[1] or 'none'}"
                    for _, a, b in hit)
    return {"listings": len(hit), "pages": len({r["page_id"] for r, *_ in hit}),
            "answers": len({r["answer_id"] for r, *_ in hit}), "changes": kinds.most_common()}


def versions(con, name):
    """The versions of an analysis, the one made current last first: [(version, the day it became current)]."""
    return [(r[0], r[1][:10]) for r in con.execute("SELECT version, current_since FROM analyses WHERE name = ? "
                                                   "ORDER BY current_since DESC, version", (name,))]


def suggest_pattern(name):
    """A first pattern for a new brand: its name, escaped, on word boundaries."""
    return r"\b" + re.escape(name.strip().lower()).replace(r"\ ", r"\s+") + r"\b"


def labels(con):
    """The domain labels: domain, type, brand, source, note, and the answers citing the domain (all time)."""
    return frame(con, "SELECT l.domain, l.type, b.name AS brand, l.source, l.note, "
                      "(SELECT COUNT(DISTINCT s.answer_id) FROM sources s JOIN current_answers a "
                      " ON a.answer_id = s.answer_id JOIN pages p ON p.id = s.page_id "
                      " WHERE s.role = 'cited' AND p.domain = l.domain) AS answers "
                      "FROM domain_labels l LEFT JOIN brands b ON b.id = l.brand_id ORDER BY answers DESC, l.domain")


def labels_by_type(con):
    """{site type: the domain labels that have it}."""
    return dict(con.execute("SELECT type, COUNT(*) FROM domain_labels GROUP BY type").fetchall())


def unlabelled(con, limit=50):
    """The most used domains that no label covers today and that were of no known type when last cited (answers citing
    them, all time), with a page of each."""
    df = frame(con, "SELECT p.domain, COUNT(DISTINCT s.answer_id) AS answers, MIN(p.url) AS example "
                    "FROM sources s JOIN current_answers a ON a.answer_id = s.answer_id "
                    "JOIN pages p ON p.id = s.page_id WHERE s.role = 'cited' GROUP BY p.domain "
                    "ORDER BY answers DESC, p.domain")
    latest = dict(con.execute("SELECT w.domain, w.site_type FROM answer_sites w JOIN current_answers a "
                              "ON a.answer_id = w.answer_id ORDER BY a.due_at, a.answer_id").fetchall())
    labels_ = config_tables.labels(con)
    return df[[latest.get(d) == config.UNCLASSIFIED and not urls.most_specific(d, labels_) for d in df["domain"]]] \
        .head(limit).reset_index(drop=True)


def prompts(con):
    """Every prompt with its editable fields, whether it names one of our brands (as they are today) and the analyses
    switched on (with the date, when that was done later than the prompt)."""
    df = frame(con, "SELECT id, number, text, group_code, group_name, intent, weight, active, external_id "
                    "FROM prompts ORDER BY number")
    df.insert(8, "branded", df["id"].isin(config_tables.prompts_naming(con)).astype(int))
    on = defaultdict(list)
    for (analysis,) in con.execute("SELECT DISTINCT analysis FROM prompt_analyses ORDER BY 1").fetchall():
        for prompt_id, since in config_tables.switched_on_since(con, analysis).items():
            on[prompt_id].append(f"{analysis} (since {since})" if since else analysis)
    df["analyses"] = [", ".join(on[i]) for i in df["id"]]
    return df


def switched_on(con, analysis):
    """The prompt ids with the analysis switched on."""
    return {r[0] for r in con.execute("SELECT prompt_id FROM prompt_analyses WHERE analysis = ?", (analysis,))}


def analysis_parts(con, name):
    """The current version of an analysis as editable text: version, config (YAML), prompt, schema (JSON)."""
    row = con.execute("SELECT version, config, prompt, schema FROM current_analyses WHERE name = ?",
                      (name,)).fetchone()
    if not row:
        return None
    return {"version": row["version"],
            "config": yaml.safe_dump(json.loads(row["config"]), sort_keys=False, allow_unicode=True, width=120),
            "prompt": row["prompt"], "schema": json.dumps(json.loads(row["schema"]), ensure_ascii=False, indent=2)}


def annotations(con):
    return frame(con, "SELECT id, date, engine, text FROM annotations ORDER BY date DESC, id DESC")


def changes(con, limit=200, table=None):
    """The configuration change log, latest first: at, editor, table_name, key, old, new."""
    sql = "SELECT at, editor, table_name, key, old, new FROM config_changes"
    params = []
    if table:
        sql += " WHERE table_name = ?"
        params.append(table)
    return frame(con, sql + " ORDER BY id DESC LIMIT ?", [*params, limit])
