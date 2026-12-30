"""The actions: what to do next, from the window's answers and the pages they cite. One function
per rule (RULES) finds its candidates; actions() scores and sorts them. The rules' texts are in
figures/definitions.py (RULES, same keys; a test checks); thresholds and lever weights in the `actions` setting
(config_tables.actions_settings()). What a rule looks for in an LLM analysis is what its report settings name; without
it, or with a lever of 0, the rule is off (rules_off()). No Streamlit.

Every rule reads the window's answered non-branded answers (basis.answers(); the perspective's "us") and their cited
sources. "Our" page or site is the perspective's: another brand of ours gives neither a page of ours nor a third
party's. An action is a dict:
- id: a hash of rule + subject, stable across windows; rule, type (earned / refresh / publish / competitor_copy);
- subject: 'page' (page_id, url, domain), 'domain' (domain) or 'prompt' (prompt_id, number, engine);
- title, detail (what fired it), facts (a few page facts, text);
- weight × influence × gap × lever = score: the mean weight of the target prompts; reach: the answers behind the
  action ÷ the window's answers (so a page used across many prompts outranks one used by a single prompt's answers,
  and page and prompt rules compare); the brand gap; the rule's lever weight;
- prompts (target prompt numbers), engines, answer_ids (the answers behind it), answers (their count).
"""
import hashlib
import json
from datetime import date, timedelta

import pandas as pd

from figures import basis, frame, metrics, seo
from figures import analyses as qan
from llm import flatten
from storage import config_tables, schedule

BROKEN = ("gone", "failed", "blocked")
TYPES = ("earned", "refresh", "publish", "competitor_copy")
NOT_REACHABLE = ("institution",)  # roles (config.ROLES) of sites that are not a page a brand gets onto
# The brand gaps that are not 1.
NO_BRAND_GAP = 0.7                # "Get onto a page" when the page names no tracked brand (maybe off-topic)
MAX_COMPETITORS_GAP = 1.5         # "Get onto a page", however many competitors the page names
WEAK_GAP = 0.6                    # "Lift us on a page"

RULES = {}   # key -> function(ctx) -> [action]

# Per rule: the suggested step and the figure that would show it worked (the card's last lines).
STEPS = {
    "get_onto_page": ("Contact the site (editor, PR, partnership) with what the page lacks about us: facts, photos, a "
                      "quote; for a listing, ask to be added.",
                      "Brand-supporting citation rate on the target prompts"),
    "lift_on_page": ("Ask the site for a fuller mention: a section of our own, our distinctive facts, a link.",
                     "Headline rate on the target prompts"),
    "counter_risk": ("Answer the risk: send the site current facts (prices, availability, quality, safety), and "
                     "answer it on our own pages too.", "The risk's occurrence in answers"),
    "displace_competitor": ("Publish or improve our page answering the same question as the competitor's page, with "
                            "the facts it gives.", "Visibility on the target prompts"),
    "own_the_source": ("Make our page the best source for this question: a page answering it directly, in plain "
                       "facts and question headings, linked from our site.", "Domain citation rate on the prompt"),
    "strengthen_page": ("Refresh the page: convey the missing brand values, update the date and facts, add question "
                        "headings with direct answers.", "Headline rate and value stances"),
    "fix_broken_page": ("Fix the page or redirect it; check it opens for bots (robots.txt, blocking).",
                        "The page fetched `ok` and still cited"),
    "seo_gap": ("Compare the AI Overview's cited pages with ours for this search: match their structure and facts "
                "(or, cited but not ranking: the organic basics).", "Domain citation rate in AI Overviews"),
    "reseller_cited": ("Check the reseller is authorised; give our official page what makes the reseller's page "
                       "citable.", "Its citations"),
}


def rule(key):
    def register(fn):
        RULES[key] = fn
        return fn
    return register


def _in(values):
    return ",".join("?" * len(values)) or "NULL"


# ---- What the main analysis declares --------------------------------------------------------------------------------

