"""The dashboard's metrics (the texts in dashboard/definitions.py): pure reads that take a
connection and the filters and return DataFrames. No Streamlit, so notebooks and the MCP server can use them.

The SQL returns one row per answer with the flags a metric needs; pandas counts them (k of n per group) and adds the
95% Wilson interval (dashboard/stats.py). Grouping (`by`) is any of the answer columns: engine, group_code,
prompt_id, number, week. Every function reads the window [start, end] (ISO dates, inclusive) of a Filters.

Base set: the answers that count (the view current_answers) of the provider, engines and prompt groups selected, from the
collections in the window that have ended: one under way is in no figure. "Answered" = has_answer 1. A prompt switched
off since keeps its answers.

What depends on whose figures "us" are (Filters.perspective) has one function here, and every reader asks it:
- is_ours(): is this brand us? - site_owner(): whose site is this source? - our_sites(): which linked domains are ours?
- branded_sql(): did this answer's question name us? - versions_naming_us(): which page versions name us?
A brand's kind and a site's type are the record's own: what they were when the answer or the page text was analysed
(docs/database.md, "Light analysis"). A brand is shown under its name and kind of today. And answers_citing() is the
base of every share of answers citing something."""
import inspect
import json
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import timedelta

import pandas as pd

import config
from common import urls
from dashboard import stats
from dashboard.queries import frame
from llm.triggers import trigger_brands
from storage import config_tables, health, marks

US = "Our brands"                      # the row standing for all our brands as one
OUR_OTHER_BRANDS = "our_other_brands"  # under one brand, the owner of our other brands' sites (site_owner())
GROUPABLE = ("engine", "group_code", "prompt_id", "number", "week")

# Registered metric functions (key -> function): dashboard/definitions.py must define each key (a test checks).
METRICS = {}


def metric(key):
    def register(fn):
        METRICS[key] = fn
        fn.key = key
        return fn
    return register


# Share metrics count units that occur several times per answer (a brand among the brands of an answer, a site among
# its cited sites): a binomial interval and the change test would treat them as independent, so these get neither
# (lo, hi None; no change arrow). Methodology: definitions.TERMS["wilson"].
NO_INTERVAL = {"share_of_voice", "citation_share"}


def _no_interval(df):
    return df.assign(lo=None, hi=None)


@dataclass(frozen=True)
class Filters:
    """The sidebar's filters. engines / groups None = all. The window is `weeks` ISO weeks ending with `end`'s week.
    perspective: whose figures "us" are: None = our brands as one (US), or one brand's name (with_perspective()):
    "us" is then that brand, the non-branded prompts are those not naming it, and share of voice sets it against the
    competitors only."""
    provider: str
    end: str
    weeks: int = 4
    engines: tuple = None
    groups: tuple = None
    perspective: str = None
    window: stats.Window = field(init=False, compare=False)

    def __post_init__(self):
        object.__setattr__(self, "window", stats.window(self.end, self.weeks))

    def previous(self):
        """The same filters over the previous window."""
        prev = stats.previous(self.window)
        return replace(self, end=prev.end)


def _in(values):
    return ",".join("?" * len(values))


def us(f):
    """The label of "us" in these filters' figures: US (our brands as one) or the perspective brand's name."""
    return f.perspective or US


def with_perspective(con, f, brand=None):
    """The filters seen from one of our brands (None = our brands as one): the prompts naming that brand become its
    branded prompts (branded_sql())."""
    if brand and brand not in config_tables.brand_names(con):
        raise ValueError(f"no brand named {brand!r}")
    return replace(f, perspective=brand or None)


def perspective_options(con):
    """(options, default) for the perspective selector: None (our brands as one) and our brands, `own` before
    `own_property`, by name; the instance's default perspective (config_tables.default_perspective(), which raises
    ConfigError for a bad setting) first. default is that brand, or None."""
    own = sorted((b for b in config_tables.brands(con) if b["kind"] in config_tables.OWN_KINDS),
                 key=lambda b: (b["kind"] != "own", b["name"]))
    default = config_tables.default_perspective(con)
    options = [None, *(b["name"] for b in own)]
    if default:
        options.remove(default)
        options.insert(0, default)
    return options, default


