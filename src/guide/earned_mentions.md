kind: practice
about: getting named by others: third-party pages, video, reviews and forums
reviewed: 2026-12-31

# Earned mentions

Start from `get_actions(type="earned")`. These calls describe this instance: none shows what getting a mention would change.

- [observed] AI search leans on third-party sources more than Google does. (Chen et al., Sep 2025, preprint)
  Here: `get_sources(view="mix")`: per engine, `share` added over the rows with `owner` `third_party` far above the rest fits it. There is no Google mix to compare with.
- [observed] Across brands, being mentioned on the web goes with AI Overview visibility much more than the number of backlinks; brand size confounds it. (Ahrefs, May 2025 · vendor)
  Here: `get_figures(measures=["visibility"], by=["brand"])` and `get_sources(view="gaps")`: brands in the `brands` of more pages being named more fits it. Mentions across the web and backlinks aren't in the data.
- [observed] Mentions on YouTube go with being named in ChatGPT, AI Mode and AI Overviews; this is not about the video being cited. (Ahrefs, Dec 2025 · vendor)
  Here: `get_figures(measures=["site_citation_rate"], by=["site", "engine"])`: the youtube.com rows show whether videos are cited. Mentions across YouTube aren't in the data.
- [observed] Sites with review-platform profiles and many forum mentions are cited more by ChatGPT; size confounds it. (SE Ranking, Nov 2025 · vendor)
  Here: `get_sources(view="sites", engines=["chatgpt"])`, then `find_pages(site=[review_site])`: which such sites are used and whom they name. Profile counts aren't in the data.
- [observed] Which forums and wikis are cited can change sharply within weeks, and differs between model settings. (Semrush, Nov 2025 · vendor; Jiang et al., Dec 2026)
  Here: `get_sources(view="sites", engines=["chatgpt"], end=date)` for two windows: forum or wiki `answers` jumping fits it, steady ones speak against.
- [stated] Google says seeking inauthentic mentions isn't as helpful as it might seem, and its spam rules apply to AI answers. (Google, Dec 2026)
  Here: the data can't show whether a mention is genuine.
- [stated] US law bans fake, AI-made or paid-for-sentiment reviews. (16 CFR 465, Aug 2024)
  Here: `get_sources(view="sites")`, then `get_page(page=page_id)` on a review page used: what it says. Whether a review is genuine can't be read.

Sources: arxiv.org/abs/2509.08919 · ahrefs.com/blog/ai-overview-brand-correlation/ · ahrefs.com/blog/ai-brand-visibility-correlations/ · seranking.com/blog/how-to-optimize-for-chatgpt/ · semrush.com/blog/most-cited-domains-ai/ · arxiv.org/abs/2610.15382 · developers.google.com/search/docs/fundamentals/ai-optimization-guide · developers.google.com/search/docs/essentials/spam-policies · law.cornell.edu/cfr/text/16/465.2 · law.cornell.edu/cfr/text/16/465.4