def page_analysis(con, f):
    """The analysis the page rules read (the main analysis, config_tables.main_analysis) and its report settings: (name,
    report, None). (None, {}, why) when it doesn't apply to pages, has no report settings, or is not about the
    perspective's brand (its figures would be another brand's). f None: no perspective."""
    name = config_tables.main_analysis(con)
    row = con.execute("SELECT config FROM current_analyses WHERE name = ?", (name,)).fetchone()
    if not row:
        return None, {}, "there is no main analysis (Configuration › Analyses)"
    if "page" not in json.loads(row[0]).get("applies_to", []):
        return None, {}, f"the main analysis, `{name}`, doesn't read pages (Configuration › Analyses)"
    if f and not metrics.analysis_applies(con, f, name):
        return None, {}, f"the main analysis, `{name}`, isn't about {f.perspective} (Configuration › Analyses)"
    if not (report := metrics.report(con, name)):
        return None, {}, f"the main analysis, `{name}`, has no report settings (Configuration › Analyses)"
    return name, report, None


KINDS = {"headline": "enum", "risks": "occurrence", "stances": "stances"}   # section -> the kind of its field


def _declared(con, analysis, report):
    """{section: the schema's field (llm.flatten.fields()) it names, None when the schema has none, edited since}, for
    the sections of the report that a rule reads."""
    fields = qan.fields(con, analysis) if analysis else []
    return {section: next((x for x in fields if x["kind"] == kind and x["name"] == report[section]["field"]
                           and (section != "risks" or x["enum"] == report[section]["enum"])), None)
            for section, kind in KINDS.items() if section in report}


def _weak(report, section):
    """The values a section of the report calls weak, as the results store them."""
    return {flatten.text(v) for v in report.get(section, {}).get("weak", [])}


def rules_off(con, f):
    """The rules that list nothing for the setting they lack, in RULES' order: [{rule, reason, plain}]: the reason to be
    read after "<rule> is", and in words that name no setting. `strengthen_page` is off only for its part on brand
    values, unless its lever is 0."""
    analysis, report, why = page_analysis(con, f)
    declared = _declared(con, analysis, report)

    def reason(section, part=""):
        if why:
            return f"off{part}: {why}"
        if section == "risks" and section not in report:
            return f"off: the report of `{analysis}` names no list of risks (`risks`)"
        if section != "risks" and "weak" not in report.get(section, {}):
            return f"off{part}: the report of `{analysis}` names no weak value (`{section}.weak`)"
        if not declared[section]:
            return f"off{part}: the schema of `{analysis}` no longer has the field its report names (`{section}`)"
        if section != "risks" and not report[section]["weak"]:
            return f"off{part or ' for this analysis'} (`{section}.weak: []`)"
        return None

    def plain(key):
        if not levers[key]:
            return "switched off by an editor"
        section, what = {"lift_on_page": ("headline", "which values count as weak"), "counter_risk": (
            "risks", "which field lists the risks"), "strengthen_page": ("stances", "which stances count as weak")}[key]
        if why:
            said = "no analysis of the cited pages is about us, or none is set up for it"
        elif section in report and not declared[section]:
            said = "the analysis no longer has the field it reads"
        else:
            said = f"nobody has set {what}"
        return f"{'partly ' if key == 'strengthen_page' else ''}switched off, because {said}"

    reasons = {"lift_on_page": reason("headline"), "counter_risk": reason("risks"),
               "strengthen_page": reason("stances", " for brand values")}
    levers = config_tables.actions_settings(con)["levers"]
    reasons.update({k: "off: its lever is 0 (Configuration › Actions)" for k, lever in levers.items() if not lever})
    return [{"rule": k, "reason": reasons[k], "plain": plain(k)} for k in RULES if reasons.get(k)]


