kind: practice
about: our own pages: access, matching the question, headings, markup, freshness
reviewed: 2026-12-31

# Our own pages

Start from `get_actions(type="refresh")`, then `get_actions(type="publish")`. These calls describe this instance: none shows that a change to a page caused anything.

- [stated] For Google's AI Overviews and AI Mode a page must be indexed and allowed a snippet; no special files, markup or way of writing are needed. Merchant feeds and a Business Profile can help. (Google, Dec 2026)
  Here: `get_sources(engines=["google_ai_overview", "google_ai_mode"])`: our pages cited shows they are eligible. Indexing and snippet settings, feeds and profiles aren't in the data.
- [stated] A Search Console setting can exclude a site from Google's AI Overviews, AI Mode and Discover AI features: its content is not linked or used. (Google, Aug 2026)
  Here: `get_sources(engines=["google_ai_overview", "google_ai_mode"])`: a row with `owner` ours means not excluded; none proves nothing. The setting isn't in the data.
- [stated] Blocking Google-Extended keeps content from grounding in Google's generative AI products other than Search, and from training; it doesn't affect Google Search. (Google, read Dec 2026)
  Here: `get_sources(engines=["gemini"])`: our pages cited speaks against a block. robots.txt isn't in the data.
- [stated] A site that blocks OAI-SearchBot isn't shown in ChatGPT's search answers, though it can still appear as a navigational link. (OpenAI, read Dec 2026)
  Here: `get_sources(view="sites", engines=["chatgpt"])`: our site cited shows it is reachable; absence proves nothing. robots.txt isn't in the data.
- [observed] Pages with a passage that closely answers the question are cited more than other pages of the same site; a matching title went with citations on Gemini and Perplexity, on ChatGPT only against its own searches. (Chen & Koudas, Oct 2026, preprint; Ahrefs, Apr 2026 · vendor)
  Here: `get_sources(view="pages", prompts=targets)`, then `get_page(page=page_id)`: cited pages with passages close to the prompt where ours has none fit it; ours matching and uncited speaks against.
- [contested] Question headings and FAQ blocks: Microsoft and some studies favour them, other studies find no effect, and Google says no special writing is needed. Don't promise an effect. (Microsoft, Feb 2026; Chen & Koudas, Oct 2026; RankRush, Oct 2026 · vendor)
  Here: `get_page(page=page_id)` on cited pages and ours: who uses question headings in `text`. This can't show their effect.
- [tested] Adding schema markup to already cited pages brought no real gain. (Ahrefs, May 2026 · vendor)
  Here: `get_raw(kind="page_html", id=page_id, find="application/ld+json")`: cited pages without markup speak against needing it; the effect of adding it can't be read.
- [contested] Newer pages are cited more in some studies and barely or not in others; OpenAI says recent information may weigh more when the question is about current events. Update a page when its facts change, not only its date. (OpenAI, read Dec 2026; Ahrefs, Jul 2025 · vendor; Chen & Koudas, Oct 2026)
  Here: `get_sources(view="pages")`: `age_days`, where a publish date is known: mostly young cited pages fit it, old ones among the most used speak against.
- [observed] A "best of" list that ranks its own publisher gets cited, but the answer often recommends someone else: in the vendor's own experiment, with no control, the citing answers skipped the promoted brand 43% of the time. It helped a little-known name more than an established one. (Ahrefs, Jul 2026 · vendor)
  Here: `find_pages(site=[our_site], words="best")`, then `get_page(page=page_id)`: for each answer in `cited_by`, `get_answer(answer=answer_id)`: are we in `brands`? This only describes.

Sources: developers.google.com/search/docs/fundamentals/ai-optimization-guide · support.google.com/webmasters/answer/16908024 · developers.google.com/crawling/docs/google-extended · developers.google.com/search/docs/fundamentals/gen-ai-controls · developers.openai.com/api/docs/bots · arxiv.org/abs/2610.15033 · ahrefs.com/blog/why-chatgpt-cites-pages/ · blogs.bing.com/webmaster/February-2026/Introducing-AI-Performance-in-Bing-Webmaster-Tools-Public-Preview · rankrush.ai/blog/ai-search-trends/what-makes-a-page-get-cited-by-ai-data-from-2769-pages/ · ahrefs.com/blog/schema-ai-citations/ · help.openai.com/en/articles/20001763-chatgpt-search-recommendation-ranking-and-personalization · ahrefs.com/blog/do-ai-assistants-prefer-to-cite-fresh-content/ · ahrefs.com/blog/self-promotional-content-ai-seo-experiment/