def branded_sql(f, answer="a.answer_id"):
    """(SQL expression, params): 1 when the question of an answer (its id) named us when it was asked, else 0. A prompt
    shown without an answer: config_tables.prompts_naming()."""
    us_, params = ("q.brand_id = (SELECT id FROM brands WHERE name = ?)", [f.perspective]) if f.perspective else \
        (f"q.kind IN ({_in(config_tables.OWN_KINDS)})", list(config_tables.OWN_KINDS))
    return f"CASE WHEN EXISTS (SELECT 1 FROM question_brands q WHERE q.answer_id = {answer} AND {us_}) " \
           "THEN 1 ELSE 0 END", params


def base_sql(f, branded=None, answered=True, start=None):
    """(sql, params) selecting the base set's answers: answer_id, collection_id, due_at, collected_on, engine,
    has_answer, prompt columns (branded: its question names us, branded_sql()). branded: 0, 1 or None (both); answered
    False: also the searches Google showed no AI Overview for; start overrides the window's start (trends read earlier weeks)."""
    names_us, us_ = branded_sql(f)
    sql, params = _window_sql(
        f, "current_answers", "a.answer_id, a.collection_id, a.due_at, a.collected_on, a.engine, a.has_answer, "
                              f"a.prompt_id, {names_us} AS branded", start)
    sql += " AND a.ended_at IS NOT NULL" + (" AND a.has_answer = 1" if answered else "")
    if branded is not None:
        sql += f" AND {names_us} = ?"
        params += [*us_, branded]
    return sql, [*us_, *params]


def questions_sql(f, start=None):
    """(sql, params) selecting every question asked in the window, whatever came back, collections under way included:
    the columns of health.QUESTIONS and base_sql()'s prompt columns, but branded."""
    return _window_sql(f, f"({health.QUESTIONS})", "a.*", start)


def _window_sql(f, table, columns, start):
    sql = (f"SELECT {columns}, p.number, p.group_code FROM {table} a JOIN prompts p ON p.id = a.prompt_id "
           "WHERE a.provider = ? AND a.collected_on >= ? AND a.collected_on <= ?")
    params = [f.provider, start or f.window.start, f.window.end]
    if f.engines is not None:
        sql += f" AND a.engine IN ({_in(f.engines) or 'NULL'})"
        params += list(f.engines)
    if f.groups is not None:
        sql += f" AND p.group_code IN ({_in(f.groups) or 'NULL'})"
        params += list(f.groups)
    return sql, params


def answers(con, f, branded=0, answered=True, start=None):
    """The base set as a DataFrame, with its ISO `week` (the Monday, as an ISO date)."""
    sql, params = base_sql(f, branded, answered, start)
    df = frame(con, sql, params)
    df["week"] = [stats.week_start(d).isoformat() for d in df["collected_on"]] if len(df) else pd.Series(dtype=str)
    return df


def answers_citing(con, f, roles=("cited",)):
    """The base set's answers (answers()) with at least one source in one of these roles: what every share of answers
    citing something is out of."""
    sql, params = base_sql(f, 0)
    citing = {r[0] for r in con.execute(f"SELECT DISTINCT answer_id FROM sources WHERE role IN ({_in(roles)}) "
                                        f"AND answer_id IN (SELECT answer_id FROM ({sql}) b)", [*roles, *params])}
    ans = answers(con, f)
    return ans[ans["answer_id"].isin(citing)]


def _count(df, flag, by, n_col=None):
    """k = rows with flag true (or the sum of a count column), n = rows (or the sum of n_col), per group of `by`."""
    by = list(by)
    if df.empty:
        return pd.DataFrame(columns=[*by, "k", "n", "rate", "lo", "hi"])
    g = df.assign(_k=df[flag].astype(int), _n=df[n_col].astype(int) if n_col else 1)
    out = (g.groupby(by)[["_k", "_n"]].sum() if by else g[["_k", "_n"]].sum().to_frame().T)
    out = out.rename(columns={"_k": "k", "_n": "n"}).reset_index(drop=not by)
    return stats.add_wilson(out)


def light_versions(con, f):
    """How many versions of the light analysis the window's answers, their citations and the page texts these were read
    with have (docs/database.md, "Light analysis"): with more than one, brands, labels or rules changed in between."""
    sql, params = base_sql(f, None, answered=False)
    return con.execute(
        f"WITH b AS (SELECT answer_id FROM ({sql}) x), cited AS (SELECT DISTINCT l.light_version, l.text_id FROM b "
        "JOIN sources s ON s.answer_id = b.answer_id JOIN source_light l ON l.source_id = s.id WHERE s.role = 'cited') "
        "SELECT COUNT(*) FROM (SELECT l.light_version FROM b JOIN answer_light l ON l.answer_id = b.answer_id "
        "UNION SELECT light_version FROM cited "
        "UNION SELECT t.light_version FROM cited JOIN text_light t ON t.text_id = cited.text_id) v",
        params).fetchone()[0]


