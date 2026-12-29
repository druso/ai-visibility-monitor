"""The tools: one function per tool, taking a read-only connection then the tool's parameters, returning a JSON-ready
dict. Every figure comes from the figures package (figures/), so it is the dashboard's figure. A bad
parameter raises Invalid (shown to Claude as a tool error with the allowed values)."""
import inspect
import re
from dataclasses import asdict
from datetime import date
from typing import Annotated, Literal

from pydantic import Field

import config
from figures import basis, definitions, metrics, windows
from figures import actions as qact
from figures import analyses as qa
from figures import answers as qans
from figures import evidence as qev
from figures import sources as qs
from mcpserver import jsonify
from mcpserver.jsonify import table
from operations import status as ops
from storage import config_tables, db, health

LIMIT, MAX_LIMIT = 50, 500
MAX_CHARS = 50_000
BRAND_METRICS = ("visibility", "first_mention", "share_of_voice")
BY = ("engine", "group_code", "prompt_id", "week")


class Invalid(ValueError):
    """A parameter Claude can fix: the message says what is allowed."""


# ---- Shared parameters ---------------------------------------------------------------------------------------------

Provider = Annotated[str | None, Field(description="Data source (scraping provider). Default: the first with data "
                                                   "(oxylabs).")]
End = Annotated[str | None, Field(description="ISO date: the window ends with this date's ISO week. Default: the "
                                              "latest collection.")]
Weeks = Annotated[int, Field(ge=1, le=12, description="Window length in ISO weeks (dashboard default 4).")]
Engines = Annotated[list[str] | None, Field(description=f"Engines to keep, of {config.ENGINES}. Default: all.")]
Groups = Annotated[list[str] | None, Field(description="Prompt group codes to keep (list_prompts). Default: all.")]
Perspective = Annotated[str | None, Field(description="One of our brands (list_brands, kind own/own_property), or "
                                                      "'Our brands' for our brands as one: 'us' becomes that brand "
                                                      "and its branded prompts are the ones naming it. Default: the "
                                                      "instance's default perspective (get_overview "
                                                      "`default_perspective`), our brands as one when it has none.")]
Prompts = Annotated[Literal["non-branded", "branded"], Field(description="Answers to the prompts that don't name us, or "
                                                                     "to those that do. Not comparable, never "
                                                                     "pooled.")]
Limit = Annotated[int, Field(ge=1, le=MAX_LIMIT, description=f"Rows to return (at most {MAX_LIMIT}).")]


def _limit(n):
    return max(1, min(int(n), MAX_LIMIT))


def filters(con, provider=None, end=None, weeks=4, engines=None, groups=None, perspective=None):
    """The dashboard's Filters from the tool parameters, defaults filled as the sidebar does."""
    have = [r[0] for r in con.execute("SELECT DISTINCT provider FROM collections WHERE ended_at IS NOT NULL")]
    if not have:
        raise Invalid("no data yet: no collection has ended")
    providers = [p for p in config.PROVIDERS if p in have] + sorted(p for p in have if p not in config.PROVIDERS)
    provider = provider or providers[0]
    if provider not in have:
        raise Invalid(f"unknown provider {provider!r}; with data: {providers}")
    if end is None:
        end = windows.latest_week(con, provider)
    elif not re.fullmatch(r"\d{4}-\d{2}-\d{2}", end):
        raise Invalid(f"end must be an ISO date (YYYY-MM-DD), not {end!r}")
    if not 1 <= int(weeks) <= 12:
        raise Invalid("weeks must be 1 to 12")
    if engines:
        bad = [e for e in engines if e not in config.ENGINES]
        if bad:
            raise Invalid(f"unknown engines {bad}; engines: {config.ENGINES}")
    if groups:
        known = [r[0] for r in con.execute("SELECT DISTINCT group_code FROM prompts ORDER BY group_code")]
        bad = [g for g in groups if g not in known]
        if bad:
            raise Invalid(f"unknown prompt groups {bad}; groups: {known}")
    f = basis.Filters(provider, end, int(weeks), tuple(engines) if engines else None, tuple(groups) if groups else None)
    return _seen_from(con, f, perspective)


