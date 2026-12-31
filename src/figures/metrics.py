"""The metrics (METRICS; their texts are in definitions.py), over the base set of basis.py: each takes a connection,
the filters and what to group by, and returns k, n, rate and its interval. windows.py compares and rolls them."""
import json
import operator
from dataclasses import replace

import pandas as pd

from figures import basis, fields, frame, seo, splits, stats
from llm.triggers import trigger_brands
from storage import config_tables, marks

# Registered metric functions (key -> function): figures/definitions.py must define each key (a test checks).
METRICS = {}
OPERATIONS = {"=": operator.eq, ">=": operator.ge, "<=": operator.le, ">": operator.gt, "<": operator.lt}


def metric(key, unit=None, every_reply=False):
    """Registers a metric. unit: (column, parameter), when it has a row per brand, site or page: the column that names it
    and the parameter that takes those wanted. every_reply: it counts replies without an answer too, so nothing about what
    an answer says can narrow or split it."""
    def register(fn):
        METRICS[key] = fn
        fn.key, fn.unit, fn.every_reply = key, unit, every_reply
        return fn
    return register


# Share metrics count units that occur several times per answer (a brand among the brands of an answer, a site among
# its cited sites): a binomial interval and the change test would treat them as independent, so these get neither
# (lo, hi None; no change arrow). Why: definitions.TERMS["wilson"].
NO_INTERVAL = {"share_of_voice", "citation_share"}
# Those that count our own sites: 0% for a brand of ours without one (basis.without_a_site()).
OF_OUR_SITES = {"domain_citation_rate", "citation_share", "organic_top_rate", "cited_when_ranking", "cited_when_not_ranking"}


def no_interval(df):
    return df.assign(lo=None, hi=None)


def meets(ans, h, brand, condition):
    """Whether each of these answers names a brand (`named`), or names it before any other (`first`). h: basis.hits()."""
    hb = h[h["brand"] == brand]
    return ans["answer_id"].isin(hb["answer_id"] if condition == "named" else hb.loc[hb["first_pos"] == 1, "answer_id"])


def _brand_flags(ans, h, brands, flag):
    """One row per answer × brand with the flag (named / first) for each brand in `brands`."""
    rows = [ans.assign(brand=b, flag=meets(ans, h, b, flag)) for b in brands]
    return pd.concat(rows, ignore_index=True) if rows else ans.assign(brand=None, flag=False).iloc[0:0]


def _brands(h, brands, label=basis.US):
    if brands is not None:
        return list(brands)
    named = h.groupby("brand")["answer_id"].nunique().sort_values(ascending=False)
    return [label] + [b for b in named.index if b != label]


# ---- The metrics ---------------------------------------------------------------------------------------------------

BRAND = ("brand", "brands")


@metric("ai_answer_rate", every_reply=True)
def ai_answer_rate(con, f, by=()):
    """Replies that hold an answer, of all those read: the rest are searches Google showed no AI Overview for. Failed
    and unreadable replies are left out. Every prompt, branded included."""
    ans = basis.answers(con, basis.every_prompt(f), answered=False)
    return basis.count(ans.assign(flag=ans["has_answer"] == 1), "flag", by)


@metric("visibility", BRAND)
def visibility(con, f, by=(), brands=None):
    """Per brand (US = all ours): answered non-branded answers naming it of the answered."""
    ans, h = splits.items(con, f, by), basis.hits(con, f)
    return basis.count(_brand_flags(ans, h, _brands(h, brands, basis.us(f)), "named"), "flag", ["brand", *by])


@metric("first_mention", BRAND)
def first_mention(con, f, by=(), brands=None):
    """Per brand: answered non-branded answers whose first tracked brand named is it, of the answered."""
    ans, h = splits.items(con, f, by), basis.hits(con, f)
    return basis.count(_brand_flags(ans, h, _brands(h, brands, basis.us(f)), "first"), "flag", ["brand", *by])


def _our_other_brands(con, f):
    """From a brand's perspective, our brands other than it."""
    return {b["name"] for b in config_tables.brands(con) if b["kind"] in config_tables.OWN_KINDS
            and b["name"] != f.perspective}


@metric("visibility_all_searches", BRAND, every_reply=True)
def visibility_all_searches(con, f, by=(), brands=None):
    """Per brand: answered non-branded answers naming it of all replies read, those without an AI answer included."""
    ans, h = basis.answers(con, f, answered=False), basis.hits(con, f)
    return basis.count(_brand_flags(ans, h, _brands(h, brands, basis.us(f)), "named"), "flag", ["brand", *by])