# ---- Brands in answers and pages -----------------------------------------------------------------------------------

def false_match_source(con):
    """(analysis, its false_match_field) of the main analysis (config_tables.main_analysis), or None: only the main
    analysis's flags are alerts, so a second analysis of the same items doubles none."""
    name = config_tables.main_analysis(con)
    row = con.execute("SELECT config FROM current_analyses WHERE name = ?", (name,)).fetchone()
    fm = json.loads(row[0]).get("false_match_field") if row else None
    return (name, fm) if fm else None


def flagged_false_matches(con, f, start=None):
    """{(answer id, brand name)}: brands the main analysis listed in its false_match_field for an answer of the
    base set, one that no longer needs the analysis too: the alerts to review on Data quality."""
    source = false_match_source(con)
    if not source:
        return set()
    sql, params = base_sql(f, None, start=start)
    rows = con.execute(
        "SELECT o.answer_id, af.value FROM mark_outputs o JOIN analysis_fields af ON af.output_id = o.output_id "
        f"WHERE o.analysis = ? AND af.record = ? AND o.answer_id IN (SELECT answer_id FROM ({sql}) b)",
        [*source, *params]).fetchall()
    renamed = config_tables.renamed_brands(con)
    return {(r[0], renamed.get(r[1], r[1])) for r in rows}


def page_mentions(con, text_ids):
    """Tracked brands named in these page versions: text_id, brand, kind, first_pos (ordered by version, then
    position)."""
    vids = sorted({int(v) for v in text_ids})
    if not vids:
        return pd.DataFrame(columns=["text_id", "brand", "kind", "first_pos"])
    return frame(con, "SELECT m.text_id, b.name AS brand, m.kind, m.first_pos FROM page_mentions m JOIN brands b "
                      f"ON b.id = m.brand_id WHERE m.text_id IN ({_in(vids)}) ORDER BY m.text_id, m.first_pos", vids)


def is_ours(f, brand, kind):
    """Whether a brand (name, kind; Series or values) is "us" in these filters: one of our brands, or the
    perspective's brand."""
    if f.perspective:
        return brand == f.perspective
    return kind.isin(config_tables.OWN_KINDS) if isinstance(kind, pd.Series) else kind in config_tables.OWN_KINDS


def site_owner(f, owner, brand):
    """Whose site a source is (its `owner` and `domain_brand` in source_details; Series or values): ours, competitor
    or third_party. Under a brand, an official site is ours when it is that brand's, whatever its kind was then (as
    is_ours()), and OUR_OTHER_BRANDS when it was another brand of ours."""
    if not f.perspective:
        return owner
    if not isinstance(owner, pd.Series):
        return site_owner(f, pd.Series([owner], dtype=object), pd.Series([brand], dtype=object)).iloc[0]
    official, us_ = owner != "third_party", brand == f.perspective     # the rule of the view: only an official site
    return owner.mask(official & us_, "ours").mask((owner == "ours") & ~us_, OUR_OTHER_BRANDS)


def our_sites(con, f, domains):
    """Which of these domains, only linked to, are our own sites: by today's labels, the most specific one of each
    (common.urls.most_specific()), a type of the role official and a brand that is us. A site an answer has is what it
    was then (source_details, answer_sites)."""
    labels, kinds = config_tables.labels(con), config_tables.brand_kinds(con)
    out = set()
    for d in set(domains):
        type_, brand = labels.get(urls.most_specific(d, labels), (None, None))
        if config.role(type_) == "official" and brand in kinds and is_ours(f, brand, kinds[brand]):
            out.add(d)
    return out


# What an answer says of a site (alias w, of answer_sites), in source_details' words but for the owner.
SITE = "w.site_role AS domain_role, b.name AS domain_brand, w.brand_kind, COALESCE(g.type_group, 'other') AS type_group"
SITE_NAMES = "LEFT JOIN brands b ON b.id = w.brand_id LEFT JOIN domain_types g ON g.type = w.site_type"