def _seen_from(con, f, perspective):
    """The filters from this perspective: one of our brands, basis.US (as one), or None: the instance's default."""
    if perspective is None:
        perspective = _default_perspective(con)
    elif perspective != basis.US:
        own = [b["name"] for b in config_tables.brands(con) if b["kind"] in config_tables.OWN_KINDS]
        if perspective not in own:
            raise Invalid(f"perspective must be one of our brands, or {basis.US!r} for our brands as one: {own}")
    if perspective and perspective != basis.US:
        f = basis.with_perspective(con, f, perspective)
    return f


def no_window(con, perspective=None):
    """Filters that say only whose figures "us" are, for the tools that read no window (they work without a collection)."""
    return _seen_from(con, basis.Filters(config.PROVIDERS[0], date.today().isoformat()), perspective)


def _default_perspective(con):
    """The instance's default perspective (config_tables.default_perspective()); a bad setting is a tool error."""
    try:
        return config_tables.default_perspective(con)
    except config_tables.ConfigError as e:
        raise Invalid(str(e)) from None


def scope(f):
    """What a window tool's figures cover, for the reply."""
    prev = f.previous().window
    return {"window": {"start": f.window.start, "end": f.window.end, "previous_start": prev.start,
                       "previous_end": prev.end},
            "filters": {"provider": f.provider, "weeks": f.weeks, "engines": list(f.engines or config.ENGINES),
                        "groups": list(f.groups) if f.groups else "all", "us": basis.us(f)}}


def _prompts_scope(f, prompts, item_type="answer"):
    """(branded, the reply's scope naming the prompts read). Pages have no branded reading, as on the dashboard."""
    if prompts == "branded" and item_type == "page":
        raise Invalid("prompts 'branded' reads answers only: cited pages are read over the non-branded prompts")
    out = scope(f)
    out["filters"]["prompts"] = prompts
    return int(prompts == "branded"), out


def _current_analyses(con):
    return [r[0] for r in con.execute("SELECT name FROM current_analyses ORDER BY name")]


def _analysis(con, analysis):
    """The analysis asked for, or the main analysis (config_tables.main_analysis) when None."""
    names = _current_analyses(con)
    if not names:
        raise Invalid("no analysis is configured on this instance (its configuration folder's analyses/ is empty), "
                      "so there are no LLM analysis figures")
    analysis = analysis or config_tables.main_analysis(con)
    if analysis not in names:
        raise Invalid(f"unknown analysis {analysis!r}; analyses: {names}")
    return analysis


def _applies(con, f, analysis):
    """Refuse an analysis's figures under a perspective the analysis is not about (metrics.analysis_applies)."""
    if not metrics.analysis_applies(con, f, analysis):
        about = ", ".join(metrics.analysis_about(con, analysis))
        raise Invalid(f"{analysis} reads how content presents {about}: under the perspective {f.perspective} its "
                      f"figures would mix in the prompts naming {about}. Use perspective {basis.US!r}, or {about}.")


def _known_brands(con, f, brands):
    """Refuse a brand that isn't tracked, and our brands as one under the perspective of one of them, where no figure
    has them."""
    if bad := [b for b in brands if b not in {*config_tables.brand_names(con), basis.US}]:
        raise Invalid(f"unknown brands {bad}; see list_brands (and '{basis.US}')")
    if f.perspective and basis.US in brands:
        raise Invalid(f"these figures are read as {f.perspective}'s, and have no {basis.US!r}: pass perspective: "
                      f"\"{basis.US}\" for all ours as one")


def _field(con, analysis, field):
    fields = qa.fields(con, analysis)
    hit = next((x for x in fields if x["name"] == field), None)
    if hit is None:
        raise Invalid(f"unknown field {field!r} of {analysis}; fields: {[x['name'] for x in fields]}")
    return hit


def _explain(con, analysis, name):
    e = config_tables.checked_setting(con, f"explain.{analysis}") or {}
    return e.get(name) or e.get(name.split(".")[0])


def _cut(text, max_chars):
    """(text cut to max_chars, its full length)."""
    max_chars = max(100, min(int(max_chars), MAX_CHARS))
    if text is None:
        return None, 0
    return (text if len(text) <= max_chars else text[:max_chars] + " […]"), len(text)