@metric("share_of_voice", BRAND)
def share_of_voice(con, f, by=(), brands=None):
    """Per brand: answers naming it ÷ (answers naming us, as one brand, + Σ over competitors of answers naming each),
    over answered non-branded answers. From a brand's perspective our other brands are not among the units, so they
    get no row (they would read above 100%), unless they were a competitor then."""
    ans, h = splits.items(con, f, by), basis.hits(con, f)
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
    return no_interval(out).sort_values("k", ascending=False, ignore_index=True)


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


def _facts(con, f, ans):
    """These answers of the base set with n_cited_domains (sites cited, each once per answer) and cited_ours (of them,
    our own sites)."""
    sql, params = basis.base_sql(f)
    src = frame(con, "SELECT DISTINCT d.answer_id, d.domain, d.owner, d.domain_brand FROM source_details d "
                     f"WHERE d.role = 'cited' AND d.answer_id IN (SELECT answer_id FROM ({sql}) b)", params)
    src = src.drop_duplicates(["answer_id", "domain"])
    per = src.assign(ours=basis.site_owner(f, src["owner"], src["domain_brand"]) == "ours") \
        .groupby("answer_id").agg(n_cited_domains=("domain", "size"), cited_ours=("ours", "sum"))
    ans = ans.merge(per, left_on="answer_id", right_index=True, how="left")
    return ans.fillna({"n_cited_domains": 0, "cited_ours": 0}).astype({"n_cited_domains": int, "cited_ours": int})


def citation_rate(con, f, scope, by=()):
    """k = answers with a cited source in scope (basis.cited_in()), n = answers citing any (basis.answers_citing())."""
    ans = splits.grouped(con, f, basis.answers_citing(con, f), by)
    return basis.count(ans.assign(flag=ans["answer_id"].isin(basis.cited_in(con, f, scope))), "flag", by)


@metric("domain_citation_rate")
def domain_citation_rate(con, f, by=()):
    """Answered non-branded answers citing one of our sites (from a perspective: that brand's), of those citing any
    site."""
    return citation_rate(con, f, "ours", by=by)


@metric("citation_share")
def citation_share(con, f, by=()):
    """Σ our cited sites ÷ Σ cited sites (a site counts once per answer), over answered non-branded answers. No
    interval (NO_INTERVAL)."""
    df = _facts(con, f, splits.items(con, f, by))
    return no_interval(basis.count(df, "cited_ours", by, n_col="n_cited_domains"))


@metric("brand_supporting_citation_rate")
def brand_supporting_citation_rate(con, f, by=()):
    """Answered non-branded answers citing a page whose text, the one read for that answer, names us (one of our brands;
    from a perspective, that brand), of those citing any page."""
    return citation_rate(con, f, "supporting", by=by)


@metric("site_citation_rate", ("site", "sites"))
def site_citation_rate(con, f, by=(), sites=None):
    """Per site, as cited: answered non-branded answers citing it, of those citing any."""
    return _cited(con, f, "d.domain", "site", by, sites)


@metric("page_citation_rate", ("page_id", "pages"))
def page_citation_rate(con, f, by=(), pages=None):
    """Per page, under its main address: answered non-branded answers citing it, of those citing any."""
    main = dict(con.execute("SELECT id, COALESCE(alias_of, id) FROM pages").fetchall()) if pages else {}
    return _cited(con, f, "COALESCE(p.alias_of, p.id)", "page_id", by, pages and list(dict.fromkeys(
        main.get(int(p), int(p)) for p in pages)))


def _cited(con, f, what, column, by, wanted):
    sql, params = basis.base_sql(f)
    units = frame(con, f"SELECT DISTINCT d.answer_id, {what} AS {column} FROM source_details d JOIN pages p "
                       f"ON p.id = d.page_id WHERE d.role = 'cited' AND d.answer_id IN (SELECT answer_id FROM ({sql}) b)",
                  params)
    ans = splits.grouped(con, f, basis.answers_citing(con, f), by)
    return stats.add_wilson(splits.per_unit(ans, units, column, by, wanted))


def _searches(con, f, by, flag, where=None):
    """Google searches (seo.searches()) split by `by`: those with the flag, of those that have `where` and an AI Overview
    (where None: of all)."""
    if f.engines is not None and seo.ENGINE not in f.engines:
        f = replace(f, engines=())
    found = seo.searches(con, f)
    if where is not None:
        found = found[where(found) & (found["has_answer"] == 1)]
    ans = basis.answers(con, replace(f, engines=(seo.ENGINE,) if f.engines is None else f.engines), answered=False)
    ans = splits.grouped(con, f, ans, by).merge(found[["answer_id", flag]], on="answer_id")
    return basis.count(ans, flag, by)