def with_owner(f, sites):
    """Rows of SITE with their `owner`: the view's rule, then site_owner()'s."""
    owner = ["third_party" if role != "official" or not isinstance(kind, str) else
             "ours" if kind in config_tables.OWN_KINDS else kind
             for role, kind in zip(sites["domain_role"], sites["brand_kind"])]
    return sites.assign(owner=site_owner(f, pd.Series(owner, index=sites.index, dtype=object), sites["domain_brand"]))


def page_sites(con, f, roles=("cited",)):
    """The pages the window's answered non-branded answers use in these roles, each once, under its main address:
    page_id, url, domain, domain_role, domain_brand, brand_kind, type_group, owner (with_owner()), as the main address's
    site was for the latest of these answers; and text_id, page_type: as the latest answer with a text read the page. A
    test holds the sites to source_details'."""
    sql, params = base_sql(f, 0)
    df = frame(con, f"SELECT t.id AS page_id, t.url, t.domain, {SITE}, l.text_id, l.page_type FROM ({sql}) a "
                    "JOIN sources s ON s.answer_id = a.answer_id JOIN pages p ON p.id = s.page_id "
                    "JOIN pages t ON t.id = COALESCE(p.alias_of, p.id) JOIN source_light l ON l.source_id = s.id "
                    f"LEFT JOIN answer_sites w ON w.answer_id = s.answer_id AND w.domain = t.domain {SITE_NAMES} "
                    f"WHERE s.role IN ({_in(roles)}) ORDER BY t.id, a.due_at DESC, a.answer_id DESC, s.id",
               [*params, *roles])
    read = df[df["text_id"].notna()].drop_duplicates("page_id").set_index("page_id")
    df = with_owner(f, df.drop_duplicates("page_id").reset_index(drop=True))
    df["text_id"] = df["page_id"].map(read["text_id"]).astype("Int64")
    df["page_type"] = df["page_id"].map(read["page_type"]).fillna(df["page_type"])
    return df


# The page texts the citations of these answers (the SQL of base_sql()) were read with.
CITED_TEXTS = ("SELECT DISTINCT l.text_id FROM sources s JOIN source_light l ON l.source_id = s.id "
               "WHERE s.role = 'cited' AND l.text_id IS NOT NULL AND s.answer_id IN (SELECT answer_id FROM ({answers}) b)")


def versions_naming_us(con, f, text_ids):
    """The page versions, of these, whose tracked brands include us (the perspective's brand, or any of ours)."""
    pm = page_mentions(con, text_ids)
    return set(pm.loc[is_ours(f, pm["brand"], pm["kind"]), "text_id"]) if len(pm) else set()


def hits(con, f, branded=0, start=None):
    """Tracked brands named in the base set's answered answers: answer_id, brand, kind, first_pos; plus
    one row per answer naming any of our brands, brand = US (first_pos: the first of ours). From a brand's perspective
    there are no US rows: that brand's rows get kind `us` (share of voice counts it and the competitors)."""
    sql, params = base_sql(f, branded, start=start)
    df = frame(con, "SELECT m.answer_id, b.name AS brand, m.kind, m.first_pos FROM mentions m "
                    f"JOIN brands b ON b.id = m.brand_id WHERE m.answer_id IN (SELECT answer_id FROM ({sql}) b)",
               params)
    if f.perspective:
        return df.assign(kind=df["kind"].where(df["brand"] != f.perspective, "us"))
    ours = df[df["kind"].isin(config_tables.OWN_KINDS)]
    group = ours.groupby("answer_id", as_index=False)["first_pos"].min().assign(brand=US, kind="us")
    return pd.concat([df, group[df.columns]], ignore_index=True) if not group.empty else df


def _brand_flags(ans, h, brands, flag):
    """One row per answer × brand with the flag (named / first) for each brand in `brands`."""
    rows = []
    for b in brands:
        hb = h[h["brand"] == b]
        hit = set(hb["answer_id"]) if flag == "named" else set(hb.loc[hb["first_pos"] == 1, "answer_id"])
        rows.append(ans.assign(brand=b, flag=ans["answer_id"].isin(hit)))
    return pd.concat(rows, ignore_index=True) if rows else ans.assign(brand=None, flag=False).iloc[0:0]


