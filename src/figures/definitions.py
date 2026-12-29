"""What every figure means: the one source of the dashboard's tooltips and of its Methodology page. Plain
data, no Streamlit; the numbers a rule uses come from its module. Each entry has a `name`, a `short` text (a tooltip:
one or two sentences) and a `full` text (Markdown, for the Methodology page); metrics also say what they count
(numerator, denominator, prompts). setup_text() is the sentence saying that our own set-up changed, for the page and
the MCP server.

Keys of METRICS match figures.metrics.METRICS; keys of RULES match the action rules (step 5). A test checks
that every metric and rule has an entry, so a new figure can't ship without its definition.
"""
from dataclasses import dataclass

import config
from figures import actions, stats


@dataclass(frozen=True)
class Definition:
    name: str
    short: str
    full: str
    numerator: str = ""
    denominator: str = ""
    prompts: str = ""


NON_BRANDED = "non-branded"
ENGINE_NAMES = {"chatgpt": "ChatGPT", "gemini": "Gemini", "google_ai_overview": "Google AI Overview",
                "google_ai_mode": "Google AI Mode"}
# What the settings say of the collection, for the texts below and the MCP server's (mcpserver/descriptions.py).
ENGINES = ", ".join(ENGINE_NAMES.get(e, e) for e in config.ENGINES)
SAMPLES = "one sample" if config.SAMPLES_PER_PROMPT == 1 else f"{config.SAMPLES_PER_PROMPT} samples"