# ---- Tools ---------------------------------------------------------------------------------------------------------

def _reads_redirects(con):
    """Whether the connection's role may read reply_redirects. Asked before reading it: on Postgres a refused query
    aborts the transaction, and the rest of the reply with it."""
    return not db.is_postgres() or con.execute(
        "SELECT has_table_privilege(current_user, 'reply_redirects', 'SELECT')").fetchone()[0]


def _source_health(con):
    """Source health (storage/health.py): `latest`, the state of each provider and engine's latest ended collection,
    and `flagged`, the collections that lost their sources, can't be read or whose roles are unknown, with their figures:
    those since the start of their provider's default window (it ends with that provider's latest collection), and a
    latest one however old."""
    if not _reads_redirects(con):
        return {"error": "not readable: the database role lacks SELECT on reply_redirects (re-run --role-sql)"}
    history = health.history(con)
    latest = {(row["provider"], row["engine"]): row for row in history}   # oldest first: the last one stays
    since = {p: filters(con, provider=p).window.start for p in {row["provider"] for row in history}}
    flagged = [row for row in history if row["state"] in health.FLAGGED
               and (row["collected_on"] >= since[row["provider"]] or row is latest[(row["provider"], row["engine"])])]

    def brief(row):
        return {k: row[k] for k in ("engine", "provider", "collection_id", "due_at", "state")}
    return {"latest": [brief(row) for row in latest.values()],
            "flagged": [{**brief(row), "detail": health.describe(row)} for row in flagged]}


def get_overview(con):
    project = ops.project(con, no_window(con))
    ended = [{"provider": p, "first_collected": first[:10], "last_collected": last[:10], "collections": n}
             for p, first, last, n in con.execute(
                 "SELECT provider, MIN(due_at), MAX(due_at), COUNT(*) FROM collections WHERE ended_at IS NOT NULL "
                 "GROUP BY provider ORDER BY provider")]
    status = ops.status(con)
    out = {"project": project, "collections_by_provider": ended,
           "under_way": health.under_way_line(con), "engines": config.ENGINES,
           "last_collection": status["last_collection"], "next_collection": status["next_collection"],
           "collect_every": status["collect_every"], "main_analysis": config_tables.main_analysis(con),
           "default_perspective": _default_perspective(con), "core_version": config.core_version()}
    if ended:
        out["default_scope"] = scope(filters(con))
        out["source_health"] = _source_health(con)
    return jsonify.value(out)


def list_prompts(con, include_inactive: bool = False, perspective: Perspective = None):
    f = no_window(con, perspective)
    df = qans.prompts(con, f)
    if not include_inactive:
        df = df[df["active"] == 1]
    return {"us": basis.us(f), **table(df)}


def list_brands(con):
    return {"brands": jsonify.value([{k: b[k] for k in ("name", "kind", "patterns")} for b in config_tables.brands(con)]),
            "us_label": basis.US, "default_perspective": _default_perspective(con)}


