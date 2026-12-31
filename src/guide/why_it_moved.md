kind: data
about: why a figure moved: whether it did, where, when, and what changed with it
reviewed: 2026-12-31

# Why a figure moved

1. **Did it move?** `get_figures(measures=[measure])`. Only `up` or `down` counts. About 1 in 20 tested figures shows a change by chance: say how many (`changes_tested`). `small`: no finding. Share of voice and citation share are never tested.
2. **Read the caveats:** `notes` of `get_figures(measures=[measure])`: prompts or engines missing from some collections, an edited set-up.
3. **Was it us?** `get_health(view="collection")`: failed or unreadable replies, engines that lost their sources. `get_history()` and `get_config(section="notes")`: changes and dated events.
4. **Where?** `get_figures(measures=[measure], by=["engine"], sort="change")`, then `by` `prompt` or `group`: one engine alone points to that engine; a few prompts, to those questions.
5. **When?** `get_figures(measures=[measure], by=["week"])`: a step on one date, or a drift. Each week covers the 4 weeks ending with it.
6. **In the answers?** `find_answers(prompts=moved, end=date)` for both windows; `get_answer(answer=answer_id)` for who is named now.
7. **In the sources?** `get_sources(view="pages", prompts=moved, end=date)` for both windows: pages that came or went; `get_page(page=page_id)` on those that matter.

Say what moved, where and since when, then what is consistent with it. The data doesn't show causes.

Background:
- [observed] Repeated runs rarely give the same list of brands; how often a brand is named is steadier than its place. (SparkToro, Jan 2026 · vendor co-author)
  Here: `get_figures(measures=["visibility", "first_mention"], by=["week"])`: visibility swinging less than first mention bears it out; the reverse speaks against it.
- [observed] The set of pages an engine cites keeps changing within weeks. (Chen & Koudas, Oct 2026, preprint)
  Here: `get_sources(view="pages", end=date)` for two windows: many pages in only one of them bears it out, the same list speaks against it.

Sources: sparktoro.com/blog/new-research-ais-are-highly-inconsistent-when-recommending-brands-or-products-marketers-should-take-care-when-tracking-ai-visibility/ · arxiv.org/abs/2610.15033
