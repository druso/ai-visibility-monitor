"""The metrics (METRICS; their texts are in definitions.py), over the base set of basis.py: each takes a connection,
the filters and what to group by, and returns k, n, rate and its interval. windows.py compares and rolls them."""
import json
from collections import Counter

import pandas as pd

from figures import basis, frame, stats
from llm.triggers import trigger_brands
from storage import config_tables, marks

# Registered metric functions (key -> function): figures/definitions.py must define each key (a test checks).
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


def no_interval(df):
    return df.assign(lo=None, hi=None)


def meets(ans, h, brand, condition):
    """Whether each of these answers names a brand (`named`), names it before any other (`first`) or doesn't
    (`not_named`). h: basis.hits()."""
    hb = h[h["brand"] == brand]
    named = ans["answer_id"].isin(hb["answer_id"])
    return {"named": named, "first": ans["answer_id"].isin(hb.loc[hb["first_pos"] == 1, "answer_id"]),
            "not_named": ~named}[condition]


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

@metric("ai_answer_rate")
def ai_answer_rate(con, f, by=()):
    """Replies that hold an answer, of all those read: the rest are searches Google showed no AI Overview for. Failed
    and unreadable replies are left out. Every prompt, branded included."""
    ans = basis.answers(con, f, branded=None, answered=False)
    return basis.count(ans.assign(flag=ans["has_answer"] == 1), "flag", by)


@metric("visibility")
def visibility(con, f, by=(), brands=None):
    """Per brand (US = all ours): answered non-branded answers naming it of the answered."""
    ans, h = basis.answers(con, f), basis.hits(con, f)
    return basis.count(_brand_flags(ans, h, _brands(h, brands, basis.us(f)), "named"), "flag", ["brand", *by])


@metric("first_mention")
def first_mention(con, f, by=(), brands=None):
    """Per brand: answered non-branded answers whose first tracked brand named is it, of the answered."""
    ans, h = basis.answers(con, f), basis.hits(con, f)
    return basis.count(_brand_flags(ans, h, _brands(h, brands, basis.us(f)), "first"), "flag", ["brand", *by])


def _our_other_brands(con, f):
    """From a brand's perspective, our brands other than it."""
    return {b["name"] for b in config_tables.brands(con) if b["kind"] in config_tables.OWN_KINDS
            and b["name"] != f.perspective}


@metric("share_of_voice")
def share_of_voice(con, f, by=(), brands=None):
    """Per brand: answers naming it ÷ (answers naming us, as one brand, + Σ over competitors of answers naming each),
    over answered non-branded answers. From a brand's perspective our other brands are not among the units, so they
    get no row (they would read above 100%), unless they were a competitor then."""
    ans, h = basis.answers(con, f), basis.hits(con, f)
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


def _in_figures(con, f, analysis, branded, where="", params=()):
    """The base set's answers that need the analysis and have an output, those that meet `where` on it (alias o)."""
    sql, base = basis.base_sql(f, branded)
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
    return field_rate(con, f, analysis, "", head["field"], str(head["value"]), by, branded)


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
    sql, params = basis.base_sql(f, branded)
    return {"answers": con.execute(f"SELECT COUNT(*) FROM ({sql}) b", params).fetchone()[0],
            **mark_counts(con, analysis, "answer", f"SELECT answer_id FROM ({sql}) b", params)}


def _facts(con, f, ans):
    """These answers of the base set with n_cited_domains (sites cited, each once per answer) and cited_ours (of them,
    our own sites)."""
    sql, params = basis.base_sql(f, 0)
    src = frame(con, "SELECT DISTINCT d.answer_id, d.domain, d.owner, d.domain_brand FROM source_details d "
                     f"WHERE d.role = 'cited' AND d.answer_id IN (SELECT answer_id FROM ({sql}) b)", params)
    src = src.drop_duplicates(["answer_id", "domain"])
    per = src.assign(ours=basis.site_owner(f, src["owner"], src["domain_brand"]) == "ours") \
        .groupby("answer_id").agg(n_cited_domains=("domain", "size"), cited_ours=("ours", "sum"))
    ans = ans.merge(per, left_on="answer_id", right_index=True, how="left")
    return ans.fillna({"n_cited_domains": 0, "cited_ours": 0}).astype({"n_cited_domains": int, "cited_ours": int})


@metric("domain_citation_rate")
def domain_citation_rate(con, f, by=()):
    """Answered non-branded answers citing one of our sites (from a perspective: that brand's), of those citing any
    site."""
    return citation_rate(con, f, "ours", by=by)


@metric("citation_share")
def citation_share(con, f, by=()):
    """Σ our cited sites ÷ Σ cited sites (a site counts once per answer), over answered non-branded answers. No
    interval (NO_INTERVAL)."""
    df = _facts(con, f, basis.answers(con, f))
    return no_interval(basis.count(df, "cited_ours", by, n_col="n_cited_domains"))


@metric("brand_supporting_citation_rate")
def brand_supporting_citation_rate(con, f, by=()):
    """Answered non-branded answers citing a page whose text, the one read for that answer, names us (one of our brands;
    from a perspective, that brand), of those citing any page."""
    return citation_rate(con, f, "supporting", by=by)


def top_competitors(con, f, n=5):
    """The n competitors with the highest visibility in the window."""
    v = visibility(con, f)
    kinds = config_tables.brand_kinds(con)
    v = v[v["brand"].map(kinds) == "competitor"].sort_values(["k", "brand"], ascending=[False, True])
    return v["brand"].head(n).tolist()


# ---- The rate of any condition --------------------------------------------------------------------------------------
# What the Examples page shows over the items it lists (evidence.py). A condition that is a metric's gives its counts.

def brand_rate(con, f, brand, condition="named", by=(), branded=0):
    """k = answers meeting the condition for a brand (meets()), n = answered answers."""
    ans, h = basis.answers(con, f, branded=branded), basis.hits(con, f, branded)
    return basis.count(ans.assign(flag=meets(ans, h, brand, condition)), "flag", by)


def field_rate(con, f, analysis, record, field, value, by=(), branded=0):
    """k = analysed answers whose `record`/`field` has the value, n = analysed answers."""
    ans = basis.answers(con, f, branded=branded)
    hit = _in_figures(con, f, analysis, branded,
                      "AND EXISTS (SELECT 1 FROM analysis_fields af WHERE af.output_id = o.output_id "
                      "AND af.record = ? AND af.field = ? AND af.value = ?)", (record, field, value))
    ans = ans[ans["answer_id"].isin(_in_figures(con, f, analysis, branded))]
    return basis.count(ans.assign(flag=ans["answer_id"].isin(hit)), "flag", by)


def citation_rate(con, f, scope, value=None, role="cited", by=()):
    """k = answers with a source in scope (basis.sources_in()), n = answers with any source in that role
    (basis.answers_citing())."""
    ans = basis.answers_citing(con, f, (role,))
    hit = basis.sources_in(con, f, scope, value, role)["answer_id"]
    return basis.count(ans.assign(flag=ans["answer_id"].isin(hit)), "flag", by)