class Context:
    """What every rule reads, loaded once per call of actions()."""

    def __init__(self, con, f):
        self.con, self.f = con, f
        self.s = config_tables.actions_settings(con)
        self.answers = basis.answers(con, f)
        weights = dict(con.execute("SELECT id, weight FROM prompts").fetchall())
        self.answers["weight"] = self.answers["prompt_id"].map(weights).fillna(1.0)
        self.texts = dict(con.execute("SELECT id, text FROM prompts").fetchall())
        self.uses = self._uses()
        self.pages = self._pages()
        self.hits = basis.hits(con, f)
        vids = sorted({int(v) for v in self.pages["text_id"].dropna()})
        self.named = basis.page_mentions(con, vids).sort_values("first_pos", kind="stable")
        types = self.pages[self.pages["text_id"].notna()].drop_duplicates("text_id").set_index("text_id")["page_type"]
        self.versions = frame(con, "SELECT v.id AS text_id, v.title, v.published, v.modified, l.words, "
                                   "l.question_headings FROM page_texts v JOIN text_light l ON l.text_id = v.id "
                                   f"WHERE v.id IN ({_in(vids)})", vids).set_index("text_id").join(types)
        self.analysis, self.report, _ = page_analysis(con, f)
        self.declared = _declared(con, self.analysis, self.report)
        self.fields = self._fields(vids) if self.analysis else pd.DataFrame(
            columns=["text_id", "record", "position", "field", "value"])
        # Per page text, so that a rule reads no whole table for each of its pages.
        self._on = dict(iter(self.named.groupby("text_id")))
        self._us = set(self.named.loc[basis.is_ours(f, self.named["brand"], self.named["kind"]), "text_id"]) \
            if len(self.named) else set()
        self._found = dict(iter(self.fields.groupby(["text_id", "record"])))
        self._by_id = {a.answer_id: a for a in self.answers.itertuples()}

    def _uses(self):
        """Cited sources of the window's answers, with the page they resolve to (an alias's target): answer_id,
        engine, page_id, url, status, last_error, prompt_id, number; and the site as cited: domain,
        domain_role, domain_brand, owner (basis.site_owner()), our_reseller (a site reselling us)."""
        sql, params = basis.base_sql(self.f)
        u = frame(self.con,
                  "SELECT d.answer_id, d.engine, t.id AS page_id, t.url, d.domain, d.domain_role, d.domain_brand, "
                  "d.brand_kind, d.owner, t.status, t.last_error FROM source_details d "
                  "JOIN pages p ON p.id = d.page_id JOIN pages t ON t.id = COALESCE(p.alias_of, p.id) "
                  f"WHERE d.role = 'cited' AND d.answer_id IN (SELECT answer_id FROM ({sql}) b)", params)
        u["owner"] = basis.site_owner(self.f, u["owner"], u["domain_brand"])
        u["our_reseller"] = self._resells_us(u)
        return u.merge(self.answers[["answer_id", "prompt_id", "number"]], on="answer_id")

    def _pages(self):
        """The same sources for the rules about a page: the site is the page's own (basis.page_sites()), whatever
        address was cited, with the text it was read with (text_id) and its page_type."""
        site = ["domain", "domain_role", "domain_brand", "brand_kind", "owner"]
        p = self.uses.drop(columns=site).merge(
            basis.page_sites(self.con, self.f)[["page_id", *site, "text_id", "page_type"]], on="page_id")
        return p.assign(our_reseller=self._resells_us(p))

    def _resells_us(self, u):
        return (u["domain_role"] == "reseller") & basis.is_ours(self.f, u["domain_brand"], u["brand_kind"])

    def _fields(self, vids):
        return frame(self.con, "SELECT o.text_id, af.record, af.position, af.field, af.value FROM current_outputs o "
                               "JOIN analysis_fields af ON af.output_id = o.output_id WHERE o.analysis = ? "
                               f"AND o.text_id IN ({_in(vids)})",
                     [self.analysis, *vids])

    # ---- helpers for the rules

    def by_page(self, u):
        """Sources grouped per page: page_id, url, domain, text_id, status, last_error, answers, answer_ids."""
        if u.empty:
            return pd.DataFrame(columns=["page_id", "url", "domain", "text_id", "status", "last_error", "answers",
                                         "answer_ids"])
        return u.groupby("page_id").agg(
            url=("url", "first"), domain=("domain", "first"), text_id=("text_id", "first"),
            status=("status", "first"), last_error=("last_error", "first"), answers=("answer_id", "nunique"),
            answer_ids=("answer_id", lambda r: sorted(set(r)))).reset_index()

    def brands_on(self, vid):
        return self._on.get(vid, self.named.iloc[0:0])

    def names_us(self, vid):
        return vid in self._us

    def found(self, vid, record):
        """What the analysis found on a page text, in one record: rows of position, field, value."""
        return self._found.get((vid, record), self.fields.iloc[0:0])

    def page_field(self, vid, record, field):
        r = self.found(vid, record)
        return r.loc[r["field"] == field, "value"].tolist()

    def facts(self, vid):
        if vid is None or pd.isna(vid) or int(vid) not in self.versions.index:
            return "not fetched"
        v = self.versions.loc[int(vid)]
        named = self.brands_on(vid)["brand"].tolist()
        dated = _dated(v)
        return " · ".join(x for x in (
            v["page_type"], f"{int(v['words']):,} words" if pd.notna(v["words"]) else None,
            f"dated {dated}" if dated else "no date found",
            "names " + ", ".join(named[:5]) + (" …" if len(named) > 5 else "") if named else "names no tracked brand")
            if x)

    def action(self, key, subject, subject_key, title, answer_ids, gap, detail, type_, facts="", **extra):
        ans = [self._by_id[i] for i in sorted(set(answer_ids))]
        weights = {a.prompt_id: a.weight for a in ans}
        weight = sum(weights.values()) / len(weights) if weights else 1.0
        influence = len(ans) / len(self.answers) if len(self.answers) else 0.0
        lever = float(self.s["levers"][key])
        return {"id": hashlib.sha1(f"{key}|{subject_key}".encode()).hexdigest()[:12], "rule": key, "type": type_,
                "subject": subject, "title": title, "detail": detail, "facts": facts,
                "weight": round(weight, 3), "influence": round(influence, 3), "gap": round(gap, 3), "lever": lever,
                "score": round(weight * influence * gap * lever, 4),
                "prompts": sorted({int(a.number) for a in ans}), "engines": sorted({a.engine for a in ans}),
                "answer_ids": [int(a.answer_id) for a in ans], "answers": len(ans),
                "page_id": None, "url": None, "domain": None, "prompt_id": None, "number": None, "engine": None,
                **extra}

    def page_action(self, key, p, title, gap, detail, type_):
        return self.action(key, "page", p["url"], title, p["answer_ids"], gap, detail, type_,
                           facts=self.facts(p["text_id"]), page_id=int(p["page_id"]), url=p["url"],
                           domain=p["domain"])

    def third_party_pages(self, skip=()):
        """Third-party pages (not a reseller of ours, nor of a role in `skip`) used by ≥ min_answers answers,
        fetched."""
        u = self.pages[(self.pages["owner"] == "third_party") & ~self.pages["domain_role"].isin(skip)
                       & ~self.pages["our_reseller"]]
        g = self.by_page(u)
        return g[(g["answers"] >= self.s["min_answers"]) & g["text_id"].notna()]

    def first_named(self):
        """{answer_id: the first tracked brand named, other than us} and the answers naming us."""
        h = self.hits[self.hits["kind"] != "us"]
        first = dict(zip(*h.loc[h["first_pos"] == 1, ["answer_id", "brand"]].T.values)) if len(h) else {}
        return first, set(self.hits.loc[self.hits["kind"] == "us", "answer_id"])