def get_metric(con, metric: Annotated[str, Field(description="Metric key (see the tool description).")],
               mode: Literal["compare", "window", "trend"] = "compare",
               by: Annotated[list[Literal["engine", "group_code", "prompt_id", "week"]] | None,
                             Field(description="Group by these (not in trend; 'week' only in window).")] = None,
               brands: Annotated[list[str] | None, Field(description="Brands to keep (brand metrics); 'Our brands' "
                                                                     "= all ours as one (not from the "
                                                                     "perspective of one of them). Default: every "
                                                                     "brand named.")] = None,
               analysis: Annotated[str | None, Field(description="For headline_rate: the LLM analysis. Default: the "
                                                                    "main one.")] = None,
               since: Annotated[str | None, Field(description="Trend start (ISO date). Default: first data.")] = None,
               limit: Limit = LIMIT, provider: Provider = None, end: End = None, weeks: Weeks = 4,
               engines: Engines = None, groups: Groups = None, perspective: Perspective = None):
    if metric not in metrics.METRICS:
        raise Invalid(f"unknown metric {metric!r}; metrics: {sorted(metrics.METRICS)}")
    f = filters(con, provider, end, weeks, engines, groups, perspective)
    fn, by = metrics.METRICS[metric], list(by or [])
    params = inspect.signature(fn).parameters
    kw = {}
    if "brands" in params:
        if brands:
            _known_brands(con, f, brands)
        kw["brands"] = brands or None
    elif brands:
        raise Invalid(f"{metric} is not per brand; brands apply to {list(BRAND_METRICS)}")
    if "analysis" in params:
        kw["analysis"] = _analysis(con, analysis)
        _applies(con, f, kw["analysis"])
    if mode == "trend":
        if by:
            raise Invalid("trend is per week already: no `by`")
        df = windows.trend(fn, con, f, since=since, **kw)
    elif mode == "compare":
        if "week" in by:
            raise Invalid("compare sets the window against the previous one: group by week in mode 'window'")
        keys = (["brand"] if "brands" in params else []) + by
        df = windows.compare(fn, con, f, key_cols=keys, by=tuple(by), **kw)
    else:
        df = fn(con, f, by=tuple(by), **kw)
    d = definitions.METRICS[metric]
    extra = {}
    if mode == "compare":
        changes = windows.setup_changes(con, f, metric, kw.get("analysis"))
        extra["setup_changes"] = changes and {**changes, "text": definitions.setup_text(changes, metric)}
    return {**scope(f), "metric": metric, "mode": mode, **extra,
            "definition": {"name": d.name, "short": d.short, "numerator": d.numerator, "denominator": d.denominator,
                           "prompts": d.prompts},
            **table(df, _limit(limit))}


def get_sources(con, view: Literal["top_domains", "top_pages", "mix", "gap_matrix"] = "top_domains",
                types: Annotated[list[Literal["cited", "listed"]] | None,
                                 Field(description="Which pages count: cited (a source mark or a link in the answer) "
                                                   "or listed (shown or found, not cited). Default: cited.")] = None,
                limit: Limit = LIMIT, provider: Provider = None, end: End = None, weeks: Weeks = 4,
                engines: Engines = None, groups: Groups = None, perspective: Perspective = None):
    f = filters(con, provider, end, weeks, engines, groups, perspective)
    kw = {"roles": tuple(types)} if types else {}
    limit = _limit(limit)
    if view == "top_domains":
        df = qs.top_domains(con, f, limit=limit, **kw)
    elif view == "top_pages":
        df = qs.top_pages(con, f, limit=limit, **kw)
    elif view == "mix":
        df = qs.mix(con, f, **kw)
    else:
        if types:
            raise Invalid("gap_matrix takes no types")
        df = qs.gap_matrix(con, f, limit=limit)
    return {**scope(f), "view": view, **table(df, limit, df.attrs.get("total"))}


def get_page(con, page_id: int, max_chars: Annotated[int, Field(description="Cut the page text here.")] = 4000,
             perspective: Perspective = None):
    f = no_window(con, perspective)
    if not con.execute("SELECT 1 FROM pages WHERE id = ?", (int(page_id),)).fetchone():
        raise Invalid(f"no page {page_id}")
    p = {"us": basis.us(f), **jsonify.value(qs.page(con, f, int(page_id)))}
    ctx = p.get("context")
    if ctx:
        ctx["version"]["text_md"], ctx["version"]["text_length"] = _cut(ctx["version"].get("text_md"), max_chars)
        ctx["version"].pop("links", None)
        n = len(ctx["sources"])
        ctx["sources"], ctx["sources_total"] = ctx["sources"][:LIMIT], n
    return p


