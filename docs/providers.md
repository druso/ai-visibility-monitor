# Providers

The paid services the pipeline calls: **Oxylabs** (answers and pages), **Bright Data** (answers, backup) and
**Azure OpenAI** (LLM analyses). Each has one module in `src/connectors/` holding its auth, endpoints, payloads
and retries; no connector touches the database ([development.md](development.md#connectors)). Prices are
in `src/config.py`; costs and the Azure limit: [deployment.md](deployment.md#spending). Where each engine's sources are read in the replies:
[database.md](database.md#where-each-reply-gives-its-sources).

## Which provider

- **Oxylabs collects.** Its ChatGPT answers are about twice as long with twice the citations, its AI Overviews
  nearly always have sources, and all jobs run in parallel.
- **Bright Data is a backup**, off by default: its AI Overview often comes without citations, its ChatGPT answers are
  shorter, and it is slow. It can still be switched on (a key in the environment).
- **Perplexity isn't collected:** every job failed on both providers.
- **Not offered by any provider:** Copilot, Claude, Grok, Meta AI, DeepSeek.
- **Location:** every answer is asked from the countries in `config.LOCATIONS` (country codes only; default the
  United States), one job per prompt, engine and location. Whether answers differ by country is unchecked.

## Retries

`connectors/retry.py`, shared by Oxylabs and Bright Data:

- HTTP 429, 500, 502, 503, 504 and network errors are retried up to 4 times, after 5, 10, 20, 40 s.
- 10 s to connect (`CONNECT_TIMEOUT_S`), then up to 120 s for the reply (page scrapes: their own limit). The second stays
  long because a POST cut off while it waits may have started a paid job.
- A GET (a poll) is retried on any network error. A POST only when the connection was never made: a POST that
  failed after sending may have started a job, so it is left for the next tick, which can buy one extra answer (the
  providers have no idempotency key).
- Polls retry once (`retries=1`): the next poll round tries again anyway. Oxylabs page scrapes don't retry
  (`retries=0`): the scraper escalates routes and the sweep retries.
- HTTP 401/403 raise `KeyRejected`; what collection then does: [development.md](development.md#collection).
- A used-up quota raises `QuotaExceeded` (a kind of `KeyRejected`, handled the same way) at once, without the
  retries: Oxylabs answers HTTP 429 with the JSON body
  `{"title":"QUOTA_EXCEEDED","detail":"You have reached your plan's quota. Upgrade your plan to continue."}`;
  Bright Data answers HTTP 402 ("Your current balance is insufficient…", in its Datasets API troubleshooting
  page). A 429 without that body is a rate limit, retried as above.
- `transient()` tells a failing provider (network, 429, 5xx) from a refused request; a transient error leaves rows
  waiting without using an attempt. After 8 in a row Oxylabs gets no more submits in that tick
  ([development.md](development.md#collection)).

## Oxylabs

Web Scraper API, `connectors/oxylabs.py`. Key `oxylab_key`.

- Base `https://webapi.oxylabs.io`, header `Authorization: Bearer <oxylab_key>` (one key, not basic auth).
- The AI engines are async only, one job per answer: `POST /v1/async/scrape/<engine>` returns
  `metadata.request_id`; poll `GET /v1/async/scrape/{request_id}` until `state == "done"` (`faulted` / `failed` is
  an error), then read `results[0].json` (and `results[0].markdown` for the Google engines). An unknown or expired id
  returns 404.
- Every payload has `query` (the prompt), `location` (country code) and `output`. `output` accepts `json`,
  `markdown`, `html` and `screenshot`; there is no `parse` flag. Per reply: json 30–45 KB, markdown 25–55 KB, html
  2–3 MB (not used: the markdown carries the same answer).
- About 3% of polls get HTTP 500; the retries usually recover them. A job whose polls keep failing is failed after
  `config.POLL_ERROR_GRACE_S` and resent ([development.md](development.md#collection)).
- Docs index: `https://developers.oxylabs.io/llms.txt` (append `.md` to a page URL for Markdown).

### ChatGPT

- `POST /v1/async/scrape/chatgpt`, `"output": ["json"], "search": true` (web browsing and citations).
- Fields under `results[0].json`: `markdown_text`, `markdown_json` (the same answer as a tree), `response_text`,
  `citations[]` (`title`, `url`, `text` = the site's name, `source`), `links[]`, `ads[]`, `shopping_products[]`,
  `places`, `search_queries[]`, `raw_response`, `llm_model` (the model that answered; not in every reply).
- **`citations[]` is every page Oxylabs found anywhere in the reply,** not the pages the answer cites. `source` (from 18
  November 2026) says where it found each: `text` (a source mark in the answer), `search` (found by ChatGPT's search),
  `images`, `shopping`, `offers`. A page found in two places has two entries.
- **`raw_response`** is ChatGPT's own stream, a list of events as JSON strings. The answer is there as a small program
  that lays out its paragraphs, texts and source marks, so it gives every page behind a mark and the mark's place; the
  `searchSources` of its reasoning events give the pages the search found. Its shape is ChatGPT's and undocumented:
  `extraction/parsers/chatgpt.py` describes what is read and treats any other shape as not told.
- Links in the text (such as a brand's site linked as "Official website") are only in `markdown_json`; `links[]` repeats
  `citations[]` and isn't used.
- The parser's mapping: [database.md](database.md#where-each-reply-gives-its-sources).
- `markdown_text` embeds product and transfer cards as `![](data:image/png;base64,…)` (over half the answers, up to
  ~23k characters each): the parser drops them.
- A link in the text to a page of `ads[]` is no source.

### Gemini

- `POST /v1/async/scrape/gemini`, `"output": ["json"]`.
- Fields: `markdown_text`, `response_text`, `citations[]` (with the answer sentence each backs),
  `additional_results.sources_results[]` (the Sources panel), `model`.
- Links in the text are only in `markdown_text` (Markdown links, minus images and Google hosts).
- `markdown_text` carries image captions and video cards, dropped from the answer
  ([database.md](database.md#gemini-answer-text-oxylabs)).

### AI Overview (Google search)

- `POST /v1/async/scrape/google/search`, `"output": ["json", "markdown"], "expand_aio": true, "run_js": true`. A
  normal Google search: the AI Overview is one block of the parsed results page, next to `organic`, `paid` and
  `related_questions`. Not every search shows one (status `no_answer`).
- Json: `results.ai_overviews[0]`: `answer_text[].fragments[].text`, `bullet_list[]` (`list_title`,
  `points[].text`; often where brands are named), `source_panel.items[]`. `answer_text` and `bullet_list` number
  `pos` separately, so the parser puts the lists after the first paragraph.
- The json drops the names of Google's place cards; the markdown keeps them, so the answer text is read from the
  markdown ([database.md](database.md#google-answer-text-oxylabs): the reader, unloaded and truncated overviews).
  Sources and organic results come from the json.
- Some jobs never finish: every poll returns HTTP 500, sometimes for a large share of a run's jobs. The grace rule
  resends them.

### AI Mode

- `POST /v1/async/scrape/google/aimode`, `"output": ["json", "markdown"], "run_js": true` (`run_js` is required).
  About 20 s to 3 min per job.
- Json: `response_text` (plain text), `citations[]` (`text`, `urls[]`; the cited sources), `links[]` (`url`, `text`,
  `publisher`: the title and site name of those URLs).
- **The URLs are Google redirects:** `https://www.google.com/goto?url=<token>`, mixed with real URLs at first, all of
  them later. The token is opaque. A plain GET without cookies answers 302 with the page in `Location`, still six
  weeks after the answer was collected. `POST /v1/scrape` works too (the page in `metadata.url`) but loads that page,
  so it fails when the page does, and it can't be told to stop at the redirect. Google's robots.txt disallows `/goto`.
  How they are resolved: [development.md](development.md#extraction); switching it on:
  [configuration.md](configuration.md#proxy-and-robotstxt).
- Both Google engines leave `[Highlight start]` / `[Highlight end]` around the passage Google highlights, in the
  markdown and the json: the parser drops them.
- About half the answers show place cards (a title, a rating, Call/Directions/Website, a description):
  `response_text` drops the title, and the cards' citation urls are `google.com/searchviewer` links, often to the
  wrong place. The answer is read from the markdown instead, as for AI Overview.

### Products, ads and places

What `extraction/parsers/oxylabs.py` reads into the tables of [database.md](database.md#tables). Oxylabs leaves an empty
field out, so the date a field is known since (`COVERS`) tells "none" from "not provided". It marks no ad as served and
not shown.

| Object | Engine, placement | Field | Known since |
|---|---|---|---|
| Product, offer | ChatGPT, `answer` | `shopping_products[]`: `title`, `description`, `rating`, `reviews_count`, `badge`; `offers[]`: `merchant`, `price`, `price_str`, `currency`, `url` | 2026-12-22 |
| | AI Mode, `answer` | `products.items[]`: the same, one merchant on the card itself, and `price_old`; `url` is Google's product viewer | 2026-12-22 |
| | AI Overview, `results_page` | `popular_products[].items[]`: `title`, `description`, `rating`, `rating_count`, `currency`; `sellers[]`: `seller_name`, `price_str`, `price_old_str` | 2026-12-22 |
| Ad | ChatGPT, `answer` | `ads[]`: `ad_type` (not in the first replies), `advertiser_info.name`, `title`, `description`, `price`, `price_strikethrough`, `currency`, `url` | 2026-11-11 |
| | AI Overview, `results_page` | `paid[]`: `title`, `desc`, `url`, `url_shown`; always of kind `text`, and names no advertiser | 2026-11-11 |
| | AI Mode, `answer` | `sponsored_results[]`: `source.title` (the advertiser), `title`, `description`, `source.url`; always of kind `text` | 2026-11-18 |
| Place | ChatGPT, `answer` | `places.items[]`: `title`, `category`, `rating`, `rating_count`, `price`, `address`, `website`, `url` | 2026-12-09 |
| | AI Mode, `answer` | `places.items[]`: the same, without a listing `url` | 2026-12-02 |
| Search query | ChatGPT | `search_queries[]` | 2026-12-22 |

- A ChatGPT product card repeats its first offer (sometimes with the shop's name where the offer has the seller's), so
  the card's own merchant and price are read only when it has no `offers[]`.
- An ad keeps the link the reply gives, a Google redirect for every `sponsored_results[]` (`google.com/aclk`) and some
  `paid[]` (`/goto`). Its `domain` is the site the ad shows (`url_shown`), else its link's, and NULL for Google's: a
  sponsored result has none. An advertiser's name is never read as a site, even when it looks like one.
- A card without a name is dropped, as is an ad with neither title nor advertiser. A field that is missing or of another
  type than expected is NULL: a half-empty card never fails an answer.
- Not read: images, product ids, delivery notes, a place's description, phone and coordinates; the results page's
  `pla` (shopping ads), `hotels`, `local_pack`; the `sitelinks` of `paid[]` and `sponsored_results[]`.

### Pages

The page scraper's `oxylabs` and `oxylabs_js` routes use the realtime endpoint, one page per call:
`POST /v1/scrape` with `url`, `"output": ["html"]`, `location` and `run_js` (false / true; allow a long client
timeout with JavaScript). The page is in `results[0]` (`content` or `html`); the final URL after
redirects is in `results[0].metadata.url`. The site's own status is in
`results[0].metadata.statuses.http_request.code`, without and with JavaScript (`scraping.sites.http_code()`, which reads
a `results[0].status_code` first): a page the site answers with a 404 comes back as HTTP 200 from Oxylabs, with the HTML
of the site's error page. One attempt per call. The routes and their limits:
[development.md](development.md#page-scraper).

The [site methods](development.md#site-methods) use realtime endpoints too, one attempt per call:

- **YouTube:** `POST /v1/scrape/media/youtube/metadata` and `…/subtitles`, with `query` (the video id) only.
  - Metadata in `results[0].json.results`: `title`, `description`, `upload_date` (`YYYYMMDD`), `uploader`,
    `generated_subtitle_languages`.
  - Subtitles in `results[0].json[<origin>][<language>].events[].segs[].utf8`, origin `uploader_provided` or
    `auto_generated`. Without `subtitle_origin` or `language_code`, one request returns every track. A video without
    subtitles gives `json: {}` with `metadata.statuses.http_request.code` 200. Two requests for one video can split the
    events differently.
  - A video that can't be read is still HTTP 200, with `metadata.statuses.video_download.code`: 11201 deleted, 11202
    unavailable, 11203 private.
- **Reddit:** `POST /v1/scrape` on `https://www.reddit.com/comments/<thread id>.json?limit=500`, `"output": ["html"]`,
  `run_js` false; Reddit's JSON is the text of `results[0].html`. The normal thread page holds only part of the
  comments, and its short address none. The site's status is in `metadata.statuses.http_request.code`, or in the JSON's
  own `error`.

### Prices

`PROVIDER_PRICES["oxylabs"]` in `src/config.py`, in USD per job: list prices for ChatGPT, Gemini and AI Overview; AI
Mode is assumed to cost the same as ChatGPT. Page prices (`page`, `page_js`) are not in Oxylabs' docs: they are
estimates. A site method's request counts as a `page`; no price for the YouTube endpoints is documented. Whether
asking for json and markdown together costs more than json alone has not been checked on the bill. No reply carries a
cost (nor does `/v2/stats`, which counts requests); a `faulted` job isn't charged.

## Bright Data

Scraper API, `connectors/brightdata.py`, collection in `collection/brightdata.py`. Key `brightdata_key`.

- `POST https://api.brightdata.com/datasets/v3/trigger?dataset_id=<id>` returns a `snapshot_id`; poll
  `GET /datasets/v3/progress/{id}` until `ready`; then `GET /datasets/v3/snapshot/{id}?format=json` (202 while the
  file is being built).
- One snapshot per engine per 10 prompts (`BATCH`): a snapshot returns only when all its records are done. Each input
  carries the response id as `index`, to match the records back. `raw_json` drops the `*html` and `response_raw`
  fields (~1 MB a record).
- Full schemas: `https://docs.brightdata.com/scrapers-full.json`. The fields that tell cited pages from listed ones
  are read as documented there; no reply with them has been read yet (`COVERS` in `extraction/parsers/brightdata.py`
  has no dates).
- `links_attached[]` are the links in the answer's text.
- No products, ads, places or search queries are read from its replies.

| Engine | Dataset | Notes |
|---|---|---|
| ChatGPT | `gd_m7aof0k82r803d5bjm` | needs `require_sources: true`, or the citations come back empty; a job then takes 5–8 min. Can return fewer records than it was sent. `search_sources[]` and `search_sources_more[]`: the pages the search found |
| Gemini | `gd_mbz66arm2mf9cu856y` | `citations[].cited`: false for a page that is only listed |
| AI Overview | `gd_mfz5x93lmsjjjylob` (Google SERP) | takes `keyword`; the overview in `aio_markdown` / `aio_citations`, often without citations; about one search at a time, ~3.5 min each |
| AI Mode | `gd_mcswdt6z2elth3zqr2` | citation urls are home pages only |

Prices are in credits, one per record (`PROVIDER_PRICES["brightdata"]` in `src/config.py`); the v3 replies carry no
cost.

## Azure OpenAI

`connectors/azure_openai.py`, the only LLM client: a model from another vendor needs its own connector. Secrets
`AZURE_OPENAI_ENDPOINT` (the resource's `/openai/v1` endpoint) and `AZURE_API_KEY`. How the analyses use it:
[llm_analysis.md](llm_analysis.md).

- **Deployments.** Models are Azure deployment names, so the resource needs deployments with exactly the names the
  code uses: `gpt-4.1-mini-global-batch` (Global Batch type: the queue's batches) and `gpt-4.1-mini-global-standard`
  (Global Standard: `llm_analysis.py --sync` and `--item`, and the evaluation); `gpt-6-luna-global-standard` has
  no batch deployment, so an analysis on it lists only `sync:` models and runs through the sync pool. They are set
  in `config.TASKS` (`batch_models`, `sync_models`) or in an analysis's own `models:`; a model named there with no
  deployment of that name fails as a configuration error (below). Requests in parallel and rate-limit waits per sync
  deployment: `config.LLM_SYNC` ([llm_analysis.md](llm_analysis.md#on-the-queue)).
- **Request parameters per model family** (`config.LLM_MODELS`, matched on the deployment name's prefix): gpt-5 and
  later reasoning models take `max_completion_tokens` (which includes the hidden reasoning) and `reasoning_effort`,
  no temperature; gpt-4.1 takes `max_tokens` and `temperature`. A parameter a model doesn't accept fails every
  request with HTTP 400.
- **Enqueued-token limit:** a global batch deployment holds only so many input tokens in open batches
  ([llm_analysis.md](llm_analysis.md#on-the-queue)).
- **Errors:** a wrong key, endpoint or deployment name (`CONFIG_ERRORS`) stops the run without using an attempt;
  unreachable, 429 or 5xx (after the client's own 3 retries) leaves the jobs for a later tick.
- **Cost:** the tokens of each reply × `LLM_PRICES` in `src/config.py`. Azure serves part of each batch's fixed prompt
  from its cache; cached input tokens are counted in full, the bill doesn't, so the bill is lower than the estimate.