def _dated(v):
    """A version's latest date found in the page (modified, else published), or None."""
    return next((str(x) for x in (v["modified"], v["published"]) if isinstance(x, str) and x), None)


def _answers(n):
    return f"{n} answer{'s' if n != 1 else ''}"


def _us_label(ctx):
    return basis.us(ctx.f) if ctx.f.perspective else "our brands"


# ---- The rules ------------------------------------------------------------------------------------------------------

@rule("get_onto_page")
def get_onto_page(ctx):
    out = []
    for _, p in ctx.third_party_pages(skip=NOT_REACHABLE).iterrows():
        if ctx.names_us(p["text_id"]):
            continue
        b = ctx.brands_on(p["text_id"])
        comp = b.loc[b["kind"] == "competitor", "brand"].tolist()
        out.append(ctx.page_action(
            "get_onto_page", p, f"Get onto {p['domain']}",
            min(MAX_COMPETITORS_GAP, 1 + 0.1 * len(comp)) if len(b) else NO_BRAND_GAP,
            f"Used by {_answers(p['answers'])}; names " + (", ".join(comp) if comp else "no competitor")
            + f", not {_us_label(ctx)}.", "earned"))
    return out


@rule("lift_on_page")
def lift_on_page(ctx):
    head, weak = ctx.declared.get("headline"), _weak(ctx.report, "headline")
    if not head or not weak:
        return []
    out = []
    for _, p in ctx.third_party_pages().iterrows():
        value = next((v for v in ctx.page_field(p["text_id"], head["record"], head["field"]) if v in weak), None)
        if value is not None and ctx.names_us(p["text_id"]):
            out.append(ctx.page_action(
                "lift_on_page", p, f"Lift us on {p['domain']}", WEAK_GAP,
                f"Used by {_answers(p['answers'])}; names us only weakly ({head['name']} = {value}).", "earned"))
    return out