def get_analysis(con, analysis: Annotated[str | None, Field(description="Default: the main analysis.")] = None,
                 field: Annotated[str | None, Field(description="A field name from the call without it.")] = None,
                 item_type: Literal["answer", "page"] = "answer", prompts: Prompts = "non-branded",
                 by: Annotated[Literal["prompt_id"] | None,
                               Field(description="With an enum `field`, on answers: one row per prompt, its n "
                                                 "analysed answers and the count of each value.")] = None,
                 limit: Limit = LIMIT, provider: Provider = None, end: End = None, weeks: Weeks = 4,
                 engines: Engines = None, groups: Groups = None, perspective: Perspective = None):
    analysis = _analysis(con, analysis)
    f = filters(con, provider, end, weeks, engines, groups, perspective)
    _applies(con, f, analysis)
    version = con.execute("SELECT version FROM current_analyses WHERE name = ?", (analysis,)).fetchone()[0]
    branded, out = _prompts_scope(f, prompts, item_type)
    out.update(analysis=analysis, version=version, item_type=item_type)
    if by and (field is None or item_type == "page"):
        raise Invalid("by 'prompt_id' needs an enum `field`, on answers")
    if field is None:
        fields = qa.fields(con, analysis)
        out["coverage"] = (metrics.coverage(con, f, analysis, branded) if item_type == "answer"
                           else qa.page_coverage(con, f, analysis))
        out["report"] = metrics.report(con, analysis)
        out["fields"] = [{**{k: x.get(k) for k in ("name", "kind", "values", "keys")},
                          "explanation": _explain(con, analysis, x["name"]),
                          "evaluated": qa.evaluated(con, analysis, x["name"]) or "not yet evaluated"} for x in fields]
        return jsonify.value(out)
    x = _field(con, analysis, field)
    out.update(field=field, kind=x["kind"], explanation=_explain(con, analysis, field),
               evaluated=qa.evaluated(con, analysis, field) or "not yet evaluated")
    limit = _limit(limit)
    if by:
        if x["kind"] != "enum":
            enums = [e["name"] for e in qa.fields(con, analysis) if e["kind"] == "enum"]
            raise Invalid(f"by 'prompt_id' reads enum fields, and {field} is not one; enum fields: {enums}")
        out["by_prompt"] = table(qa.by_prompt(con, f, analysis, x["record"], x["field"], branded=branded,
                                              values=x["values"]), limit)
        return out
    kw = {"item_type": item_type, "branded": branded}
    if x["kind"] == "enum":
        out["rates"] = table(qa.distribution(con, f, analysis, x["record"], x["field"], values=x["values"], **kw),
                             limit)
    elif x["kind"] == "occurrence":
        rates, quotes = qa.occurrence(con, f, analysis, x["record"], x["enum"], x.get("quote"), values=x["values"],
                                      **kw)
        out["rates"], out["quotes"] = table(rates, limit), table(quotes, limit)
    elif x["kind"] == "stances":
        rates, quotes = qa.stances(con, f, analysis, x["record"], x["enum"], x["quote"],
                                   keys=x.get("keys"), values=x["values"], **kw)
        out["rates"], out["quotes"] = table(rates, limit), table(quotes, limit)
    else:
        df = qa.top_values(con, f, analysis, x["record"], x["field"], limit=limit, **kw)
        out["rates"] = table(df, limit, df.attrs.get("total"))
    return out


def get_examples(con, kind: Literal["brand", "field", "citation"],
                 brand: Annotated[str | None, Field(description="kind brand: a brand, or 'Our brands' (default: "
                                                                "us).")] = None,
                 condition: Annotated[Literal["named", "first", "not_named"],
                                      Field(description="kind brand: answers naming it, naming it first, or not "
                                                        "naming it.")] = "named",
                 analysis: Annotated[str | None, Field(description="kind field: the LLM analysis. Default: the "
                                                                   "main one.")] = None,
                 field: Annotated[str | None, Field(description="kind field: an enum or list field (get_analysis)."
                                                    )] = None,
                 value: Annotated[str | None, Field(description="kind field: the value to find; "
                                                                                "kind citation with scope domain "
                                                                                "or page: the domain (its "
                                                                                "subdomains apart) or page id."
                                                     )] = None,
                 citation_scope: Annotated[Literal["ours", "competitor", "domain", "page", "supporting"],
                                           Field(description="kind citation: whose pages.")] = "ours",
                 item_type: Literal["answer", "page"] = "answer", prompts: Prompts = "non-branded",
                 limit: Limit = LIMIT, provider: Provider = None, end: End = None, weeks: Weeks = 4,
                 engines: Engines = None, groups: Groups = None, perspective: Perspective = None):
    if kind == "citation" and prompts == "branded":
        raise Invalid("kind citation reads the non-branded prompts only")
    f = filters(con, provider, end, weeks, engines, groups, perspective)
    branded, out = _prompts_scope(f, prompts, item_type if kind == "field" else "answer")
    if kind == "brand":
        brand = brand or basis.us(f)
        _known_brands(con, f, [brand])
        df = qev.brand_answers(con, f, brand, condition, branded)
    elif kind == "field":
        analysis = _analysis(con, analysis)
        _applies(con, f, analysis)
        if not field or value is None:
            raise Invalid("kind field needs `field` and `value`")
        x = _field(con, analysis, field)
        if x["kind"] == "stances":
            raise Invalid("stances: get_analysis with this field returns the quotes and their item ids")
        target = x["enum"] if x["kind"] == "occurrence" else x["field"]
        df = qev.field_items(con, f, analysis, x["record"], target, value, quote=x.get("quote"), item_type=item_type,
                             branded=branded)
    else:
        if citation_scope in ("domain", "page") and not value:
            raise Invalid(f"scope {citation_scope} needs `value` (the domain or page id)")
        df = qev.citations(con, f, citation_scope, value)
    return {**out, "kind": kind, **table(df, _limit(limit))}


