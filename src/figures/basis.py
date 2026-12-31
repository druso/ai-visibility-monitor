"""What every figure rests on: which answers count, and whose figures "us" are. Reads that take a connection and the
filters and return DataFrames, or the SQL of one.

The SQL returns one row per answer with the flags a figure needs; count() counts them (k of n per group) and adds the
95% Wilson interval (stats.py). Grouping (`by`) is any of the answer columns: engine, group_code, prompt_id, number,
week. Every function reads the window [start, end] (ISO dates, inclusive) of a Filters.

Base set: the answers that count (the view current_answers) of the provider, engines and prompt groups selected, from the
collections in the window that have ended: one under way is in no figure. "Answered" = has_answer 1. A prompt switched
off since keeps its answers.

What depends on whose figures "us" are (Filters.perspective) has one function here, and every reader asks it:
- is_ours(): is this brand us? - site_owner(): whose site is this source? - our_sites(): which linked domains are ours?
- branded_sql(): did this answer's question name us? - versions_naming_us(): which page versions name us?
A brand's kind and a site's type are the record's own: what they were when the answer or the page text was analysed
(docs/database.md, "Light analysis"). A brand is shown under its name and kind of today. And answers_citing() is the
base of every share of answers citing something."""
import json
from dataclasses import dataclass, field, replace

import pandas as pd

from common import urls
from figures import frame, stats
from storage import config_tables, health

US = "Our brands"                      # the row standing for all our brands as one
OUR_OTHER_BRANDS = "our_other_brands"  # under one brand, the owner of our other brands' sites (site_owner())
GROUPABLE = ("engine", "group_code", "prompt_id", "number", "week")


@dataclass(frozen=True)
class Filters:
    """The sidebar's filters. engines / groups None = all. The window is `weeks` ISO weeks ending with `end`'s week.
    perspective: whose figures "us" are: None = our brands as one (US), or one brand's name (with_perspective()):
    "us" is then that brand, the non-branded prompts are those not naming it, and share of voice sets it against the
    competitors only.

    branded: the answers to the prompts that name us (1), to those that don't (0) or both (None): lists and counts read
    both, a rate one or the other. prompts: prompt ids. brands, sites, pages, fields: only the answers that name one of
    these brands (US: any of ours), cite one of these sites (as cited) or pages (whichever address), and have what the analysis
    fields ask (figures/fields.py, conditions()). Different filters must all hold; of one filter's values, any."""
    provider: str
    end: str
    weeks: int = 4
    engines: tuple = None
    groups: tuple = None
    perspective: str = None
    branded: int = 0
    prompts: tuple = None
    brands: tuple = None
    sites: tuple = None
    pages: tuple = None
    fields: tuple = None
    window: stats.Window = field(init=False, compare=False)

    def __post_init__(self):
        object.__setattr__(self, "window", stats.window(self.end, self.weeks))

    def previous(self):
        """The same filters over the previous window."""
        prev = stats.previous(self.window)
        return replace(self, end=prev.end)


def _in(values):
    return ",".join("?" * len(values))


def every_prompt(f):
    """The same filters over the branded prompts and the others together."""
    return replace(f, branded=None)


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


def base_sql(f, answered=True, start=None):
    """(sql, params) selecting the base set's answers: answer_id, collection_id, due_at, collected_on, engine,
    has_answer, prompt columns (branded: its question names us, branded_sql()). answered
    False: also the searches Google showed no AI Overview for; start overrides the window's start (trends read earlier weeks)."""
    names_us, us_ = branded_sql(f)
    sql, params = _window_sql(
        f, "current_answers", "a.answer_id, a.collection_id, a.due_at, a.collected_on, a.engine, a.has_answer, "
                              f"a.prompt_id, {names_us} AS branded", start)
    sql += " AND a.ended_at IS NOT NULL" + (" AND a.has_answer = 1" if answered else "")
    if f.branded is not None:
        sql += f" AND {names_us} = ?"
        params += [*us_, f.branded]
    for condition, values in _conditions(f):
        sql += f" AND {condition}"
        params += values
    return sql, [*us_, *params]


def _conditions(f):
    """The filters on what an answer (a.answer_id) says, as [(SQL condition, params)]."""
    out = []
    if f.brands is not None:
        named = [b for b in f.brands if b != US]
        ours = list(config_tables.OWN_KINDS) if US in f.brands else []
        out.append(("EXISTS (SELECT 1 FROM mentions m JOIN brands mb ON mb.id = m.brand_id WHERE m.answer_id = a.answer_id "
                    f"AND (mb.name IN ({_in(named) or 'NULL'}) OR m.kind IN ({_in(ours) or 'NULL'})))", [*named, *ours]))
    cites = ("a.answer_id IN (SELECT fs.answer_id FROM sources fs JOIN pages fp ON fp.id = fs.page_id "
             "WHERE fs.role = 'cited' AND {})")
    if f.sites is not None:
        out.append((cites.format(f"fp.domain IN ({_in(f.sites) or 'NULL'})"), list(f.sites)))
    if f.pages is not None:
        out.append((cites.format("COALESCE(fp.alias_of, fp.id) IN (SELECT COALESCE(alias_of, id) FROM pages "
                                 f"WHERE id IN ({_in(f.pages) or 'NULL'}))"), [int(p) for p in f.pages]))
    out += [c.sql("a.answer_id", "answer") for c in f.fields or ()]
    return out