@rule("counter_risk")
def counter_risk(ctx):
    if not (r := ctx.declared.get("risks")):
        return []
    enum, quote = r["enum"], ctx.report["risks"].get("quote")
    out = []
    for _, p in ctx.third_party_pages().iterrows():
        items = {}
        for x in ctx.found(p["text_id"], r["record"]).sort_values("position").itertuples():
            if isinstance(x.value, str):
                items.setdefault(x.position, {}).setdefault(x.field, x.value)
        items = [x for x in items.values() if enum in x]
        if not items:   # none listed, or read by a version with another schema
            continue
        named = sorted({x[enum] for x in items})
        risks = [f"{x[enum]}: “{x.get(quote, '')}”" for x in items] if quote else named
        out.append(ctx.page_action(
            "counter_risk", p, f"Counter {', '.join(named)} on {p['domain']}", 1.0,
            f"Used by {_answers(p['answers'])}; raises " + "; ".join(risks), "earned"))
    return out


@rule("displace_competitor")
def displace_competitor(ctx):
    first, named_us = ctx.first_named()
    u = ctx.pages[ctx.pages["owner"] == "competitor"]
    u = u[[first.get(r) == b and r not in named_us for r, b in zip(u["answer_id"], u["domain_brand"])]]
    out = []
    for _, p in ctx.by_page(u).iterrows():
        if p["answers"] < ctx.s["min_answers"]:
            continue
        brand = u.loc[u["page_id"] == p["page_id"], "domain_brand"].iloc[0]
        out.append(ctx.page_action(
            "displace_competitor", p, f"Answer what {brand}'s page answers", 1.0,
            f"Cited by {p['answers']} answers that name {brand} first and don't name {_us_label(ctx)}.",
            "competitor_copy"))
    return out


