"""What Claude reads to choose a tool and explain a figure: the server's instructions and each tool's description.
The metric and term texts come from dashboard/definitions.py, so they are the dashboard's."""
import config
from accounts.roles import READ
from dashboard import definitions
from dashboard.queries import metrics as m


def _metrics():
    return "\n".join(f"- {k}: {d.short} (numerator: {d.numerator}; denominator: {d.denominator}; prompts: "
                     f"{d.prompts})" for k, d in sorted(definitions.METRICS.items()) if k in m.METRICS)


INSTRUCTIONS = f"""Read-only access to this instance's AI visibility tracking data: AI answers
({definitions.ENGINES}) to a fixed set of prompts, asked as a user in {", ".join(config.LOCATIONS)}
on a schedule (get_overview: `collect_every`), with the brands they name, the sources they cite and LLM analyses
of them. The figures are the tracking dashboard's own, computed with its definitions.

How to read the figures:
- {definitions.TERMS['window'].short} Every window tool says the window and filters it used: state them.
- {definitions.TERMS['wilson'].short} `lo`/`hi` are that interval; `k` of `n` the counts. It treats answers as
  independent, so it is narrower than the true uncertainty. Share of voice and citation share have none (null) and
  no `change`: they count several units per answer.
- {definitions.TERMS['change'].short} `change` is 'up'/'down' only then; `small` = {definitions.TERMS['small_n'].short}
  When `setup_changes` isn't null, say it with the change.
- Headline figures leave out branded prompts (those naming us) and answers without an AI answer
  (Google showed no AI Overview). get_analysis and get_examples read the branded ones instead with
  `prompts: "branded"` (`filters.prompts` says which): never compare or pool the two.
- LLM analysis fields say whether they were evaluated; 'not yet evaluated' means their accuracy is unknown.
- "Our brands" (us) = any of our brands, counted once per answer, unless the instance sets a default perspective
  (get_overview `default_perspective`): then "us" is that brand unless you pass `perspective`. Every window tool's
  `filters.us`, and `us` in list_prompts, get_page and get_answer, say whose figures they are: state it.
- A site's `owner` is ours, competitor, third_party or, under one brand, our_other_brands: a sister brand's own site,
  neither ours nor a third party's.

Start with get_overview; use get_definitions for the full text of a metric or term; get_examples and get_answer show
the answers behind a figure. Don't present a figure with a small n or a wide interval as a finding."""

TOOLS = {
    "get_overview": "What is tracked and collected: prompts, our brands and competitors, engines, providers with "
                    "their first and last ended collection, `under_way` (a collection the figures don't count yet: "
                    "say so), the default window and perspective, how often it collects "
                    "(`collect_every`), the last and next collection (`next_collection`: a time in UTC, or `at once` "
                    "when one is due and opens as soon as the pipeline runs), "
                    "the version of the core this server runs (`core_version`), "
                    "source health (engines whose answers lost their sources or don't tell which they cite: say so "
                    "before giving citation figures for a `flagged` engine; `ok`, and only it, means that "
                    "collection (`due_at`) was checked and normal; a later one under way isn't judged). Call first.",
    "list_prompts": "The tracked prompts: id, number, text, group, branded (names us), active, intent. "
                    "`us` says whose: `perspective` changes it.",
    "list_brands": "The tracked brands: name, kind (own, own_property = ours; competitor) and the text "
                   "patterns that match them in answers; the default perspective.",
    "get_metric": "One dashboard metric over the window. mode compare (default): the window against the previous "
                  "one, with the significance-tested `change` and `setup_changes` (the prompts and engines that "
                  "were in only some of the two windows' collections, with a `text` to say; null: none, or nothing "
                  "to compare); window: just this window, optionally by week; trend: "
                  "per week, rolled over the window's length. Rows have k, n, rate and its 95% interval lo/hi; the "
                  "brand metrics have a row per brand. Metrics:\n" + _metrics(),
    "get_sources": "Who supplies the answers: top_domains and top_pages (by answers using them, with owner: ours, "
                   "our_other_brands (under one brand: a sister brand's site), competitor or third_party, label group "
                   "and page type; a domain's share is of the answers citing any source; a page counts once, under its "
                   "main address), mix (per engine, the share of cited sites "
                   "by owner and type), gap_matrix (top third-party pages × the brands they name: here `limit` and "
                   "`total` count pages, each with a row per brand). Use get_page for one page.",
    "get_page": "One cited page: its URL, fetched text (cut at max_chars), brands it names, whether it names us "
                "(facts: names_us, us_first, tracked_brands = how many tracked brands it names; the three are missing "
                "for a page never fetched), links to our sites, the answers citing it with quotes, and its LLM "
                "results.",
    "get_analysis": "An LLM analysis of the answers (default: the main analysis, named by get_overview). Without "
                    "`field`: its fields with kinds, values, explanation, evaluation and `coverage` (how "
                    "many answers or pages need the analysis, how many are analysed, the state of the others, and how "
                    "many outputs are of an earlier version or out of step with the record). "
                    "With `field`: the share of analysed answers per value (k of n, interval) and, for lists, the "
                    "quotes; an enum field also per prompt (`by: \"prompt_id\"`: counts of its n answers). A pooled "
                    "rate reflects which prompts were asked: check it per prompt. `prompts: \"branded\"` reads the "
                    "answers to the prompts naming us.",
    "get_examples": "The answers (or pages) behind a figure: kind brand (answers naming a brand, naming it first, or "
                    "not naming it), field (items where an LLM field has a value, with quotes), citation (answers "
                    "citing our sites, competitors', a domain or a page). `prompts: \"branded\"` (brand and "
                    "field) reads the answers to the prompts naming us. Follow with get_answer.",
    "search_answers": "Full-text search of the answers in the window: answer id, date, engine, prompt, snippet.",
    "get_answer": "One answer in full (`replaced_by`: the answer now read from the same reply, whose figures count "
                  "instead of this one's): text (cut at max_chars), prompt, brands named in order (`us`: ours; "
                  "false matches flagged), sources by type with owner and quotes, Google organic results, LLM "
                  "results, and the previous answer to the same prompt and engine.",
    "get_actions": "The dashboard's recommended actions for the window (pages to get onto, competitors to displace, "
                   "sources to own, …), best score first, with the rule each comes from and its evidence. "
                   "`rules_off`: the rules that list nothing, or only in part, and why (a setting, not a finding): "
                   "say it before concluding that there is nothing to do.",
    "get_definitions": "Definitions: every metric, term and action rule in full (numerator, denominator, prompts), "
                       "and each LLM analysis's field explanations. With `key`, one of them.",
}

# The permission each tool needs (accounts/roles.py): who may call it, and the connection it runs on (server.py). One
# that isn't here stops the start.
NEEDS = {
    "get_overview": READ,
    "list_prompts": READ,
    "list_brands": READ,
    "get_metric": READ,
    "get_sources": READ,
    "get_page": READ,
    "get_analysis": READ,
    "get_examples": READ,
    "search_answers": READ,
    "get_answer": READ,
    "get_actions": READ,
    "get_definitions": READ,
}