@metric("organic_top_rate", every_reply=True)
def organic_top_rate(con, f, by=()):
    """Google searches with one of our sites in the organic top N (action setting `organic_top`), of all those read."""
    return _searches(con, f, by, "in_top")


@metric("cited_when_ranking")
def cited_when_ranking(con, f, by=()):
    """AI Overviews citing one of our sites, of those shown where one ranks in the organic top N."""
    return _searches(con, f, by, "cited", lambda s: s["in_top"])


@metric("cited_when_not_ranking")
def cited_when_not_ranking(con, f, by=()):
    """AI Overviews citing one of our sites, of those shown where none ranks in the organic top N."""
    return _searches(con, f, by, "cited", lambda s: ~s["in_top"])


def top_competitors(con, f, n=5):
    """The n competitors with the highest visibility in the window."""
    v = visibility(con, f)
    kinds = config_tables.brand_kinds(con)
    v = v[v["brand"].map(kinds) == "competitor"].sort_values(["k", "brand"], ascending=[False, True])
    return v["brand"].head(n).tolist()


# ---- The fields of the analyses --------------------------------------------------------------------------------------

TOP_VALUES = 30   # of a text: how many of its values field_values() gives


def field_values(con, f, asked, by=(), item_type="answer", values=None):
    """What is asked of a field (fields.Asked), over the analysed answers or cited page texts: a row per value (`value`;
    of stances also per item, `item`; of a yes/no the yes only; of a text these `values`, or its top_values()), or for a
    number alone its average. Each value is out of the items read by a version that could have given it."""
    items = splits.items(con, f, by, item_type)
    if asked.field.kind != "stances":
        return _field_values(con, f, asked, by, item_type, items, values)
    parts = [_field_values(con, f, fields.Asked(x), by, item_type, items).assign(item=x.name.split(".", 1)[1])
             for x in asked.field.items]
    out = pd.concat([p for p in parts if len(p)] or parts[:1], ignore_index=True)
    return out[["item", *(c for c in out.columns if c != "item")]]


def _field_values(con, f, asked, by, item_type, items, values=None):
    field, column = asked.field, marks.COLUMN[item_type]
    said = splits.readings(con, f, field, item_type)
    if field.kind == "number":
        said = said[said["version"].isin(fields.numeric(con, field))]
        number = pd.to_numeric(said["value"], errors="coerce")
        if asked.op is None:
            if field.listed:
                raise fields.CannotAnswer(f"{field.full} has a number per entry, so no average per answer: ask for a share, "
                                          f"as in {field.full}>=1")
            return stats.means(items.merge(said.assign(said=number).dropna(subset="said"), on=column), "said", by)
        past = OPERATIONS[asked.op](number, float(asked.value))
        said = said.assign(value=pd.Series(asked.value, index=said.index, dtype=object).where(past))
        read_by = {frozenset(said["version"]): [asked.value]}
    else:
        values = [asked.value] if asked.op else ["true"] if field.kind == "yes_no" else \
            field.values or (_most_frequent(said) if values is None else values)
        read_by = {}   # the values that the same versions could have given, counted together
        for v in values:
            versions = fields.answering(con, field.analysis, field.record, field.path, v)
            read_by.setdefault(frozenset(versions), []).append(v)
        read_by = read_by or {frozenset(): []}   # a text nothing was read in
    out = []
    for versions, given in read_by.items():
        read = said[said["version"].isin(versions)]
        hit = read.loc[read["value"].isin(given), [column, "value"]]
        out.append(splits.per_unit(items[items[column].isin(read[column])], hit, "value", by, given, item=column))
    out = pd.concat([p for p in out if len(p)] or out[:1], ignore_index=True)
    if len(read_by) > 1:   # back in the field's order
        out = out.sort_values("value", key=lambda v: v.map({x: i for i, x in enumerate(values)}), kind="stable",
                              ignore_index=True)
    return stats.add_wilson(out)


def _most_frequent(said):
    """The TOP_VALUES most frequent of these readings' values, those as frequent by name."""
    counts = said.loc[said["value"] != fields.NONE, "value"].value_counts()
    return sorted(counts.index, key=lambda v: (-counts[v], v))[:TOP_VALUES]


def top_values(con, f, field, item_type="answer"):
    """The most frequent values of a text field in the window."""
    return _most_frequent(splits.readings(con, f, field, item_type))
