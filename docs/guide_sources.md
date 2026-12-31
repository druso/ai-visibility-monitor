# The guide: how it is written, and its evidence

`get_guide` ([mcp.md](mcp.md#the-tools)) gives an assistant short topics of two kinds: how to do a job with this data
(`data`), and what is known about improving AI visibility (`practice`). The texts are `src/guide/<topic>.md`; this page is
what stands behind them. The guide is the same for every instance: no brand, place or sector of one.

## How a topic is written

A file starts with three lines, then an empty one, then the text in short Markdown:

```
kind: data | practice
about: one line, shown in the list of topics
reviewed: YYYY-MM-DD
```

- **At most 4,500 characters of text, sources included,** so that no topic is cut.
- **Grounded in the tool.** Advice never stands alone: a claim says where to look on this instance, and a step names its
  call. A call is written in full, with its parameters by name, in backticks: `get_figures(measures=["visibility"],
  by=["engine"])`. A value the reader has to fill in is one of the words below, unquoted.
- **A claim** is one line, with the next line saying where to look:

  ```
  - [observed] The claim. (Who, Mon YYYY · vendor)
    Here: `call(...)`: what in its reply bears the claim out, and what speaks against it.
  ```

  or, when no reply can tell, `  Here: the data can't show this: why.` `· vendor` follows a source that sells SEO or
  AI-visibility tools or services. No shares or percentages of sources that move within months. Each topic ends with a `Sources:`
  line of addresses, each of which is in the table below.
- **A data topic** is numbered steps, each with its call. Other sentences say how to report what was read.
- **A practice topic** holds claims, headings, the sources, and otherwise only lines that name a call.
- **In backticks** stand only calls, tool and topic names, and the names a reply or a call uses (`names_us`, `engine`,
  `up`).

| Word in a call | Stands for |
|---|---|
| `measure` | a metric or an analysis field |
| `field` | an analysis field |
| `targets`, `controls`, `moved`, `comparing` | prompt numbers |
| `competitor`, `our_site`, `review_site` | a brand's name, a site |
| `page_id`, `answer_id` | a page's id, an answer's number |
| `date` | an ISO date |

`tests/test_guide.py` checks the form, the length and that every call runs as written.

A reply points to a topic where it applies (`questions/guide.py`), since a hint in the reply is followed more often than
one said at the start. A new action rule needs a topic there. The reply of a practice topic ends by sending the assistant to the
`Here` calls: without that line, assistants gave general advice and read nothing of the project.

## Strength of a claim

| Strength | Means |
|---|---|
| `tested` | something was changed and compared with a control, on real engines |
| `lab` | the same, on a simulated engine or a benchmark |
| `stated` | the engine's maker (or a law or policy) says so; not a measurement |
| `observed` | a pattern in a sample; does not show that doing it changes anything |
| `contested` | sources disagree, or the pattern didn't hold |

Words, not letters, so that an assistant repeats them to a person as they are.

## Quarterly review

A topic says when it was last reviewed; six months after that its reply carries `old`, and the assistant says so.
Every quarter, in two steps:

1. **Research.** Open every source in the table again, at the original, and look for newer work on each claim and on what
   the guide doesn't cover. Result: per claim, unchanged, changed (with the source) or gone, and new claims worth adding.
2. **Decide and update.** The maintainer approves the changes. If there are any, change the topics and this table in the
   core; either way set `reviewed` on the topics that were checked. It reaches instances with the next release.

## Evidence

Read on 31 December 2026. "Vendor": sells SEO or AI-visibility tools or services. "Abstract" and "part": how much of it
was read. A row "evidence only" is in no topic.

### In the topics

| # | Claim (topics) | Source, publisher, date | What was measured, and caveats | Strength |
|---|---|---|---|---|
| 1 | No technique has yet shown a lasting effect across engines; matching the question and being early among what the engine reads are the most repeatable (what_moves_visibility) | [Martinez](https://arxiv.org/abs/2607.14035), preprint, 15 Jul 2026 (part) | review of 45 studies to 14 July | observed |
| 2 | Quotations, statistics and sources helped on a simulated engine; later tests found little or nothing; adding keywords didn't help (what_moves_visibility) | [Aggarwal et al., GEO](https://arxiv.org/abs/2311.09735), KDD 2024 (part); #3; [Cognova](https://cognovaai.com/insights/what-makes-ai-cite-a-page-a-study-of-440-ai-answers), 31 Oct 2026, vendor | GEO: simulated engine, and a test on one real engine with uploaded files. Against: in #3 statistics lowered rank in 19 of 24 settings; Cognova (440 answers) neutral, quotes slightly negative. For: two vendor correlations | contested |
| 3 | Most rewriting for conversational engines brings little, and gains shrink as others adopt it (what_moves_visibility) | [Puerto et al., C-SEO Bench](https://arxiv.org/abs/2506.11097), NeurIPS 2025, v3 20 Oct 2025 (part) | benchmark with several actors; rank in the context mattered far more | lab |
| 4 | Whether the engine's search finds a page matters far more than what is on it (what_moves_visibility) | [Chen & Koudas](https://arxiv.org/abs/2610.15033), preprint, 10 Oct 2026 (part); #6 | retrieval 32% of the variation within sites against 2.8% for page properties; an API replay, not the apps; US English | observed |
| 5 | A passage that closely answers the question goes with citation within a site; a matching title on Gemini and Perplexity, on ChatGPT only against its own searches (own_pages) | #4; [Ahrefs](https://ahrefs.com/blog/why-chatgpt-cites-pages/), 15 Apr 2026, vendor | per standard deviation: best paragraph +15.5%, title +14.1% (ChatGPT -0.2%, Gemini +16.8%) | observed |
| 6 | ChatGPT cites more what it retrieved more often, ranked higher or closer to the query; video and forum pages less (what_moves_visibility, earned_mentions, engines) | [Jiang et al.](https://arxiv.org/abs/2610.15382), WSDM 2027, v2 12 Dec 2026 (part) | ChatGPT web, four model settings; which other signals matter varies between them | observed |
| 7 | AI Overviews and AI Mode: indexed and snippet-eligible; no special files, markup or way of writing; merchant feeds and a Business Profile can help (own_pages) | [Google optimisation guide](https://developers.google.com/search/docs/fundamentals/ai-optimization-guide), updated 2 Dec 2026 | documentation; the separate AI features page now redirects to it | stated |
| 7b | Seeking inauthentic mentions "isn't as helpful as it might seem" (earned_mentions) | #7 | documentation | stated |
| 8 | Spam rules cover attempts to manipulate generative AI answers, and buying links for ranking (what_moves_visibility, earned_mentions) | [Google spam policies](https://developers.google.com/search/docs/essentials/spam-policies), updated 23 Nov 2026 | policy | stated |
| 9 | Fake, AI-made or paid-for-sentiment reviews are banned in the US (what_moves_visibility, earned_mentions) | [16 CFR 465.2](https://www.law.cornell.edu/cfr/text/16/465.2) and [465.4](https://www.law.cornell.edu/cfr/text/16/465.4), in force 2024 | the rule's text | stated (law, US only) |
| 10 | Blocking OAI-SearchBot keeps a site out of ChatGPT search answers, though it can appear as a navigational link (own_pages) | [OpenAI, crawlers](https://developers.openai.com/api/docs/bots) | documentation. In #4's replay, 7.1% of the pages ChatGPT cited disallowed it (robots.txt read later) | stated |
| 11 | Web mentions go with AI Overview visibility much more than the number of backlinks, across brands (earned_mentions) | [Ahrefs](https://ahrefs.com/blog/ai-overview-brand-correlation/), 26 May 2025, vendor | 75,000 larger brands, rank correlation 0.664 against 0.218; brand size confounds. For single pages links do go with citation (N5) | observed |
| 12 | Mentions on YouTube go with being named (earned_mentions) | [Ahrefs](https://ahrefs.com/blog/ai-brand-visibility-correlations/), 12 Dec 2025, changed Aug 2026, vendor | correlation about 0.737; about being named, not the video being cited | observed |
| 13 | AI search leans on third-party sources more than Google does (earned_mentions) | [Chen et al.](https://arxiv.org/abs/2509.08919), preprint, 10 Sep 2025 (part) | comparison with Google, also under non-English questions | observed |
| 14 | Review-platform profiles and many forum mentions go with more ChatGPT citations (earned_mentions) | [SE Ranking](https://seranking.com/blog/how-to-optimize-for-chatgpt/), 24 Nov 2025, changed 27 Nov 2026, vendor | 216,524 pages, correlation; size confounds | observed |
| 15 | Which forums and wikis are cited can change sharply within weeks (earned_mentions, engines) | [Semrush](https://www.semrush.com/blog/most-cited-domains-ai/), 10 Nov 2025, vendor; #6 | 230,000+ prompts, 13 weeks, 3 engines: one forum from about 60% to about 10% of ChatGPT answers; behaviour differs between model settings | observed |
| 16 | Schema added to cited pages brought no real gain (own_pages, what_moves_visibility) | [Ahrefs](https://ahrefs.com/blog/schema-ai-citations/), 11 May 2026, changed Nov 2026, vendor | 1,885 pages against 4,000 controls; AI Overviews -4.6%, others not distinguishable from zero; only well-cited pages. #4: no effect within sites | tested |
| 17 | Google Search ignores llms.txt (what_moves_visibility); most such files get no request (evidence only) | #7; [Ahrefs](https://ahrefs.com/blog/llmstxt-study/), 15 Jun 2026, vendor | logs of 137,000 domains: 97% of files had no request | stated, observed |
| 18 | Newer pages are cited more in some studies, barely or not in others; recent information may weigh more for current events (own_pages) | [OpenAI, ranking](https://help.openai.com/en/articles/20001763-chatgpt-search-recommendation-ranking-and-personalization), no date; [Ahrefs](https://ahrefs.com/blog/do-ai-assistants-prefer-to-cite-fresh-content/), 28 Jul 2025, vendor; #4 | about 17 million cited addresses; #4: age -5.1% per standard deviation, not robust; two vendor studies and one lab paper ([abstract](https://arxiv.org/abs/2605.25517)) for | contested |
| 19 | Many cited pages don't rank in the first ten for the question as asked (engines) | [Ahrefs, AI Overviews](https://ahrefs.com/blog/ai-overview-citations-top-10/), 2 Mar 2026; [assistants](https://ahrefs.com/blog/ai-search-overlap/), 11 Aug 2025, vendor | in the first ten: 38% of AI Overview addresses, about 12% for assistants | observed |
| 20 | Brand lists rarely repeat; frequency is steadier than rank (why_it_moved) | [SparkToro](https://sparktoro.com/blog/new-research-ais-are-highly-inconsistent-when-recommending-brands-or-products-marketers-should-take-care-when-tracking-ai-visibility/), 28 Jan 2026 | 2,961 runs, 12 prompts, the same list in under 1 of 100; not peer-reviewed; co-author at a tracking vendor | observed |
| 21 | The set of cited pages changes within weeks (why_it_moved, engines) | #4 | shared after two weeks: ChatGPT 40%, Gemini 47%, Perplexity 22% | observed |
| 22 | Question headings and FAQ blocks: sources disagree (own_pages) | below | below | contested |
| N1 | A Search Console setting can exclude a site from Google's AI features (own_pages) | [Search Console help](https://support.google.com/webmasters/answer/16908024), worldwide 31 Aug 2026 | documentation; not a ranking signal, not about training | stated |
| N2 | Blocking Google-Extended keeps content from grounding in Google's generative AI products other than Search, and from training; no effect on Search (own_pages) | [Google-Extended](https://developers.google.com/crawling/docs/google-extended), [controls](https://developers.google.com/search/docs/fundamentals/gen-ai-controls) | documentation | stated |
| N3 | ChatGPT searches with queries of its own, ranks by relevance, recency and intent, and may use other search providers (engines) | [OpenAI, ranking](https://help.openai.com/en/articles/20001763-chatgpt-search-recommendation-ranking-and-personalization), [search](https://help.openai.com/en/articles/9237897-searching-the-web-with-chatgpt), no date | documentation | stated |
| N4 | AI Overviews start from Search's ranked results and may run related searches (engines) | [Google, attribution](https://developers.google.com/search/docs/fundamentals/gen-ai-attribution-factuality), added 24 Nov 2026 | documentation | stated |
| N6 | Engines also name brands from what the model knows, with no cited page; well-known brands have an edge (what_moves_visibility) | #4 | 46% of ChatGPT's unprompted brand mentions; in a lab, brand names reorder identical products; API | observed |
| N8 | A "best of" list that ranks its own publisher gets cited, but the answer often recommends someone else (own_pages) | [Ahrefs](https://ahrefs.com/blog/self-promotional-content-ai-seo-experiment/), Jul 2026, vendor | own experiment, 34 pages, no control; the citing answers skipped the promoted brand 43% of the time; helped a little-known name more | observed |
| N9 | The sources cited change a lot with the language of the question, differently per engine (engines) | #13; a [fan-out audit](https://arxiv.org/abs/2612.03698) agrees (abstract) | 100 questions, 5 languages, 4 engines' APIs | observed |

### Evidence only

| # | Finding | Source | Why not in a topic | Strength |
|---|---|---|---|---|
| N5 | Pages that other sites link to are cited more, mostly on Gemini; which comes first is unknown | #4; Cognova (#2) | nothing on an instance shows links. +22.7% per standard deviation of referring sites (Gemini +33.7%, ChatGPT +3.7%) | observed |
| N7 | Answers that cite a brand's own site name it far more often | [Tannenbaum](https://arxiv.org/abs/2609.23162), Sep 2026, preprint, vendor data (abstract) | abstract only | observed |
| N10 | Engines mostly cite different pages for the same question | [Tannenbaum](https://arxiv.org/abs/2609.22655), Sep 2026, preprint (abstract) | abstract only; 15 prompts, one day | observed |
| N11 | Lab gains from rewriting mostly didn't hold brand by brand on live pages | [Kong et al.](https://arxiv.org/abs/2611.01126), 2026, preprint (part) | nothing on an instance shows it; fictional brands, addresses handed to the engines | lab |
| N12 | One large site's set of changes went with about 1.8 times more ChatGPT referrals than its untouched pages | [Watanabe & Nakayashiki](https://arxiv.org/abs/2606.04362), Jun 2026, preprint (abstract) | inconclusive: one domain, p = 0.16 | tested |
| N13 | Pages whose main text needs JavaScript were cited less by Gemini | #4, appendix | nothing on an instance shows it well; -10.6% on Gemini, ChatGPT not significant | observed |
| N14 | Perplexity and Anthropic ask sites to allow their search crawlers | [Perplexity](https://docs.perplexity.ai/docs/resources/perplexity-crawlers), [Anthropic](https://support.claude.com/en/articles/8896518-does-anthropic-crawl-data-from-the-web-and-how-can-site-owners-block-the-crawler) | these engines aren't collected | stated |

### Question-and-answer headings

**No controlled test found** (own_pages: contested). *Strengthen our page* therefore doesn't fire on a page without
them.

| For | Against or nothing |
|---|---|
| [Bing](https://blogs.bing.com/webmaster/February-2026/Introducing-AI-Performance-in-Bing-Webmaster-Tools-Public-Preview), 10 Feb 2026: advises clear headings, tables and FAQ sections | [Chen & Koudas](https://arxiv.org/abs/2610.15033): FAQ blocks show no effect within a site |
| [RankRush](https://rankrush.ai/blog/ai-search-trends/what-makes-a-page-get-cited-by-ai-data-from-2769-pages/), 31 Oct 2026, vendor: within sites, cited pages had question headings more often (odds 1.99x; 2,769 customer pages; a correlation; sells the writing product) | [2 million citations](https://arxiv.org/abs/2609.35077) (abstract): no FAQ effect |
| [SE Ranking](https://seranking.com/blog/how-to-optimize-for-chatgpt/), vendor: its model and its advice favour them | SE Ranking's raw averages: question headings 3.4 citations against 4.3, FAQ 3.8 against 4.1 |
| [Cognova](https://cognovaai.com/insights/what-makes-ai-cite-a-page-a-study-of-440-ai-answers), vendor: question headings helped smaller sites slightly | Google (#7): no special writing needed |

### Looked for, nothing solid found

A controlled test on real engines, with discovery, of question headings, FAQ blocks, content additions, date updates or
earned mentions; any controlled test on the Gemini app; what moves visibility in other languages or small markets.