METRICS = {
    "ai_answer_rate": Definition(
        "AI answer rate",
        "Share of searches where the engine gave an AI answer. Mostly Google: no AI Overview shown.",
        "How often an engine answers at all. Google often shows no AI Overview; ChatGPT and Gemini nearly always "
        "answer. Replies that failed or can't be read are not counted: they say nothing about the engine.",
        "replies with an answer", "replies read: with an answer or without", "all (branded included)"),
    "visibility": Definition(
        "Visibility",
        "Share of AI answers to non-branded prompts that name the brand. 'Our brands' = any of ours, once.",
        "The headline presence figure. An answer counts for a brand when our text search finds the brand in it and "
        "the match wasn't confirmed by hand as a false one (e.g. another business with the same name; an LLM "
        "analysis's flag alone changes nothing). For 'Our brands' an answer counts when any of our brands is named. "
        "Prompts naming one of our brands are left "
        "out: they would name us by construction.",
        "answered answers naming the brand (confirmed false matches excluded)", "answered answers", NON_BRANDED),
    "first_mention": Definition(
        "First-mention rate",
        "Share of AI answers to non-branded prompts where the brand is the first tracked brand named.",
        "Order matters in AI answers: the first brand named is the one readers see first. Positions come from the "
        "text search (first match in the answer), confirmed false matches left out.",
        "answered answers whose first tracked brand is the brand", "answered answers", NON_BRANDED),
    "visibility_all_searches": Definition(
        "Visibility over all searches",
        "Share of non-branded searches whose AI answer names the brand, those without an AI answer counted as a miss.",
        "Visibility asks how often an AI answer names the brand; this one, how often someone who searched saw it named. "
        "The two differ where Google often shows no AI Overview. Replies that failed or can't be read are not counted.",
        "answered answers naming the brand", "replies read: with an answer or without", NON_BRANDED),
    "share_of_voice": Definition(
        "Share of voice",
        "The brand's share of all brand mentions in non-branded answers (each brand counted once per answer).",
        "Each answer contributes one mention unit per brand it names: our brands together count as one unit, each "
        "competitor as one. Share of voice = the brand's units ÷ all units. It falls when competitors are named "
        "more, even if our visibility stays the same. No interval and no change arrow: the units are not independent "
        "(several per answer), so a binomial interval would be too narrow.",
        "answers naming the brand", "answers naming us (once) + Σ competitors of answers naming each", NON_BRANDED),
    "headline_rate": Definition(
        "Headline rate",
        "Of the answers the analysis reads, the share with its headline value (e.g. of the answers naming our brand, "
        "those where it is the key recommendation).",
        "Set per analysis in its report settings (field, value, label). An analysis with trigger brands reads "
        "only the answers naming them, so its rate is out of those, not out of every answer; one that runs on every "
        "answer has them all as its base. Only analysed answers count, and the coverage line says how many are not, "
        "and why. Shown only under a perspective the analysis is about (Perspective). LLM figures carry 'not yet "
        "evaluated' until a published eval run reports agreement for the field.",
        "analysed answers with the headline value",
        "analysed answers: those naming the analysis's brand, or all when it runs on every answer",
        NON_BRANDED),
    "domain_citation_rate": Definition(
        "Domain citation rate",
        "Share of AI answers citing sources that cite at least one of our sites.",
        "Whether the engines use our own sites as sources (from a perspective: that brand's official sites, not our "
        "other brands'). Only "
        "cited pages count: those a source mark or a link in the answer points to, not those the engine only lists.",
        "answers citing one of our sites", "answers citing any site", NON_BRANDED),
    "citation_share": Definition(
        "Citation share",
        "Our sites' share of all cited sites (a site counts once per answer).",
        "Like share of voice, for sources: of every site cited across answers, how many are ours (from a perspective: "
        "that brand's). No interval and no change arrow, for the same reason as share of voice.",
        "Σ our cited sites", "Σ cited sites", NON_BRANDED),
    "brand_supporting_citation_rate": Definition(
        "Brand-supporting citation rate",
        "Share of answers that cite a page naming one of our brands.",
        "Whether the pages engines rely on talk about us, whoever owns them. A cited page counts when "
        "the text it was read with (the page as fetched for that answer) names one of our brands (from a perspective: "
        "that brand), a match confirmed as false on Data quality left out. Pages not fetched yet never count, so the "
        "figure reads low until the scraper has fetched the cited pages.",
        "answers citing a page that names one of our brands",
        "answers citing any page", NON_BRANDED),
    "site_citation_rate": Definition(
        "Site citation rate",
        "Share of AI answers citing sources that cite a given site.",
        "How much the engines rely on one site, whoever owns it. A site counts as it is cited, its subdomains apart, once "
        "per answer.",
        "answers citing the site", "answers citing any site", NON_BRANDED),
    "page_citation_rate": Definition(
        "Page citation rate",
        "Share of AI answers citing sources that cite a given page.",
        "As the site citation rate, for one page. A page counts under its main address, whichever of its addresses is "
        "cited.",
        "answers citing the page", "answers citing any page", NON_BRANDED),
    "organic_top_rate": Definition(
        "Organic top rate",
        "Share of Google searches with one of our sites in the first organic results.",
        "How often our site (from a perspective: that brand's) ranks in Google's organic top N (action setting "
        "`organic_top`) for the searches the AI Overview engine makes. Organic results only, never added to citations.",
        "searches with our site in the organic top N", "searches read, with an AI Overview or without", NON_BRANDED),
    "cited_when_ranking": Definition(
        "Cited when ranking",
        "Where our site is in Google's first organic results: the share of AI Overviews citing it.",
        "Whether ranking brings the citation. Read it beside **Cited when not ranking**: close figures mean that the AI "
        "Overview picks its sources without much regard to the ranking.",
        "AI Overviews citing one of our sites", "AI Overviews of searches with our site in the organic top N", NON_BRANDED),
    "cited_when_not_ranking": Definition(
        "Cited when not ranking",
        "Where our site is not in Google's first organic results: the share of AI Overviews citing it.",
        "Citations that ranking doesn't explain. The counterpart of **Cited when ranking**.",
        "AI Overviews citing one of our sites", "AI Overviews of searches without our site in the organic top N",
        NON_BRANDED),
}