def _brands(h, brands, label=US):
    if brands is not None:
        return list(brands)
    named = h.groupby("brand")["answer_id"].nunique().sort_values(ascending=False)
    return [label] + [b for b in named.index if b != label]


# ---- The metrics ---------------------------------------------------------------------------------------------------

@metric("ai_answer_rate")
def ai_answer_rate(con, f, by=()):
    """Replies that hold an answer, of all those read: the rest are searches Google showed no AI Overview for. Failed
    and unreadable replies are left out. Every prompt, branded included."""
    ans = answers(con, f, branded=None, answered=False)
    return _count(ans.assign(flag=ans["has_answer"] == 1), "flag", by)


@metric("visibility")
def visibility(con, f, by=(), brands=None):
    """Per brand (US = all ours): answered non-branded answers naming it of the answered."""
    ans, h = answers(con, f), hits(con, f)
    return _count(_brand_flags(ans, h, _brands(h, brands, us(f)), "named"), "flag", ["brand", *by])


@metric("first_mention")
def first_mention(con, f, by=(), brands=None):
    """Per brand: answered non-branded answers whose first tracked brand named is it, of the answered."""
    ans, h = answers(con, f), hits(con, f)
    return _count(_brand_flags(ans, h, _brands(h, brands, us(f)), "first"), "flag", ["brand", *by])


def _our_other_brands(con, f):
    """From a brand's perspective, our brands other than it."""
    return {b["name"] for b in config_tables.brands(con) if b["kind"] in config_tables.OWN_KINDS
            and b["name"] != f.perspective}


@metric("share_of_voice")
def share_of_voice(con, f, by=(), brands=None):
    """Per brand: answers naming it ÷ (answers naming us, as one brand, + Σ over competitors of answers naming each),
    over answered non-branded answers. From a brand's perspective our other brands are not among the units, so they
    get no row (they would read above 100%), unless they were a competitor then."""
    ans, h = answers(con, f), hits(con, f)
    by = list(by)
    h = h.merge(ans[["answer_id", *by]], on="answer_id")
    units = h[h["kind"].isin(("us", "competitor"))]
    if f.perspective:
        h = units
        left_out = _our_other_brands(con, f) - set(units["brand"])
        brands = None if brands is None else [b for b in brands if b not in left_out]
    named = h.groupby(["brand", *by]).size().rename("k").reset_index()
    if brands is not None or by and len(named):   # those asked for, or named at all, in every group: 0 if not named
        groups = ans[by].drop_duplicates() if by else pd.DataFrame(index=[0])
        full = pd.DataFrame({"brand": list(named["brand"].unique() if brands is None else brands)})
        full = full.merge(groups, how="cross")
        named = full.merge(named, on=["brand", *by], how="left").fillna({"k": 0})
        named["k"] = named["k"].astype(int)
    if by:
        named = named.merge(units.groupby(by).size().rename("n").reset_index(), on=by, how="left")
        named["n"] = named["n"].fillna(0).astype(int)
    else:
        named["n"] = len(units)
    out = stats.add_wilson(named[["brand", *by, "k", "n"]]) if len(named) else \
        pd.DataFrame(columns=["brand", *by, "k", "n", "rate", "lo", "hi"])
    return _no_interval(out).sort_values("k", ascending=False, ignore_index=True)


def analysis_about(con, analysis):
    """The brands an analysis is about (its trigger brands); [] = any (`trigger: always`)."""
    row = con.execute("SELECT config FROM current_analyses WHERE name = ?", (analysis,)).fetchone()
    return trigger_brands(json.loads(row[0])["trigger"]) if row else []


def analysis_applies(con, f, analysis):
    """Whether an analysis's figures can be read under these filters: no perspective, an analysis about any brand,
    or a perspective it is about. Under another brand, the non-branded prompts would include those naming the
    analysis's brand (where it is the key recommendation by construction), so its figures would mean nothing."""
    about = analysis_about(con, analysis)
    return not f.perspective or not about or f.perspective in about


def report(con, analysis):
    """An analysis's report settings (`report.<analysis>`), or None (also when unusable: config_tables.report_problems)."""
    return config_tables.checked_setting(con, f"report.{analysis}")


def _in_figures(con, f, analysis, branded, where="", params=()):
    """The base set's answers that need the analysis and have an output, those that meet `where` on it (alias o)."""
    sql, base = base_sql(f, branded)
    return {r[0] for r in con.execute(
        f"SELECT o.answer_id FROM current_outputs o WHERE o.analysis = ? {where} "
        f"AND o.answer_id IN (SELECT answer_id FROM ({sql}) b)", [analysis, *params, *base])}