def questions_sql(f, start=None):
    """(sql, params) selecting every question asked in the window, whatever came back, collections under way included
    and whatever the filters on prompts naming us and on what an answer says: the columns of health.QUESTIONS and
    base_sql()'s prompt columns, but branded."""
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
    if f.prompts is not None:
        sql += f" AND p.id IN ({_in(f.prompts) or 'NULL'})"
        params += [int(p) for p in f.prompts]
    return sql, params


def answers(con, f, answered=True, start=None):
    """The base set as a DataFrame, with its ISO `week` (the Monday, as an ISO date)."""
    sql, params = base_sql(f, answered, start)
    df = frame(con, sql, params)
    df["week"] = [stats.week_start(d).isoformat() for d in df["collected_on"]] if len(df) else pd.Series(dtype=str)
    return df


def answers_citing(con, f, roles=("cited",)):
    """The base set's answers (answers()) with at least one source in one of these roles: what every share of answers
    citing something is out of."""
    sql, params = base_sql(f)
    citing = {r[0] for r in con.execute(f"SELECT DISTINCT answer_id FROM sources WHERE role IN ({_in(roles)}) "
                                        f"AND answer_id IN (SELECT answer_id FROM ({sql}) b)", [*roles, *params])}
    ans = answers(con, f)
    return ans[ans["answer_id"].isin(citing)]


def count(df, flag, by, n_col=None):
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
    sql, params = base_sql(every_prompt(f), answered=False)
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
    sql, params = base_sql(every_prompt(f), start=start)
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
    labels, kinds, types = config_tables.labels(con), config_tables.brand_kinds(con), config_tables.site_types(con)
    out = set()
    for d in set(domains):
        type_, brand = labels.get(urls.most_specific(d, labels), (None, None))
        if types.role(type_) == "official" and brand in kinds and is_ours(f, brand, kinds[brand]):
            out.add(d)
    return out


def without_a_site(con):
    """The perspectives from which no site is ours by today's labels: our brands without one, and US when none has."""
    types = config_tables.site_types(con)
    having = {brand for type_, brand in config_tables.labels(con).values() if types.role(type_) == "official"}
    ours = [p for p in perspective_options(con)[0] if p]
    none = [b for b in ours if b not in having]
    return none if set(ours) & having else [US, *none]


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
    """The pages the window's answers use in these roles, each once, under its main address:
    page_id, url, domain, domain_role, domain_brand, brand_kind, type_group, owner (with_owner()), as the main address's
    site was for the latest of these answers; and text_id, page_type: as the latest answer with a text read the page. A
    test holds the sites to source_details'."""
    sql, params = base_sql(f)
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


def sources_in(con, f, scope, value=None, role="cited"):
    """The sources in this role and scope (evidence.CITATION_SCOPES) of the window's answers, with
    the page each resolves to (`page_id`: an alias's target; url and domain stay as cited) and its owner
    (site_owner())."""
    sql, params = base_sql(f)
    src = frame(con, "SELECT d.source_id, d.answer_id, COALESCE(p.alias_of, p.id) AS page_id, d.url, d.domain, "
                     "d.owner, d.domain_brand, d.type_group, d.role, d.linked, d.rank, d.text_id "
                     "FROM source_details d JOIN pages p ON p.id = d.page_id "
                     f"WHERE d.role = ? AND d.answer_id IN (SELECT answer_id FROM ({sql}) b)", [role, *params])
    src["owner"] = site_owner(f, src["owner"], src["domain_brand"])
    if scope in ("ours", "competitor"):
        return src[src["owner"] == scope]
    if scope == "domain":
        return src[src["domain"] == value]
    if scope == "page":
        main = con.execute("SELECT COALESCE(alias_of, id) FROM pages WHERE id = ?", (int(value),)).fetchone()
        return src[src["page_id"] == (main[0] if main else None)]
    if scope == "supporting":
        return src[src["text_id"].isin(versions_naming_us(con, f, src["text_id"].dropna()))]
    raise ValueError(f"unknown citation scope {scope!r}")


def hits(con, f, start=None):
    """Tracked brands named in the base set's answered answers: answer_id, brand, kind, first_pos; plus
    one row per answer naming any of our brands, brand = US (first_pos: the first of ours). From a brand's perspective
    there are no US rows: that brand's rows get kind `us` (share of voice counts it and the competitors)."""
    sql, params = base_sql(f, start=start)
    df = frame(con, "SELECT m.answer_id, b.name AS brand, m.kind, m.first_pos FROM mentions m "
                    f"JOIN brands b ON b.id = m.brand_id WHERE m.answer_id IN (SELECT answer_id FROM ({sql}) b)",
               params)
    if f.perspective:
        return df.assign(kind=df["kind"].where(df["brand"] != f.perspective, "us"))
    ours = df[df["kind"].isin(config_tables.OWN_KINDS)]
    group = ours.groupby("answer_id", as_index=False)["first_pos"].min().assign(brand=US, kind="us")
    return pd.concat([df, group[df.columns]], ignore_index=True) if not group.empty else df