TERMS = {
    "window": Definition(
        "Window",
        "The weeks the figures are read over: 4 ISO weeks (Monday–Sunday) ending with the chosen week, by default.",
        f"A collection takes {SAMPLES} per prompt and engine, so a single one is too small to read. "
        "Figures use rolling windows (4 weeks by default) and compare a window with the previous one of the same "
        "length; there are no week-on-week claims. A week is the ISO week of the collection's date. A collection still "
        "under way is in no figure."),
    "wilson": Definition(
        "95% interval",
        "The range the true rate is likely in (95% Wilson interval): narrow with many answers, wide with few.",
        "AI answers vary from one collection to the next, so a rate measured on a few hundred answers is an estimate. The "
        "Wilson score interval gives the range that contains the true rate 95% of the time; it behaves well near 0% "
        "and 100% and with small n. Shown as ± or as bands on charts. **It is optimistic:** it treats every answer as "
        "independent, but the same prompt on the same engine answers alike from week to week, so the true "
        "uncertainty is wider than shown, most for figures resting on a few prompts. Share of voice and citation "
        "share have no interval: they count several units per answer."),
    "change": Definition(
        "Change arrow",
        "▲/▼ only when the change from the previous window is statistically significant "
        f"(p < {stats.ALPHA}).",
        "A two-proportion z-test of this window against the previous one. No arrow = the difference is within what "
        f"chance alone would give, or one of the windows has fewer than {stats.MIN_N} answers. Like the interval, the "
        "test treats answers as independent (they are clustered by prompt and engine), so it calls some changes "
        f"significant that are not. And at p < {stats.ALPHA}, one test in {round(1 / stats.ALPHA)} shows an arrow by "
        "chance: the all-brands table therefore shows the arrow for us only. Share of voice and citation share get "
        "no arrow. When a prompt or an engine was in some of the two windows' collections but not in all, a line "
        "under the Overview's tiles and under its brand table says so: part of a change can come from that. The line "
        "changes neither the figure nor the arrow, and doesn't say how much of a change comes from it. It covers "
        "prompts, engines and, for the headline rate, the prompts its analysis was on for; not a changed country, "
        "another number of answers per prompt, an edited prompt text or a new version of an analysis."),
    "small_n": Definition(
        "Small sample",
        f"Fewer than {stats.MIN_N} answers: greyed out, no arrow.",
        f"Below {stats.MIN_N} answers an interval is too wide to read a rate from; the cell is greyed and gets no "
        "arrow."),
    "perspective": Definition(
        "Perspective",
        "Whose figures 'us' are, sites, SEO and actions included: our brands as one, or a single brand of ours. The "
        "dashboard opens on the instance's default perspective (setting `perspective`), our brands as one when it "
        "has none.",
        "With **our brands as one**, an answer counts for us when it names any of our brands (kind own or "
        "own_property), once; non-branded prompts are those naming none of them. Our sites are the official sites of "
        "all of them. With **one brand**, 'us' is that brand alone: visibility and first mention are its own, share "
        "of voice sets it against the competitors only (our other brands left out), our sites are that brand's "
        "official sites (another brand of ours has its sites in a group of their own, 'our other brands', neither "
        "ours nor a third party's), a page names us when it names that brand, SEO vs AI and Actions read that "
        "brand's sites and pages, and the non-branded prompts are those that don't name that brand (so a prompt "
        "naming our main brand counts as non-branded for a sister brand). LLM figures are shown only under a "
        "perspective their analysis is about (an analysis of how content presents our main brand: our brands as one, "
        "or that brand): under another brand, its non-branded prompts would include those naming the main brand, "
        "where it is the main recommendation by construction. An instance can set the perspective the dashboard and "
        "the MCP server open on (Configuration › Brands); readers can still switch, to our brands as one too."),
    "us": Definition(
        "Our brands",
        "All brands of kind own or own_property counted as one: an answer naming two of ours counts once.",
        "The KPIs read 'us' as the group; tables show each of our brands too. Kinds are set in Configuration › "
        "Brands."),
    "non_branded": Definition(
        "Non-branded prompts",
        "Prompts that don't name us (one of our brands; from a perspective, that brand); brand metrics use only "
        "these. Branded prompts are read apart, never pooled with them.",
        "A prompt is branded when the patterns of our brands, or of the perspective's brand, match its text. Branded "
        "prompts are read only where they are asked for: the brand description block of the Perception page, the "
        "'Prompts' choice of the Analysis explorer, Examples and Prompts, and `prompts: branded` in the MCP server's "
        "get_analysis and get_examples. The two are never pooled: an answer to a prompt naming us names us by "
        "construction."),
    "answered": Definition(
        "Answered",
        "A reply that holds an AI answer.",
        "What a question gives: `answered`, `no_answer` (Google showed no AI Overview), `unreadable` (a reply came back "
        "and no answer can be read from it) or `failed` (nothing usable came back, after every attempt). Only answers "
        "are searched for brands."),
    "false_match": Definition(
        "False match",
        "A brand our text search found that an LLM analysis says is something else (e.g. a namesake elsewhere): an "
        "alert to review on Data quality. Only a confirmed one leaves the figures.",
        "Analyses with a false-match field flag the brands found by the text search that they think are not the brand "
        "meant. A flag changes nothing by itself; once confirmed by hand (Data quality), the brand is left out of that "
        "answer's or page's mentions (visibility, pages naming us, the gap matrix, the action rules), the brands after "
        "it move up, and the item leaves the analysis's figures and coverage."),
    "coverage": Definition(
        "Coverage",
        "Which answers need the analysis (those naming its brand, or all when it runs on every answer) and how far they "
        "are: done, under way, failed.",
        "An answer needs an analysis when its prompt had it switched on as the answer came in and its trigger selects "
        "it: it names one of the analysis's brands (a match confirmed as false on Data quality doesn't count), or the "
        "analysis runs on every answer. Pages: the texts the citations were read with that are long enough and, with "
        "trigger brands, name one. The figures read one output per answer or page: that of the version made current "
        "last, or the one set by hand. After a change of the analysis, those from before it keep the output they have, "
        "and the line says how many are of an earlier version, or were made before the answer or page was read as it "
        "is now."),
    "not_evaluated": Definition(
        "Not yet evaluated",
        "This LLM field hasn't been checked on the test cases for the analysis's current version: read with care.",
        "Each analysis has test cases (analyses/<name>/eval/: known edge cases with the outcome we expect). "
        "`llm_analysis.py --eval` scores a prompt on them, and a published run (setting eval.<analysis>) gives each "
        "field its pass rate (Data quality). A new version of the analysis (a prompt change) needs a new run."),
    "provider": Definition(
        "Data source",
        "The scraping provider whose answers are shown. Providers are never mixed in one figure.",
        "Oxylabs is the main provider, Bright Data a backup; each collects its own answers."),
    "engine": Definition(
        "Engines",
        f"{ENGINES}.",
        f"Answers are collected through the providers as a user in {', '.join(config.LOCATIONS)}, {SAMPLES} per prompt "
        "and engine in each collection."),
    "action_score": Definition(
        "Action score",
        "Prompt weight × reach × brand gap × lever weight: how much the action could move, for ranking only.",
        "Each action's score multiplies four inputs. **Prompt weight**: the mean weight of the target prompts "
        "(Configuration › Prompts; default 1). **Reach**: the window's non-branded answers behind the action (citing "
        "the page or domain, or the prompt × engine's answers) ÷ all the window's non-branded answers, so a page used "
        "across many prompts outranks one used once. **Brand gap**: how much is missing for us (per rule). **Lever "
        "weight**: how much the kind of action tends to move answers (per rule, in the `actions` setting); 0 turns the "
        "rule off. Scores rank actions within a window; they are not a forecast."),
    "action_type": Definition(
        "Action type",
        "earned: get third-party sites to name or cite us; refresh: improve a page of ours; publish: write a new "
        "page; competitor_copy: answer what a competitor's page answers.",
        "The kind of work an action asks for, to route it to the right team."),
    "type_group": Definition(
        "Domain type group",
        "The kind of site, in the groups this instance declares; official and reseller sites are shown by owner.",
        "Groups of the site types that domains are labelled with. The types and their groups are the instance's own "
        "(Configuration › Site types)."),
}