@metric("headline_rate")
def headline_rate(con, f, analysis, by=(), branded=0):
    """Analysed answers with the headline value (report setting `headline`: field, value) of the analysed answers;
    non-branded by default (the brand description block passes branded=1)."""
    head = (report(con, analysis) or {}).get("headline")
    if not head:
        raise ValueError(f"no headline in the report settings of {analysis}")
    ans = answers(con, f, branded=branded)
    hit = _in_figures(con, f, analysis, branded,
                      "AND EXISTS (SELECT 1 FROM analysis_fields af WHERE af.output_id = o.output_id AND af.record = '' "
                      "AND af.field = ? AND af.value = ?)", (head["field"], str(head["value"])))
    a = ans[ans["answer_id"].isin(_in_figures(con, f, analysis, branded))]
    return _count(a.assign(flag=a["answer_id"].isin(hit)), "flag", by)


STATES = ("done", "under way", "due", "failed", "waiting for OK", "declined")   # of a mark still needed (mark_states)


def mark_counts(con, analysis, item_type, items, params):
    """How far an analysis is on the items a SELECT of their ids gives: {'needed': those that need it, 'analysed': of
    them those with an output that counts, 'states': {state of the version each wants (STATES, those met): how many},
    'declined_on': {day: how many were declined then}, 'other_version': outputs that count and are of another version,
    'out_of_step': outputs that count and were made from what the record no longer says}."""
    column = marks.COLUMN[item_type]
    wanted = {r[0] for r in con.execute(items, params)}   # not a subquery: Postgres compares each mark with each
    rows = [r for r in con.execute(f"SELECT {column} AS item, state, output_id, other_version, out_of_step, "
                                   f"declined_at FROM mark_states WHERE needed = 1 AND analysis = ? AND {column} IS NOT NULL",
                                   (analysis,)) if r["item"] in wanted]
    states = Counter(r["state"] for r in rows)
    return {"needed": len(rows), "analysed": sum(r["output_id"] is not None for r in rows),
            "states": {s: states[s] for s in STATES if s in states},
            "declined_on": dict(sorted(Counter(r["declined_at"][:10] for r in rows if r["state"] == "declined").items())),
            **{k: sum(r[k] or 0 for r in rows) for k in ("other_version", "out_of_step")}}


def coverage(con, f, analysis, branded=0):
    """How far the analysis is on the base set: {'answers': its answered answers, and mark_counts() of them}."""
    sql, params = base_sql(f, branded)
    return {"answers": con.execute(f"SELECT COUNT(*) FROM ({sql}) b", params).fetchone()[0],
            **mark_counts(con, analysis, "answer", f"SELECT answer_id FROM ({sql}) b", params)}


def _facts(con, f, ans):
    """These answers of the base set with n_cited_domains (sites cited, each once per answer) and cited_ours (of them,
    our own sites)."""
    sql, params = base_sql(f, 0)
    src = frame(con, "SELECT DISTINCT d.answer_id, d.domain, d.owner, d.domain_brand FROM source_details d "
                     f"WHERE d.role = 'cited' AND d.answer_id IN (SELECT answer_id FROM ({sql}) b)", params)
    src = src.drop_duplicates(["answer_id", "domain"])
    per = src.assign(ours=site_owner(f, src["owner"], src["domain_brand"]) == "ours") \
        .groupby("answer_id").agg(n_cited_domains=("domain", "size"), cited_ours=("ours", "sum"))
    ans = ans.merge(per, left_on="answer_id", right_index=True, how="left")
    return ans.fillna({"n_cited_domains": 0, "cited_ours": 0}).astype({"n_cited_domains": int, "cited_ours": int})


@metric("domain_citation_rate")
def domain_citation_rate(con, f, by=()):
    """Answered non-branded answers citing one of our sites (from a perspective: that brand's), of those citing any
    site."""
    df = _facts(con, f, answers_citing(con, f))
    return _count(df.assign(flag=df["cited_ours"] > 0), "flag", by)


@metric("citation_share")
def citation_share(con, f, by=()):
    """Σ our cited sites ÷ Σ cited sites (a site counts once per answer), over answered non-branded answers. No
    interval (NO_INTERVAL)."""
    df = _facts(con, f, answers(con, f))
    return _no_interval(_count(df, "cited_ours", by, n_col="n_cited_domains"))