@rule("own_the_source")
def own_the_source(ctx):
    _, named_us = ctx.first_named()
    cited = set(ctx.uses.loc[ctx.uses["owner"] == "ours", "answer_id"])   # as cited: the domain citation rate's
    ours = ctx.pages[ctx.pages["owner"] == "ours"]
    out = []
    a = ctx.answers.assign(named=ctx.answers["answer_id"].isin(named_us),
                           cited=ctx.answers["answer_id"].isin(cited))
    for (pid, engine), g in a.groupby(["prompt_id", "engine"]):
        if g["named"].sum() < ctx.s["min_answers"] or 2 * g["named"].sum() < len(g) or g["cited"].any():
            continue
        elsewhere = ours[(ours["prompt_id"] == pid) & (ours["engine"] != engine)]
        number = int(g["number"].iloc[0])
        out.append(ctx.action(
            "own_the_source", "prompt", f"{pid}|{engine}", f"#{number} on {engine}: make our site the source",
            g["answer_id"].tolist(), 1.0,
            f"Names {_us_label(ctx)} in {int(g['named'].sum())} of {len(g)} answers, cites none of our sites"
            + (f"; cited for this prompt on {', '.join(sorted(set(elsewhere['engine'])))}: "
               + ", ".join(sorted(set(elsewhere["url"]))[:3]) if len(elsewhere) else "") + ".",
            "refresh" if len(elsewhere) else "publish", prompt_id=int(pid), number=number,
            engine=engine, facts=ctx.texts.get(pid, "")))
    return out


@rule("strengthen_page")
def strengthen_page(ctx):
    st, weak = ctx.declared.get("stances"), _weak(ctx.report, "stances")
    cutoff = (date.fromisoformat(ctx.f.window.end) - timedelta(days=round(ctx.s["stale_months"] * 30.44))).isoformat()
    out = []
    for _, p in ctx.by_page(ctx.pages[ctx.pages["owner"] == "ours"]).iterrows():
        vid = p["text_id"]
        if pd.isna(vid) or int(vid) not in ctx.versions.index:
            continue
        v = ctx.versions.loc[int(vid)]
        reasons, missing = [], []
        if st:
            rows = ctx.found(vid, st["record"])
            rows = rows[rows["field"].astype(str).str.endswith(f".{st['enum']}")]
            missing = sorted(f"{x.split('.')[0]} ({val})" for x, val in zip(rows["field"], rows["value"])
                             if val in weak)
            if missing:
                reasons.append("values not conveyed: " + ", ".join(missing))
        dated = _dated(v)
        if dated and dated < cutoff:
            reasons.append(f"dated {dated}, over {ctx.s['stale_months']} months old")
        if v["question_headings"] == 0:
            reasons.append("no question headings")
        if reasons:
            out.append(ctx.page_action("strengthen_page", p, f"Strengthen {p['url']}", min(1.0, 0.5 + 0.1 * len(missing)),
                                       f"Used by {_answers(p['answers'])}; " + "; ".join(reasons) + ".", "refresh"))
    return out


@rule("fix_broken_page")
def fix_broken_page(ctx):
    g = ctx.by_page(ctx.pages[ctx.pages["owner"] == "ours"])
    return [ctx.page_action("fix_broken_page", p, f"Fix {p['url']}", 1.0,
                            f"Used by {_answers(p['answers'])}; our fetch got `{p['status']}`"
                            + (f" ({str(p['last_error'])[:120]})" if p["last_error"] else "") + ".", "refresh")
            for _, p in g[g["status"].isin(BROKEN)].iterrows()]


@rule("seo_gap")
def seo_gap(ctx):
    if ctx.f.engines is not None and seo.ENGINE not in ctx.f.engines:
        return []
    s = seo.searches(ctx.con, basis.every_prompt(ctx.f), ctx.s["organic_top"])
    s = s[s["answer_id"].isin(ctx.answers["answer_id"])]   # answered, non-branded (the perspective's)
    out = []
    for pid, g in s.groupby("prompt_id"):
        ranks = int((g["in_top"] & ~g["cited"]).sum())
        cited = int((g["cited"] & ~g["in_top"]).sum())
        if ranks + cited < ctx.s["min_answers"] or 2 * (ranks + cited) < len(g):
            continue
        number = int(g["number"].iloc[0])
        what = "ranks on Google, not cited in the AI Overview" if ranks >= cited else "cited, not ranking on Google"
        out.append(ctx.action(
            "seo_gap", "prompt", f"{pid}|{seo.ENGINE}", f"#{number}: {what}", g["answer_id"].tolist(), 1.0,
            f"Of {len(g)} AI Overviews: {ranks} with our site in the organic top {ctx.s['organic_top']} but not "
            f"cited, {cited} citing us while we don't rank.", "refresh", prompt_id=int(pid),
            number=number, engine=seo.ENGINE, facts=ctx.texts.get(pid, "")))
    return out