RULES = {
    "get_onto_page": Definition(
        "Get onto a page",
        "A third-party page the answers use that doesn't name us: get us onto it (PR, partnership, an update request).",
        "Fires for a third-party page (not a site of our other brands, not a reseller of ours, not an institution "
        "such as a government office) cited by at least `min_answers` of the window's non-branded answers, fetched, "
        "whose text names none of our brands (from the perspective: that brand). Brand gap: 1 + 0.1 per "
        f"competitor the page names (max {actions.MAX_COMPETITORS_GAP}); {actions.NO_BRAND_GAP} when it names no "
        "tracked brand (it may be off-topic). Type: earned. Verify with the brand-supporting citation rate on the "
        "target prompts."),
    "lift_on_page": Definition(
        "Lift us on a page",
        "A third-party page the answers use that names us only weakly: ask for a fuller mention.",
        "As *Get onto a page*, but the page names us and its LLM analysis gives the headline field a value that the "
        "analysis's report settings call weak (`headline.weak`; none: the rule is off). Brand gap "
        f"{actions.WEAK_GAP}. Type: earned. Verify with the headline rate on the target prompts."),
    "counter_risk": Definition(
        "Counter a risk",
        "A third-party page the answers use that raises a soft risk about us (price, quality, delays…): answer it.",
        "As *Get onto a page*, but the page's LLM analysis lists at least one risk, in the list its report settings "
        "name (`risks`; none: the rule is off). One action per page, with every risk and, where the analysis has one, "
        "its quote. Brand gap 1. Type: earned. Verify with the risk's occurrence in answers."),
    "displace_competitor": Definition(
        "Displace a competitor page",
        "A competitor's own page cited in answers that name that competitor first and don't name us.",
        "Fires for a page on a competitor's official site, cited in at least `min_answers` non-branded "
        "answers whose first tracked brand is that competitor and which don't name us. Brand gap 1. Type: "
        "competitor_copy (answer the same question on our site). Verify with visibility on the target prompts."),
    "own_the_source": Definition(
        "Make our site the source",
        "A prompt × engine where answers name us but never cite our sites: make our page the one they cite.",
        "Fires for a non-branded prompt on one engine when at least `min_answers` of its window answers, and at "
        "least half of them, name us, and none cites one of our sites (from a perspective: that brand's), by the "
        "address cited. Type: refresh when a page of ours is cited for the same prompt on another engine (improve "
        "that page), else publish. Brand gap 1. Verify with the domain citation rate on the prompt."),
    "strengthen_page": Definition(
        "Strengthen our page",
        "A page of ours the answers use that is weak: brand values missing, old, or no question headings.",
        "Fires for a page on one of our sites (from a perspective: that brand's), cited by the window's answers and "
        "fetched, when its LLM analysis gives any brand value a stance that its report settings call weak "
        "(`stances.weak`; none: this part is off), or its latest date (modified, else published) is over `stale_months` "
        "old, or it has no question headings (answer engines favour Q&A structure). Brand gap 0.5 + 0.1 per value "
        "missing (max 1). Type: refresh. Verify with the headline rate and the value stances."),
    "fix_broken_page": Definition(
        "Fix a broken page",
        "A page of ours the answers cite that our fetch found gone, failing or blocked.",
        "Fires for a page on one of our sites (from a perspective: that brand's), cited by the window's answers, "
        "whose fetch status is `gone`, `failed` or `blocked`. Brand gap 1. Type: refresh. Verify: the page fetched "
        "`ok` and still cited."),
    "seo_gap": Definition(
        "Close an SEO gap",
        "A prompt where Google ranks our site but its AI Overview doesn't cite it, or the reverse.",
        "Fires for a non-branded prompt when at least `min_answers` of its window AI Overviews, and at least half, "
        "have our site (from a perspective: that brand's) in the organic top `organic_top` without citing it (or "
        "cite it while we don't rank). Brand gap 1. Type: refresh. Verify with the domain citation rate in AI "
        "Overviews."),
    "reseller_cited": Definition(
        "Reseller cited",
        "A site reselling what we sell is cited in answers: push for our own site to be cited instead.",
        "Fires for a domain labelled as a reseller of one of our brands (from a perspective: of that brand), cited "
        "by at least one non-branded answer. Brand gap 1. Type: earned. Verify with its citations."),
}