@metric("brand_supporting_citation_rate")
def brand_supporting_citation_rate(con, f, by=()):
    """Answered non-branded answers citing a page whose text, the one read for that answer, names us (one of our brands;
    from a perspective, that brand), of those citing any page."""
    sql, params = base_sql(f, 0)
    src = frame(con, "SELECT DISTINCT s.answer_id, l.text_id FROM sources s JOIN source_light l ON l.source_id = s.id "
                     f"WHERE s.role = 'cited' AND s.answer_id IN (SELECT answer_id FROM ({sql}) b)", params)
    naming = versions_naming_us(con, f, src["text_id"].dropna())
    df = answers_citing(con, f)
    df = df.assign(supports=df["answer_id"].isin(src.loc[src["text_id"].isin(naming), "answer_id"]))
    return _count(df, "supports", by)


# ---- Windows compared, trends, annotations -------------------------------------------------------------------------

def compare(fn, con, f, key_cols=(), **kw):
    """A metric over the window and the previous one, side by side: the window's columns, prev_k, prev_n, prev_rate,
    and `change` ('up' / 'down' / None: the z-test, both n >= 30; always None for NO_INTERVAL) and `small` (n < 30).
    Per brand (key_cols with brand, no brands given): every brand named in either window, 0 where not named."""
    cur, prev = fn(con, f, **kw), fn(con, f.previous(), **kw)
    keys = list(key_cols)
    if "brand" in keys and kw.get("brands") is None and "brands" in inspect.signature(fn).parameters:
        only_prev = [b for b in prev["brand"].unique() if b not in set(cur["brand"])]
        only_cur = [b for b in cur["brand"].unique() if b not in set(prev["brand"])]
        if only_prev:
            cur = pd.concat([cur, fn(con, f, **{**kw, "brands": only_prev})], ignore_index=True)
        if only_cur:
            prev = pd.concat([prev, fn(con, f.previous(), **{**kw, "brands": only_cur})], ignore_index=True)
    if keys:
        prev = prev[[*keys, "k", "n", "rate"]].rename(columns={"k": "prev_k", "n": "prev_n", "rate": "prev_rate"})
        out = cur.merge(prev, on=keys, how="left").fillna({"prev_k": 0, "prev_n": 0})
        out[["prev_k", "prev_n"]] = out[["prev_k", "prev_n"]].astype(int)
    else:
        out = cur.copy()
        p = prev.iloc[0] if len(prev) else None
        out["prev_k"], out["prev_n"] = (int(p["k"]), int(p["n"])) if p is not None else (0, 0)
        out["prev_rate"] = p["rate"] if p is not None else None
    out["change"] = [None if getattr(fn, "key", None) in NO_INTERVAL else
                     stats.change(stats.rate(k, n), stats.rate(pk, pn) if pn else None)
                     for k, n, pk, pn in zip(out["k"], out["n"], out["prev_k"], out["prev_n"])]
    out["small"] = out["n"] < stats.MIN_N
    return out


def setup_changes(con, f, key, analysis=None):
    """What we changed ourselves between the two windows compare() reads for metric `key` (`analysis`: headline_rate's):
    {'collections': how many count, 'prompts': [{number, collections}], 'engines': [{engine, collections}]}, the prompts
    and engines in some of those collections but not in all, or None: all were in every one, or a window has none to
    compare.

    A collection counts when it has ended and at least one reply was read in the metric's base set: every prompt for
    ai_answer_rate, else the non-branded ones (those that don't name us today: a question may have no answer); for
    headline_rate only prompts the analysis was on for by the collection's date. In a collection, a prompt was asked
    whatever came back; an engine needs one reply that was read. The sentence: definitions.setup_text()."""
    sql, params = questions_sql(f, start=f.previous().window.start)
    sql = ("SELECT b.collection_id, b.collected_on, b.prompt_id, b.number, b.engine, b.answer_id "
           f"FROM ({sql}) b WHERE b.ended_at IS NOT NULL")
    asked = frame(con, sql, params)
    if key == "headline_rate":
        on = config_tables.switched_on_since(con, analysis)
        asked = asked[[p in on and (on[p] or "") <= d for p, d in zip(asked["prompt_id"], asked["collected_on"])]]
    if key != "ai_answer_rate":
        asked = asked[~asked["prompt_id"].isin(config_tables.prompts_naming(con, f.perspective))]
    back = asked[asked["answer_id"].notna()]
    dates = back.groupby("collection_id")["collected_on"].first()
    current = {d >= f.window.start for d in dates}
    if current != {True, False}:   # a window without a counted collection: nothing is compared
        return None
    n = len(dates)

    def partly(df, col):
        times = df.groupby(col)["collection_id"].nunique()
        return {k: int(c) for k, c in times.items() if c < n}
    prompts, engines = partly(asked[asked["collection_id"].isin(dates.index)], "number"), partly(back, "engine")
    if not prompts and not engines:
        return None
    return {"collections": n, "prompts": [{"number": int(k), "collections": c} for k, c in prompts.items()],
            "engines": [{"engine": e, "collections": c} for e, c in engines.items()]}


