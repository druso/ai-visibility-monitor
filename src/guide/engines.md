kind: practice
about: how the engines find sources, ranking against citation, languages, changes over time
reviewed: 2026-12-31

# The engines and their sources

Covers Google AI Overview, AI Mode, ChatGPT and Gemini. No controlled test on the Gemini app was found. Gemini's own rows: `get_sources(engines=["gemini"])`.

- [stated] Google's AI Overviews start from Search's ranked results and may run related searches. (Google, Nov 2026)
  Here: `get_figures(measures=["cited_when_ranking", "cited_when_not_ranking"])`, AI Overview and our sites only: `cited_when_ranking` well above the other fits it. It doesn't show what ranking would cause.
- [stated] ChatGPT turns a question into one or more searches of its own, shaped by location and memory, ranks results by relevance, recency and intent, and may use other search providers. (OpenAI, read Dec 2026)
  Here: `get_answer(answer=answer_id, include=["cards"])`: `searches`, where the reply carries them. Memory can't be seen: collected answers aren't a person's.
- [observed] ChatGPT cites more often what it retrieved more often, ranked higher or closer to the query, and cites video and forum pages less often. (Jiang et al., Dec 2026, preprint)
  Here: `get_sources(view="sites", engines=["chatgpt"])`: many video or forum sites (`site_type`) would speak against the last part. What was retrieved and passed over isn't in the data.
- [observed] Many cited pages don't rank in the first ten for the question as asked: most of them for assistants, well over half for AI Overviews. (Ahrefs, Aug 2025 and Mar 2026 · vendor)
  Here: `get_answer(answer=answer_id, include=["google_results", "sources"])`: on an AI Overview answer, cited pages absent from `google_results` fit it, mostly present ones speak against.
- [observed] The sources cited change a lot with the language of the question, differently per engine. (Chen et al., Sep 2025, preprint)
  Here: `get_config(section="prompts")`, then `get_sources(view="sites", prompts=targets)` for each language's prompts: different sites fit it. Without prompts in two languages the data can't show it.
- [observed] The set of pages an engine cites keeps changing within weeks. (Chen & Koudas, Oct 2026, preprint)
  Here: `get_sources(view="pages", end=date)` for two windows: pages that came and went fit it.
- [observed] Which sites are cited can change sharply within weeks, per engine. (Semrush, Nov 2025 · vendor)
  Here: `get_sources(view="mix", end=date)` for two windows: an engine whose `share` by `owner` or `site_type` shifts fits it.
- [stated] Blocking Google-Extended keeps content from grounding in Google's generative AI products other than Search, and from training; it doesn't affect Google Search. (Google, read Dec 2026)
  Here: `get_sources(engines=["gemini"])`: our pages cited speaks against a block; robots.txt isn't in the data.

A figure that moved on one engine alone may be a change of that engine: `get_health(view="collection")`.

Sources: developers.google.com/search/docs/fundamentals/gen-ai-attribution-factuality · help.openai.com/en/articles/20001763-chatgpt-search-recommendation-ranking-and-personalization · help.openai.com/en/articles/9237897-searching-the-web-with-chatgpt · arxiv.org/abs/2610.15382 · ahrefs.com/blog/ai-overview-citations-top-10/ · ahrefs.com/blog/ai-search-overlap/ · arxiv.org/abs/2509.08919 · arxiv.org/abs/2610.15033 · semrush.com/blog/most-cited-domains-ai/ · developers.google.com/crawling/docs/google-extended