def tooltip(key):
    """The short text of a metric or term (for `help=`)."""
    d = METRICS.get(key) or TERMS.get(key) or RULES.get(key)
    if d is None:
        raise KeyError(f"no definition for {key!r}: add it to figures/definitions.py")
    return d.short


MAX_PROMPT_GROUPS = 5   # setup_text(): prompts are grouped by the number of collections they were in


def setup_text(changes, key):
    """windows.setup_changes() of metric `key` as a sentence (Markdown), or None when there is nothing to say."""
    if not changes:
        return None
    total, groups = changes["collections"], {}
    for p in changes["prompts"]:
        groups.setdefault(p["collections"], []).append(p["number"])
    verb = "analysed" if key == "headline_rate" else "asked"
    parts = [f"{_prompts(numbers)} {verb} in {k} of {total} collections" for k, numbers in groups.items()]
    if more := sum(len(numbers) for numbers in list(groups.values())[MAX_PROMPT_GROUPS:]):
        parts = [*parts[:MAX_PROMPT_GROUPS], f"and {more} more prompt{'' if more == 1 else 's'}"]
    parts += [f"{ENGINE_NAMES.get(e['engine'], e['engine'])} answered in {e['collections']} of {total} collections"
              for e in changes["engines"]]
    return (f"**Our own set-up changed between these two windows:** {'; '.join(parts)}. "
            "Part of a change can come from that.")


def _prompts(numbers):
    """'prompt #3 was', 'prompts #3, #14 to #18 were': three neighbours or more as a range."""
    ranges = []
    for n in sorted(numbers):
        if ranges and n == ranges[-1][1] + 1:
            ranges[-1][1] = n
        else:
            ranges.append([n, n])
    text = ", ".join(f"#{a} to #{b}" if b - a > 1 else f"#{a}, #{b}" if b > a else f"#{a}" for a, b in ranges)
    return f"prompt {text} was" if len(numbers) == 1 else f"prompts {text} were"