@rule("reseller_cited")
def reseller_cited(ctx):
    u = ctx.uses[ctx.uses["our_reseller"]]
    out = []
    for domain, g in u.groupby("domain"):
        ids = sorted(set(g["answer_id"]))
        out.append(ctx.action(
            "reseller_cited", "domain", domain, f"Reseller cited: {domain}", ids, 1.0,
            f"Resells {', '.join(sorted(set(g['domain_brand'])))}; used by {len(ids)} answers: "
            + ", ".join(sorted(set(g["url"]))[:3]) + ".", "earned", domain=domain))
    return out


# ---- The list -------------------------------------------------------------------------------------------------------

COLUMNS = ["id", "rule", "type", "subject", "title", "detail", "facts", "score", "weight", "influence", "gap", "lever",
           "prompts", "engines", "answers", "answer_ids", "page_id", "url", "domain", "prompt_id", "number", "engine"]


def actions(con, f):
    """Every action of the window, best score first (COLUMNS), none of a rule whose lever is 0. attrs: `analysis`, the
    one the page rules read, or None; `rules_off`, the rules that are off and why (rules_off())."""
    ctx = Context(con, f)
    rows = [a for key, fn in RULES.items() if ctx.s["levers"][key] for a in fn(ctx)]
    df = pd.DataFrame(rows, columns=COLUMNS) if rows else pd.DataFrame(columns=COLUMNS)
    df = df.astype({"page_id": "Int64", "prompt_id": "Int64", "number": "Int64"})
    df = df.sort_values(["score", "title"], ascending=[False, True], ignore_index=True)
    df.attrs.update(analysis=ctx.analysis, rules_off=rules_off(con, f))
    return df


def evidence(con, answer_ids, page_id=None, domain=None):
    """The answers behind an action: answer_id, collected_on, engine, number, prompt, brands (in order), and for a page
    or domain subject the answer text the engine attributes to it (`backs`) and the URL cited."""
    ids = [int(r) for r in answer_ids]
    page_id = None if page_id is None or pd.isna(page_id) else int(page_id)
    domain = None if domain is None or pd.isna(domain) else domain
    df = frame(con, "SELECT a.answer_id, a.due_at AS collected_on, a.engine, p.number, p.text AS prompt "
                    "FROM current_answers a JOIN prompts p ON p.id = a.prompt_id "
                    f"WHERE a.answer_id IN ({_in(ids)}) ORDER BY a.due_at DESC, a.engine, p.number", ids)
    df["collected_on"] = df["collected_on"].map(schedule.shown(con))
    named = frame(con, "SELECT m.answer_id, b.name FROM mentions m JOIN brands b ON b.id = m.brand_id "
                       f"WHERE m.answer_id IN ({_in(ids)}) ORDER BY m.answer_id, m.first_pos", ids)
    order = named.groupby("answer_id")["name"].agg(", ".join) if len(named) else pd.Series(dtype=str)
    df["brands"] = df["answer_id"].map(order).fillna("")
    if page_id is None and domain is None:
        return df
    where = ("COALESCE(pg.alias_of, pg.id) = ?", page_id) if page_id is not None else ("pg.domain = ?", domain)
    src = frame(con, "SELECT s.answer_id, s.url, q.text FROM sources s "
                     "JOIN pages pg ON pg.id = s.page_id "
                     "LEFT JOIN quotes q ON q.source_id = s.id AND q.kind = 'answer' "
                     f"WHERE {where[0]} AND s.role = 'cited' AND s.answer_id IN ({_in(ids)})",
                [where[1], *ids])
    g = src.groupby("answer_id").agg(url=("url", "first"),
                                       backs=("text", lambda t: " … ".join(x for x in t if isinstance(x, str) and x)))
    return df.merge(g, left_on="answer_id", right_index=True, how="left")
