kind: practice
about: what moves AI visibility, how strong the evidence is, and what doesn't work
reviewed: 2026-12-31

# What moves AI visibility

Start from `get_actions()`, this project's data. No call here shows that a change caused anything: to judge one of ours, `get_guide(topic="check_an_action")`. Unproven is not the same as useless: few techniques have been tested properly, so try, and measure here.

- [observed] No technique has yet shown a lasting effect across engines on being found; matching the question and being early among what the engine reads are the most repeatable. (Martinez, review of 45 studies, Jul 2026, preprint)
  Here: `get_figures(measures=["visibility"], by=["engine"])`: a change on one engine only speaks against generalising. A lasting cause across engines can't be read.
- [observed] Whether the engine's own search finds a page matters far more for citation than what is on the page. (Chen & Koudas, Oct 2026, preprint; Jiang et al., Dec 2026)
  Here: `get_answer(answer=answer_id, include=["sources", "cards"])`: `role` tells cited from only listed, `searches` what it looked for, where kept. Ours in neither was likely not found; pages retrieved but not listed aren't seen.
- [observed] Engines also name brands from what the model already knows, with no cited page behind it; well-known brands have an edge. (Chen & Koudas, Oct 2026, preprint)
  Here: `get_answer(answer=answer_id)`: `brands` named, then `get_page(page=page_id)` on its sources: a brand in the answer that no page's `brands` holds fits it. This only describes.
- [contested] Adding quotations, statistics and sources helped on a simulated engine; later tests found little or nothing. Adding keywords didn't help. (Aggarwal et al., KDD, Aug 2024; Puerto et al., Oct 2025; Cognova, Oct 2026 · vendor)
  Here: `get_sources(view="pages")`, then `get_page(page=page_id)` on top pages and ours: cited pages with and without figures and quotes only describe; the effect of adding them can't be read.
- [lab] Most rewriting for conversational engines brings little and often hurts, and gains shrink as others adopt it. (Puerto et al., Oct 2025)
  Here: the data can't show this: it is a benchmark result.
- [tested] Adding schema markup to already cited pages brought no real gain. (Ahrefs, May 2026 · vendor)
  Here: `get_raw(kind="page_html", id=page_id, find="application/ld+json")` on cited and uncited pages: shows who has markup, not what adding it does.
- [stated] Google Search ignores llms.txt. (Google, Dec 2026)
  Here: the data can't show this: it doesn't say what Google Search reads.
- [stated] Google's spam rules cover attempts to manipulate AI answers and buying links for ranking. US law bans fake and paid-for-sentiment reviews. (Google, Nov 2026; 16 CFR 465, Aug 2024)
  Here: the data can't show whether a link, mention or review was paid.

Mentions on other sites: `get_guide(topic="earned_mentions")`.

Sources: arxiv.org/abs/2607.14035 · arxiv.org/abs/2610.15033 · arxiv.org/abs/2610.15382 · arxiv.org/abs/2311.09735 · arxiv.org/abs/2506.11097 · cognovaai.com/insights/what-makes-ai-cite-a-page-a-study-of-440-ai-answers · ahrefs.com/blog/schema-ai-citations/ · developers.google.com/search/docs/fundamentals/ai-optimization-guide · developers.google.com/search/docs/essentials/spam-policies · law.cornell.edu/cfr/text/16/465.2 · law.cornell.edu/cfr/text/16/465.4