def search_answers(con, query: Annotated[str, Field(description="Words or a phrase to find in the answers.")],
                   advanced: Annotated[bool, Field(description="Search syntax (OR, -word, \"phrase\") instead of a "
                                                              "plain phrase.")] = False,
                   limit: Limit = 20, provider: Provider = None, end: End = None, weeks: Weeks = 4,
                   engines: Engines = None, groups: Groups = None):
    f = filters(con, provider, end, weeks, engines, groups)
    if not query.strip():
        raise Invalid("empty query")
    try:
        df = qans.search(con, f, query, advanced)
    except Exception as e:   # noqa: BLE001: a malformed query raises the driver's own error
        raise Invalid(f"the search query could not be read ({type(e).__name__}); try a plain phrase") from e
    return {**scope(f), **table(df, _limit(limit))}


def get_answer(con, answer_id: int,
               max_chars: Annotated[int, Field(description="Cut the answer text here.")] = 6000,
               perspective: Perspective = None):
    f = no_window(con, perspective)
    a = qans.answer(con, f, int(answer_id))
    if a is None:
        raise Invalid(f"no answer {answer_id}")
    a = {"us": basis.us(f), **jsonify.value(a)}
    a["answer"]["answer_md"], a["answer"]["answer_length"] = _cut(a["answer"].get("answer_md"), max_chars)
    return a


def get_actions(con, limit: Limit = 20, provider: Provider = None, end: End = None, weeks: Weeks = 4,
                engines: Engines = None, groups: Groups = None, perspective: Perspective = None):
    f = filters(con, provider, end, weeks, engines, groups, perspective)
    df = qact.actions(con, f)
    rules = {k: {"name": d.name, "short": d.short} for k, d in definitions.RULES.items()}
    used = sorted(set(df["rule"])) if len(df) else []
    return {**scope(f), "analysis_used": df.attrs["analysis"], "rules_off": df.attrs["rules_off"],
            "rules": {k: rules[k] for k in used if k in rules}, **table(df, _limit(limit))}


def get_definitions(con, key: Annotated[str | None, Field(description="One metric, term or rule key; or an "
                                                                       "analysis name for its field "
                                                                       "explanations.")] = None):
    groups = {"metrics": definitions.METRICS, "terms": definitions.TERMS, "rules": definitions.RULES}
    analyses = _current_analyses(con)
    if key is None:
        out = {g: {k: asdict(d) for k, d in defs.items()} for g, defs in groups.items()}
        out["analyses"] = {a: config_tables.checked_setting(con, f"explain.{a}") or {} for a in analyses}
        return jsonify.value(out)
    for g, defs in groups.items():
        if key in defs:
            return {"group": g, "key": key, **asdict(defs[key])}
    if key in analyses:
        return jsonify.value({"analysis": key, "explain": config_tables.checked_setting(con, f"explain.{key}") or {}})
    raise Invalid(f"no definition {key!r}; keys: {sorted(k for d in groups.values() for k in d)}, analyses: "
                  f"{analyses}")


TOOLS = [get_overview, list_prompts, list_brands, get_metric, get_sources, get_page, get_analysis, get_examples,
         search_answers, get_answer, get_actions, get_definitions]