def trend(fn, con, f, since=None, **kw):
    """A metric per ISO week from `since` (default: the first week with data) to the window's end, rolled over the
    window's length (each week = the sum of k and n of it and the weeks before it, `f.weeks` in all), with Wilson
    intervals. Weeks without data count as zero; a metric by brand (or another key) with no rows at all gives no
    rows."""
    start = since or con.execute("SELECT MIN(due_at) FROM collections WHERE provider = ? AND ended_at IS NOT NULL",
                                 (f.provider,)).fetchone()[0]
    if start is None:
        return pd.DataFrame(columns=["week", "k", "n", "rate", "lo", "hi"])
    wide = replace(f, weeks=max(1, (stats.week_start(f.window.end) - stats.week_start(start)).days // 7 + 1))
    weekly = fn(con, wide, by=("week",), **kw)
    keys = [c for c in weekly.columns if c not in ("week", "k", "n", "rate", "lo", "hi")]
    weeks = [stats.week_start(wide.window.start).isoformat()]
    while weeks[-1] < stats.week_start(wide.window.end).isoformat():
        weeks.append((stats.week_start(weeks[-1]) + timedelta(days=7)).isoformat())
    out = []
    for key, g in (weekly.groupby(keys) if keys else [((), weekly)]):
        g = g.set_index("week")[["k", "n"]].reindex(weeks, fill_value=0)   # not the text columns: they hold no 0
        rolled = g.astype(int).rolling(f.weeks, min_periods=1).sum().astype(int)
        rolled = rolled.reset_index().rename(columns={"index": "week"})
        for c, v in zip(keys, key if isinstance(key, tuple) else (key,)):
            rolled[c] = v
        out.append(rolled)
    if not out:   # keyed by brand, domain…, and nothing in any week (no answers yet)
        return pd.DataFrame(columns=[*keys, "week", "k", "n", "rate", "lo", "hi"])
    out = stats.add_wilson(pd.concat(out, ignore_index=True)[[*keys, "week", "k", "n"]])
    return _no_interval(out) if getattr(fn, "key", None) in NO_INTERVAL else out


def top_competitors(con, f, n=5):
    """The n competitors with the highest visibility in the window."""
    v = visibility(con, f)
    kinds = config_tables.brand_kinds(con)
    v = v[v["brand"].map(kinds) == "competitor"].sort_values(["k", "brand"], ascending=[False, True])
    return v["brand"].head(n).tolist()


def annotations(con, start=None, end=None):
    """Notes for trend charts: the annotations table (kind `note`) and each analysis version's creation (kind
    `analysis`): date, engine (None = all), text, kind."""
    notes = frame(con, "SELECT date, engine, text, 'note' AS kind FROM annotations")
    versions = frame(con, "SELECT created_at, name, version FROM analyses")
    versions = pd.DataFrame({"date": versions["created_at"].str[:10], "engine": None,
                             "text": "analysis " + versions["name"] + " version " + versions["version"],
                             "kind": "analysis"})
    out = pd.concat([notes, versions], ignore_index=True)
    if start:
        out = out[out["date"] >= start]
    if end:
        out = out[out["date"] <= end]
    return out.sort_values("date", ignore_index=True)


def latest_week(con, provider):
    """The date of a provider's last ended collection (the default window end), or None."""
    last = con.execute("SELECT MAX(due_at) FROM collections WHERE provider = ? AND ended_at IS NOT NULL",
                       (provider,)).fetchone()[0]
    return last and last[:10]
