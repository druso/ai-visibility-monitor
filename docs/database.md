# Database

Everything the tool collects and derives is in one database: **Postgres** when `DATABASE_URL` is set (a deployed
instance), otherwise **SQLite** in `data/geo.db`, which the app creates on first use (local
development). Both have the same tables and column types. The schema is in `src/storage/schema.sql` (SQLite) and
`src/storage/schema_pg.sql` (Postgres); the app creates it on first connect, and applies it again when the code has a
newer version of it than the database (`schema_version`). How to write SQL both accept and how to change the schema:
[development.md](development.md#database-code).

Read-only access (the MCP server's roles, which tables they can read): [mcp.md](mcp.md#the-database-roles).

Conventions:
- Dates and timestamps are ISO 8601 **text** in UTC: `run_date` is `YYYY-MM-DD`; timestamps are like
  `2026-11-05T14:28:00+00:00`, or `2026-11-05 14:28:00` for column defaults.
- Flags are integers 0/1. Lists inside a column are JSON text.
- `responses.raw_json` is the provider's full reply, gzip-compressed JSON (`bytea` / BLOB).

## Concepts

What the database holds, each thing defined here once; [Tables](#tables) says where it is stored.

- **Run**: one collection, by one provider on one day. It asks every active **prompt** of every engine.
- **Answer** (`responses`): one engine's reply to one prompt in a run. The provider's reply is kept whole (`raw_json`);
  everything below down to *search query* is read from it by a parser, and read again when the parser changes.
- **Page** (`pages`): a web page, whoever uses it and however its URL was written (`url_key`). Its text is fetched
  separately: each distinct text is a **page version**.
- **Source** (`sources`): an answer's use of a page. One row per page and answer, however often and in whatever ways the
  answer uses it. An image's page is not a source, nor is the page of an ad, an offer or a place,
  unless the answer cites it too.
- **Role** (`sources.role`): how the answer uses the page.
  - `cited`: the answer points at it, as the basis of something it says or as a link to follow. Every citation figure
    counts these, and only these are fetched and analysed.
  - `listed`: the engine shows or found it for this answer, and the answer points at it nowhere (Gemini's Sources panel,
    the pages ChatGPT's search found).
  - NULL, unknown: the reply names the page and doesn't tell which of the two it is. An answer with unknown roles is
    in no citation figure: neither in the count nor in the total it is a share of.
- **Marked, linked** (`sources.marked`, `sources.linked`): how a `cited` page is pointed at. *Marked*: by a source mark
  or the engine's list of citations; *linked*: by a link in the answer's text. A page can be both; a `listed` one is
  neither; both are NULL when the role is unknown.
- **Rank** (`sources.rank`): the page's place among the answer's pages of the same role, 1 first, by first appearance;
  cited pages that are only linked come after the marked ones.
- **Quote** (`quotes`): a passage tied to a source: `page`, one of the page the engine pointed at; `answer`, the part of
  the answer the page backs.
- **Not told** (`responses.not_told`): the things this one reply couldn't tell, by their names in `coverage`,
  so that "it has none" and "it doesn't say" stay apart.
- **Coverage** (`coverage`): what a provider's replies for an engine can hold (`cited`, `listed`, `organic`, `products`,
  `ads`, `places`, `search_queries`), and since when; without a date, it is only documented. An answer without products
  shows none only if its provider and engine cover products and its run is not older: a count of any of these is over
  the answers it covers.
- **Organic result** (`organic_results`): one of Google's search results shown under an AI Overview. SEO: never a source.
- **Placement** (`placement` of products, ads and places): `answer`, in the AI's answer; `results_page`, on Google's page
  around it, whether or not that shows an AI Overview.
- **Product** (`products`): one product card the engine shows, not the product itself: the same one in two answers is
  two rows.
- **Offer** (`offers`): one merchant's price for a product, and the only place a product's price is. A card with a price
  that doesn't say whose has one offer without a merchant; a card with neither has none.
- **Ad** (`ads`): an advertisement that was shown. Its `kind` is the engine's: `product` or `text`, NULL when it doesn't
  say.
- **Place** (`places`): one place on the answer's map.
- **Search query** (`search_queries`): a search the assistant ran to write the answer.
- **Brands of products, ads and places** (`product_brands`, `ad_brands`, `place_brands`): the tracked brands in a
  product's name, an ad's advertiser or title, a place's name. Never mentions: those are the answer's text alone.
- **Mention** (`mentions`, `page_mentions`): a tracked **brand** named in an answer's text or a page's.
- **Site, domain type, owner**: a page's domain, what kind of site it is, and whose it is, ours, a competitor's or a
  third party's ([Domain types](#domain-types)).
- **Analysis**: an LLM reading of an answer or a page version, defined by the instance
  ([llm_analysis.md](llm_analysis.md)).

## Tables

```mermaid
erDiagram
    prompts ||--o{ responses : "asked as"
    runs ||--o{ responses : "collects"
    responses ||--o{ sources : "uses"
    pages ||--o{ sources : "is used in"
    sources ||--|{ source_urls : "given as"
    sources ||--o{ quotes : "has"
    quotes ||--o{ quote_checks : "checked in"
    page_versions ||--o{ quote_checks : "checks"
    responses ||--o{ organic_results : "SEO results"
    responses ||--o{ products : "shows"
    products ||--o{ offers : "sold as"
    responses ||--o{ ads : "shows"
    responses ||--o{ places : "shows"
    responses ||--o{ search_queries : "searched"
    products ||--o{ product_brands : "names"
    ads ||--o{ ad_brands : "names"
    places ||--o{ place_brands : "names"
    brands ||--o{ product_brands : "named in"
    brands ||--o{ ad_brands : "named in"
    brands ||--o{ place_brands : "named in"
    responses ||--o{ source_redirects : "cites through"
    responses ||--o{ mentions : "names"
    brands ||--o{ mentions : "named in"
    pages ||--o{ page_versions : "fetched as"
    pages |o..o{ pages : "alias_of (no FK)"
    page_versions ||--o{ page_mentions : "names"
    brands ||--o{ page_mentions : "named in"
    prompts ||--o{ prompt_analyses : "has switched on"
    responses ||--o{ analysis_results : "analysed as"
    page_versions ||--o{ analysis_results : "analysed as"
    jobs ||--o{ analysis_results : "produced"
    analysis_results ||--|{ analysis_fields : "flattened as"
    brands |o--o{ domains : "owns or is resold by"
    pages ||--o| page_facts : "described by"
    responses ||--o| answer_facts : "described by"
    sources ||--o| source_facts : "described by"

    prompts {
        int id PK
    }
    brands {
        int id PK
    }
    runs {
        int id PK
    }
    responses {
        int id PK
        int run_id FK
        int prompt_id FK
        text extractor_version
        text extracted_hash
    }
    sources {
        int id PK
        int response_id FK
        int page_id FK
        text role
    }
    source_urls {
        int id PK
        int source_id FK
    }
    quotes {
        int id PK
        int source_id FK
        text kind
    }
    quote_checks {
        int quote_id PK,FK
        int version_id PK,FK
    }
    organic_results {
        int id PK
        int response_id FK
        text url_key "matches pages.url_key, no FK"
    }
    products {
        int id PK
        int response_id FK
    }
    offers {
        int id PK
        int product_id FK
        text url_key "matches pages.url_key, no FK"
    }
    ads {
        int id PK
        int response_id FK
        text url_key "matches pages.url_key, no FK"
    }
    places {
        int id PK
        int response_id FK
        text url_key "matches pages.url_key, no FK"
    }
    search_queries {
        int id PK
        int response_id FK
    }
    product_brands {
        int product_id PK,FK
        int brand_id PK,FK
    }
    ad_brands {
        int ad_id PK,FK
        int brand_id PK,FK
    }
    place_brands {
        int place_id PK,FK
        int brand_id PK,FK
    }
    coverage {
        text provider PK
        text engine PK
        text object PK
    }
    source_redirects {
        int id PK
        int response_id FK
    }
    mentions {
        int response_id PK,FK
        int brand_id PK,FK
    }
    pages {
        int id PK
        text url_key UK
        int alias_of "soft link"
        int current_version_id "soft link"
    }
    page_versions {
        int id PK
        int page_id FK
    }
    page_mentions {
        int version_id PK,FK
        int brand_id PK,FK
    }
    analyses {
        text name PK
        text version PK
    }
    prompt_analyses {
        int prompt_id PK,FK
        text analysis PK
    }
    analysis_results {
        int id PK
        int response_id FK
        int version_id FK
        int job_id FK
    }
    analysis_fields {
        int result_id PK,FK
    }
    jobs {
        int id PK
        text item_key "soft link to its item"
    }
    domains {
        text domain PK
        int brand_id FK
    }
    page_facts {
        int page_id PK,FK
        int version_id FK
    }
    answer_facts {
        int response_id PK,FK
    }
    source_facts {
        int source_id PK,FK
    }
    scheduler_state {
        text task PK
    }
    ticks {
        int id PK
    }
```

Soft links (not enforced): `pages.current_version_id`, `pages.alias_of`, the `url_key` of `organic_results`, `offers`,
`ads` and `places` ↔ `pages.url_key`, `domains.domain` ↔ the `domain` of `pages` and of those four, `jobs.item_key` ↔
its item, `prompt_analyses.analysis` and `analysis_results.analysis` / `version` ↔ `analyses`. SQLite also has
`answers_fts` (search index, keyed by `response_id`). One view, `source_details` (see [Light
analyses](#light-analyses)). Foreign keys to `runs`, `pages` and `jobs`, and `responses.prompt_id`, don't cascade; the
brand columns of `domains` and the facts tables, and `page_facts.version_id`, are set NULL; every other foreign key
(`prompt_analyses.prompt_id` included) cascades on delete.

Two kinds of derived data:
- **Extracted** (`extraction.store.extract()`): what a raw reply contains: answer text, sources, URL variants, quotes,
  organic results, products, offers, ads, places, search queries. Written once when the answer arrives; rewritten only
  by a new extractor version, **in place on each row's natural key**, so ids survive and analyses can point at them. A
  row the fixed parser no longer produces is deleted, with what hangs off it.
- **Analysis**: brand mentions, the brands of products, ads and places, quote checks, light analyses, LLM analyses.
  Reads extracted data, writes only its own tables; can be rebuilt at any time.

**What we track (configuration).** Edited in the app, logged in `config_changes`; the seed files fill only empty
tables ([development.md](development.md#conventions)).

| Table | One row per | Main columns |
|---|---|---|
| `prompts` | prompt | `number` (as in prompts.csv), `group_code`/`group_name` (the prompt's group, as in prompts.csv), `text` (unique; a reworded prompt is a new row), `external_id` (the same prompt's id in another tracking tool, for comparison), `branded` (1 = names one of our brands; recomputed when our brands change), `active` (0 = switched off), `intent`, `weight` (in the actions' score, default 1) |
| `brands` | tracked brand | `name`, `kind` (`own`, `own_property`, `competitor`), `patterns` (JSON list of case-insensitive regexes, written with plain spaces: they are matched on the text with every run of whitespace, non-breaking spaces and line breaks included, read as one space) |
| `domain_labels` | labelled domain | `domain` (applies to subdomains), `type` (domain types below), `brand` (name: owner of an official site, brand resold), `source` (where the label came from: the CSV's own value, e.g. `hand`; `app` when set in the app), `note` |
| `settings` | setting | `key`, `value` (JSON); the keys are below |
| `annotations` | note on trend charts | `date`, `engine` (NULL = all), `text`. The trend charts also mark each analysis version's creation (`analyses.created_at`) |
| `analysis_backfills` | backfill asked in the app | `analysis`, `prompt_ids` (JSON; NULL = those switched on), `date_from`, `requested_at`, `editor`, `done_at`, `n_queued` (set by the tick; how many of each kind: in `config_changes`) |
| `config_changes` | configuration change, backfill or retry by hand | `at`, `editor`, `table_name`, `key`, `old`, `new` (JSON; NULL = added / deleted) |

The `settings` keys:

| Key | Value |
|---|---|
| `scheduler` | `{"enabled": …}`: the pipeline's on/off switch (Pipeline page) |
| `schedule` | `{"collect_every_days": n}`: days between scheduled collections (Configuration › Schedule; default `config.SCHEDULE`, weekly) |
| `actions` | the action rules' thresholds and lever weights (0 turns a rule off) that differ from `config_tables.ACTION_DEFAULTS`; no row until one is changed in the app, and a key the code doesn't know is ignored |
| `main_analysis` | the name of the main LLM analysis: what Overview, Sources, Actions and the MCP server report, and whose missed brands and false-match flags are read ([llm_analysis.md](llm_analysis.md#analyses-side-by-side)) |
| `report.<analysis>` | which fields and values the core reads, for the Perception page, the action rules and the brand candidates: `headline` (`field`, `value`, `label`, `weak`, e.g. `prominence`, `key`, "Key rate", `[passing]`), `tone` (`field`), `risks` and `strengths` (each a list of objects: `field`, `enum`, `quote`), `stances` (`field`, `weak`), `missed_brands_field`; every section, `label`, `quote` and `weak` optional ([what each turns on](llm_analysis.md#what-the-core-reads-in-an-analysis)). Seeded from `analyses/<name>/report.yaml`; a change is not a new analysis version |
| `explain.<analysis>` | what each field and value of the analysis means, for the dashboard's explanations; seeded from `analyses/<name>/explain.yaml` |
| `eval.<analysis>` | the published eval run ([llm_analysis.md](llm_analysis.md#evaluation)): `version` (the analysis version it measured), `date` (the run's folder name), `model`, `cases`, `runs`, `case_pass` (share of case × runs passed), `fields` (pass rate per field, e.g. `risks`, `risks.booking`). A field counts as evaluated only while `version` is the current one |

`report.<analysis>` and `explain.<analysis>` are checked on save (`config_tables.report_problems()` /
`explain_problems()`), the fields and values a report names against the analysis's schema too. A stored one is read
by its form alone: one that fails that check reads as missing, and a section or key the code doesn't know is ignored.

A brand rename updates `domain_labels.brand`. Past LLM results keep the old name (in their false-match field, and in
`confirmed_false_matches`); readers map old names to the current one through the brand renames in `config_changes`.

**Collection.** Written by `collection/` (`src/collect.py`, or the tick).

| Table | One row per | Main columns |
|---|---|---|
| `runs` | provider per collection day | `run_date`, `provider` (`oxylabs`, `brightdata`), `started_at`, `finished_at`, `status` (`running`, `done`, `partial`), `n_jobs`, `n_failed` |
| `responses` | prompt × engine × location × sample in a run | `run_id`, `prompt_id`, `engine` (`chatgpt`, `gemini`, `google_ai_overview`, `google_ai_mode`), `location` (country code), `sample_no`, `status`, `attempts`, `request_id` (provider job id), `submitted_at`, `completed_at`, `error`, `model`, `answer_md`, `answer_text`, `raw_json`, `extractor_version` (parser version that extracted it, `extraction.extractor_version()`), `extracted_hash` (hash of the extraction output: unchanged = nothing rewritten), `not_told` (JSON list, see [Concepts](#concepts); NULL = not extracted since the column exists), `cost` and `cost_unit` (`USD`, `credits`: every finished attempt, at the price of its day; empty until one finishes; [deployment.md](deployment.md#spending)) |
| `scheduler_state` | recurring task or one-off step | `task`, `last_started` (when it last ran), `version` (text or JSON); the rows are below |

The `scheduler_state` rows:

| `task` | What it records |
|---|---|
| `collect` | `last_started`: the current collection slot, the first scheduled collection's time moved forward by whole intervals, so late ticks and manual runs don't shift the schedule |
| `tick_heartbeat` | the last tick's time, core version, commit (hosted: the instance repository's), database and the keys it sees (never their values), as JSON in `version` |
| `key_rejected` | the providers whose key was rejected, whose quota is used up or that can't be reached (Azure), and not yet working again, as JSON `{provider: {since, last, error, reason}}` in `version`, reason `key rejected`, `quota used up` or `not reachable` (`storage/alerts.py`) |
| `rebuild` | `version`: the code version of the derived data (`collection.derived.code_version()`: a hash of every parser's extractor version and `COVERS`, `light.VERSION` and `mentions.VERSION`); when the code's differs, the tick re-extracts, writes `coverage` and rebuilds brand matches, light analyses and quote checks |
| `config` | `version`: `config_tables.config_version()` the last `analysis.apply_config()` applied |
| `light` | when the light analyses were last rebuilt in full, and `analysis.light.version()` of that rebuild |
| `answer_job_keys` | one-time migration: present = the answer jobs' keys are on the hash of `answer_md` (`tasks/analyse.py`) |
| `page_refetch_off` | one-time migration: present = no fetched page carries a scheduled refetch date (`tasks/fetch_page.py`) |

The `responses.status` values (collection sets them; extraction only switches an answer between `done` and
`no_answer`, when a new parser finds an answer where there was none or the reverse) are:

| Status | Meaning |
|---|---|
| `queued` | Not sent yet. `error` "submit: …" when the provider was unreachable at the last try (no attempt used; the next tick sends it) |
| `pending` | Sent, waiting for the provider |
| `done` | Has an answer |
| `no_answer` | Google showed no AI Overview. Left out of visibility figures. |
| `failed` | Retried while `attempts < config.MAX_ATTEMPTS`. Also an Oxylabs AI Overview Google hadn't loaded or showed only part of (`error` "AI Overview not loaded" / "AI Overview truncated", see [Google answer text](#google-answer-text-oxylabs); a truncated one is kept as `done` on its last attempt), and a job whose polls kept failing for `config.POLL_ERROR_GRACE_S` (`error` "unanswered: …"). `error` "parse: …" = the reply is stored (`raw_json`) but couldn't be extracted: never sent again, re-extracted after the parser fix (`extract_all()`), then `done` |

**Extracted.** Written by `extraction.store.extract()` (see above).

| Table | One row per | Main columns |
|---|---|---|
| `sources` | page an AI answer uses | `id`, `response_id`, `page_id` (→ `pages`), `role`, `marked`, `linked`, `rank` ([Concepts](#concepts)), `title` (of a page only linked: the link's text), `source_name` (the engine's label for the site), `description` (the summary the engine showed). Unique: `response_id`, `page_id` |
| `source_urls` | distinct URL the engine gave for a source's page | `id`, `source_id`, `url` (raw: tracking tags and `#:~:text=` fragments kept), `position` (1 = first seen) |
| `quotes` | quote attached to a source | `id`, `source_id`, `kind` (`page`, `answer`), `text`, `position` |
| `organic_results` | Google organic result of an AI Overview search | `id`, `response_id`, `rank` (Google's position, unique per answer), `url`, `url_key` (to compare with `pages.url_key`; no `pages` row), `domain`, `title` |
| `products` | product card of an answer or results page | `id`, `response_id`, `placement`, `position` (the reply's order within the placement; carousels follow one another), `name`, `description`, `rating`, `reviews` (how many), `badge` (the engine's label, "Gardener's choice"). Unique: `response_id`, `placement`, `position` |
| `offers` | merchant's price for a product | `id`, `product_id`, `position`, `merchant`, `price`, `price_before` (the price struck through), `currency` (see [Prices](#prices)), `url`, `url_key`, `domain`. Unique: `product_id`, `position` |
| `ads` | ad of an answer or results page | `id`, `response_id`, `placement`, `position`, `kind`, `advertiser`, `title`, `description`, `price`, `price_before`, `currency`, `url`, `url_key`, `domain`. Unique: `response_id`, `placement`, `position` |
| `places` | place on an answer's map | `id`, `response_id`, `placement`, `position`, `name`, `category`, `rating`, `reviews`, `price` (a level, "$$", or a range, as shown), `address`, `website` (the place's own; `url_key` and `domain` are its), `url_key`, `domain`, `url` (the listing the engine took it from). Unique: `response_id`, `placement`, `position` |
| `search_queries` | search run for an answer | `id`, `response_id`, `position`, `text`. Unique: `response_id`, `position` |
| `coverage` | provider × engine × object its replies can hold | `provider`, `engine`, `object`, `since` (NULL = only documented). A copy of the parsers' `COVERS`, written by `extraction.store.write_coverage()` in every rebuild |
| `source_redirects` | Google redirect (`google.com/goto`) among an answer's sources | `id`, `response_id`, `url` (the redirect), `target` (the page it leads to), `status` (`pending`, `resolved`, `failed` = no attempt left: the answer lacks that source), `attempts`, `error`, `cost` (USD, lookups through Oxylabs), `checked_at`. Unique: `response_id`, `url`. Added by `extract()`, resolved by `collection/redirects.py`, never deleted: the raw reply has only the redirect ([development.md](development.md#extraction)) |
| search index | answer | SQLite: the FTS5 table `answers_fts`. Postgres: the generated column `responses.answer_tsv` (English stemming, GIN index). |

The `url_key` and `domain` of an offer, an ad or a place are there to compare with `pages` and `domains`: they create no
`pages` row, so nothing fetches them. Both are NULL without a URL and for Google's own links (its product viewer,
its ad redirects). An ad that shows its site has that as `domain`, whatever it links to.

The dashboard's search reads the text as a phrase (`phraseto_tsquery` on Postgres, a quoted FTS5 phrase on SQLite).
With "web search syntax" ticked, Postgres takes `websearch_to_tsquery` syntax (quotes, `OR`, `-word`; no `NEAR`) and
SQLite the FTS5 query syntax as typed, so the same query can behave differently on the two engines.

**Analysis.** Written by `analysis/`; rebuildable: `python src/rebuild.py mentions` / `quotes` / `light`.

| Table | One row per | Main columns |
|---|---|---|
| `mentions` | tracked brand named in an answer | `response_id`, `brand_id`, `first_pos` (1 = first tracked brand named), `first_char`, `mention_count`, `snippet` (text around the first match) |
| `product_brands`, `ad_brands`, `place_brands` | tracked brand in a product, an ad or a place | `product_id` / `ad_id` / `place_id`, `brand_id`. Same patterns as `mentions` (`analysis.mentions.object_brands()`); an ad's advertiser and title are matched each on its own |
| `quote_checks` | page quote × version of its page | `quote_id`, `version_id`, `found` (0/1): whether the passage is on that version (`analysis.quotes.check_quotes()`, against the source's page or the page it is an alias of) |
| `domains` | domain of a page, organic result, offer, ad, place or fetch | `type` (see [Domain types](#domain-types)), `brand_id` (role `official`: its owner; `reseller`: the brand it resells), `type_source` (`csv`, `rule:institution`, `rule:lookalike`, NULL = unclassified). Also the scraper's `route` (learned start route: Oxylabs after direct was blocked twice), `blocked_count`, `last_ok` |
| `domain_types` | domain type the instance declares | `type`, `type_group`, `role`: a copy of `settings.yaml`'s declaration, made equal to it at every start, so that `source_details` can join it. Not copied between databases |
| `page_facts` | page | see [Light analyses](#light-analyses) |
| `answer_facts` | answer with status `done` | see [Light analyses](#light-analyses) |
| `source_facts` | source | `age_days`, `organic_rank`: see [Light analyses](#light-analyses) |

**Durable.** Only added to, by extraction and the scraper: never deleted, so whatever hangs off a page (sources,
the scraper's content) survives.

| Table | One row per | Main columns |
|---|---|---|
| `pages` | page that is a source of an answer (organic results, offers, ads and places don't create pages) | `id`, `url_key` (unique), `url` (to fetch: the first URL given for it, minus fragment and tracking parameters), `domain`, `first_seen` (run date of the first answer using it). The scraper's state: `status` (NULL = never fetched, also when put off for want of Oxylabs requests, `ok`, `alias`, `gone`, `blocked`, `failed`, `skipped:social`/`pdf`/`binary`/`robots`/`unsafe`/`too_large`/`unusable`), `route` (`direct`, `oxylabs`, `oxylabs_js`; `oxylabs_youtube`, `oxylabs_reddit`: a [site method](development.md#site-methods)), `http_status` (the site's own; NULL when an Oxylabs reply names none), `last_fetched`, `next_fetch` (due again: a failed fetch's retry, a page put off by a run without Oxylabs requests left, whatever its status, or made due by hand; no scheduled refetch), `attempts` (failed fetches in a row), `last_error`, `current_version_id`, `alias_of` (the page a redirect or canonical link points to, or the one with the clean address of the same video or thread) |

`url_key` (`common.urls.url_key()`) is the URL with `https`, a lower-case host without `www.` or a default port, no
fragment, tracking tags or shop state (`common.urls.TRACKING`: `utm_*`, `gclid`, `fbclid`, `srsltid`, `mc_*`, `ref`,
`ref_src`; the shop and AI-shopping tags `oppcref`, `_gsid`, `smsclickid`, `smscode`, `cmpid`, `mkcid`, `mkevt`,
`mkrid`, `chn`, `google_free_listing_action`, `site_refer`; and `variant`, `country`, `currency`, so one product is one
page whichever variant or price list the link opened; product options such as `sku`, `size`, `color` and `lang` stay),
the other parameters sorted, uniform percent-encoding, and no trailing `/` except on the root. It never follows
redirects or `rel=canonical` (those need a fetch: the scraper records them as aliases, `pages.alias_of`), so it stays
a pure function of the URL given and re-extraction is deterministic. It identifies a page in `pages`, so its rules are
pinned by `tests/test_urls.py`, and re-extraction finds a source's page by it.

**When the rules change**, `common.urls.VERSION` is bumped. The rebuild (the tick's, after a deploy, or
`python src/rebuild.py`) then runs `extraction.store.remap_pages()` before re-extracting: each page's key is
recomputed from its old key. A page whose new key is free takes it in place. If another page already has it, the two are
one page: the one with a fetched version, or the one the other already redirects to, keeps (or takes, by swapping keys)
the new key, the other becomes its alias (`status` `alias`, `alias_of`), as a redirect would; its aliases follow, and
the earlier `first_seen` is kept. Ids never change, so versions, analyses and sources stay attached; nothing is fetched
again. `pages.url` and the `url_key` of `organic_results`, `offers`, `ads` and `places` follow the new rules too. A
second run changes nothing.

### Tracing a page back to its answers

Every fetched page leads back to why it was fetched: which answers used it, what they quoted, for which prompts. The
trace is kept by keys, never by copies:

```
page_versions ─► pages (and the pages that are its aliases) ─► sources ─► responses ─► prompts, runs
   text_md                                                      quotes      answer_md     (date, provider, engine)
   fetched_at                                                   role, rank
```

- **Nothing from the sources is copied into the scraper's tables.** Quotes and counts are read from `sources` and
  `quotes` when needed, so they stay right when a parser fix re-extracts them.
- **`url_key` is the link**, so it must stay stable (above, after the `pages` table): `pages` and the scraped content
  behind them are kept across re-extractions.
- **The version that applies to an answer** is the last one fetched on or before the answer's run date; if there is
  none, the first one after, flagged `fetched_after_answer` (the text may differ from what the engine saw).
  `quote_checks` says whether each page quote is on each version.

`page_context(con, f, version_id)` in `dashboard/queries/sources.py` assembles this per page version: the page, its
versions, brands found, links to our sites (from the perspective of the filters `f`), and every source of it or of its
aliases with the answer, prompt, engine, date, first URL as given, its answer quotes, and its page quotes with `found`
(on this version) and `found_at_answer` (on the version that applied).

### Quotes

Where the quotes come from:

- **`page`**: Gemini's `#:~:text=` fragments (≈89% of its cited sources).
- **`answer`**: Gemini's `citations[].text` (Oxylabs); AI Overview fragment and bullet `references`; AI Mode's
  `citations[].text` when it is in the answer; ChatGPT's source marks. Bright Data's Gemini and AI Overview give none.

A ChatGPT mark's quote is the text it follows in its paragraph, since the mark before it. ChatGPT's own stream gives the
mark's exact place (`chatgpt.mark_quotes()`), and the text is kept only when it is in the answer word for word and
exactly once: about 5 marks in 6. A mark under a whole list or table has no such text and gives no quote. Only when the
stream can't be read does a cited page take the paragraph above its source chip, if it is the only cited page of the
chip's domain (`chip_quotes()`). Either way a label ("Sources:") is no quote: a text that ends in ":", "·", "|" or a
dash.

A `#:~:text=` fragment (`common.urls.text_fragment()`) is decoded from `[prefix-,]start[,end][,-suffix]` to
"start … end": percent-decoded, prefix and suffix dropped; each `text=` directive of a URL is one quote.

A page quote is **found** on a version (`analysis.quotes.quote_found()`) when each part of "start … end" is in the
version's `text_md`, both read as plain text: Markdown markup (`*`, `_`, backticks, `#`, `|`, `>`, brackets) removed, typographic quotes
straightened, whitespace squeezed, lower case. Each quote is checked once per version of its source's page (or of
the page it is an alias of).

### Where each reply gives its sources

The role belongs to the engine, whichever provider scrapes it; where to read it differs. The parsers are
`extraction/parsers/oxylabs.py` and `brightdata.py`; the fields are described in [providers.md](providers.md).

| Engine | Role | Oxylabs | Bright Data (from its documentation) |
|---|---|---|---|
| ChatGPT | cited, marked | the source marks of `raw_response`, and `citations[]` of `source` `text` | `citations[]` |
| | cited, linked | links in `markdown_json`, minus ads and `help.openai.com` | `links_attached[]`, minus the same |
| | listed | `citations[]` of `source` `search`, and the search's pages in `raw_response` | `search_sources[]`, `search_sources_more[]` |
| Gemini | cited, marked | `citations[]` | `citations[]` with `cited` true |
| | cited, linked | links in `markdown_text`, minus images and Google hosts (`gstatic.com`, Maps, search) | `links_attached[]` |
| | listed | `additional_results.sources_results[]` | `citations[]` with `cited` false |
| AI Overview | cited, marked | `source_panel.items[]`, then every fragment's and bullet point's `references`; in an unknown shape, every link | `aio_citations` |
| AI Mode | cited, marked | `citations[].urls[]`, redirects swapped for their page; title and site name from `links[]` | `citations[]` (home pages only) |
| | cited, linked | none | `links_attached[]` |

**ChatGPT on Oxylabs is read twice.** The stream's marks and the `text` origin must name the same pages. The roles of the
whole answer are unknown when they don't, or when the answer shows source chips and neither names a page: an answer
missing from a figure is better than one that counts everything the search found as cited. Source health then flags the
run ([deployment.md](deployment.md#the-tick), "Source health"). When only one of the two can be read, it is used. Pages whose only
origin is `images`, `shopping` or `offers` are no sources. Replies from before 18 November 2026 have no origins: the
stream alone gives their cited and listed pages, and `listed` is not told where it holds no search.

**Gemini on Bright Data**: when a citation lacks the `cited` flag, the answer's roles are unknown.

Bright Data's AI Overview sources are often empty (about 4 answers in 10, against 3% on Oxylabs).

### Prices

`price` and `price_before` are numbers, never negative; `currency` says of what (`extraction/parsers/common.py`,
`price()`):

- **The amount** is the number the reply gives, else the one read from the text it shows ("€1,187.30", "1.187,30 €",
  "Was €57"). A text that isn't one plain amount gives NULL, never a guess: a range, "From €417", "Usually €71" (a usual
  price is no earlier one), "€34/mo", "5 off", or "1.187", which can be either of two numbers.
- **The currency** is the code the reply gives. Without one it is the currency symbol or three-letter code shown (`$`,
  `CHF`); a symbol is never turned into a code, since several currencies share one. So sum or compare prices only within
  one value of `currency`.

### Google answer text (Oxylabs)

Google's JSON drops the names of the places it shows as cards (a title, a rating, Call/Directions/Website, a
description), so an AI Overview or AI Mode answer read from it loses the brands that matter most. Both engines are
therefore read from Oxylabs' `markdown` output (`output: ["json", "markdown"]`). The json still gives the sources
and the organic results.

- **The reader** (`answer_md()` in `extraction/parsers/google.py`): the first loaded section under an "AI Mode
  reply for …" / "AI Mode replied:" heading, skipping the identical-looking answers to "People also ask" questions,
  cut at the first of: the copy button, an h1 (`# Shared`), the follow-up quiz, the sources panel (a list item
  starting with an image, a lone gstatic favicon or thumbnail, a "Site·Author" line), "Show all", "AI responses may
  include mistakes". Images, chips, card buttons, ratings and review counts are dropped.
- **Source chips and product cards** (`clean()`): a source chip in the answer is a word joiner (U+2060), the source's
  name and maybe "+N", at the end of a line; it is dropped, so a source whose name is a brand's isn't a mention of it
  (the source itself comes from the json). A product card is a link to Google's product viewer whose text ends "Go to
  product viewer dialog for this item.": within the text in an AI Overview, the product name glued to that phrase; in
  AI Mode a block (image, name, price, merchant). Only the product name stays: it is the answer naming the product,
  while price and merchant are shopping data.
- **Highlight marks** (`[Highlight start]`, `[Highlight end]`) are dropped with the spaces Google puts around them.
- **Links in the text** to Google's redirects (`[text](/goto?url=…)`) keep only their text.
- **Read from the json** (answers without markdown, and the AI Overview quotes of its sources): the local-pack
  button labels glued before a text ("Call Directions Website Best for…") are stripped only before a capitalised
  word, so "Call ahead to book" keeps its first word (`strip_buttons()`).
- **Incomplete AI Overviews are collected again** (`incomplete()` in `extraction/parsers/oxylabs.py`, checked when a
  job is fetched): the job fails, so the tick's `--retry-failed` resends it. *Not loaded* (~15% of pages: "Loading..."
  / "Show more" where the overview should be, sometimes after "Can't generate an AI overview right now. Try again
  later."; the json then shows none, which would otherwise read as `no_answer`) stays `failed` after the last attempt.
  *Truncated* (Google itself showed only part): the answer's last line ends with ":", or is a short line (under 80
  characters, not a list item or table row) without closing punctuation, i.e. a title with nothing under it; or
  "Loading..." follows within 300 characters after the answer's end marker (only the first sentence loaded). A
  truncated answer is stored as it is on the last attempt.
- **No markdown, no place names.** An answer stored without the `markdown` output has unnamed place cards. The json can't recover them: the cards' references point to "Google" or to the
  article backing them, never to the place, and sometimes to another brand, which would make a false mention.

### Gemini answer text (Oxylabs)

Gemini's `markdown_text` shows pictures and videos between the paragraphs: an image whose alt text is the page's
title, then a caption line ("<caption>. Source: <site> / <page title>"), and video cards (the platform's logo, the
duration, the video's title, "YouTube · <channel>"). `gemini_md_clean()` in `extraction/parsers/oxylabs.py` drops
them and every other image from `answer_md`, as the Google engines' source chips are dropped: a site or creator
naming a brand isn't the answer naming it. A "Source:" line not under an image stays; links are still read
from the full markdown. An answer without images is stored as it is.

**Page content.** Written by the `fetch_page` task (`tasks/fetch_page.py`).

| Table | One row per | Main columns |
|---|---|---|
| `page_versions` | page × distinct content | `page_id`, `fetched_at`, `content_hash` (of the normalised text), `final_url`, `title`, `description`, `site_name`, `lang`, `published`, `modified`, `word_count`, `text_md` (main text, Markdown; of a video its title, description and transcript, of a thread its post and comments), `links` (JSON list of `{url, text}`: the page's outbound links, not sources), `meta_types` (JSON list: `og:<og:type>` and the JSON-LD `@type` values), `html_gz` (current version only: gzip HTML, or on a [site method](development.md#site-methods)'s route its JSON reply, a Reddit one without its users), `route`, `location` (country asked of Oxylabs, `SCRAPER["location"]`; NULL on the direct route, which fetches from wherever the code runs, and for YouTube), `cost` (Oxylabs routes: estimated USD), `extractor_version` (`scraping/extract.py` `VERSION` that read the text; NULL = before versions: read again by `rebuild.py pages`) |
| `page_mentions` | tracked brand named in a page version | `version_id`, `brand_id`, `first_pos`, `first_char`, `mention_count`, `snippet` |

**Job queue.** Written by `jobqueue.py` and the tasks, worked by `tick.py`.

| Table | One row per | Main columns |
|---|---|---|
| `jobs` | task × item × version | `task` (`analyse_answer`, `analyse_page`, `fetch_page`), `item_key` (text: `<analysis>:<response id>:<md5 of answer_md, 16 hex>`, `<analysis>:<page id>:<version id>`, `<page id>:<due>`), `version` (the task's version; LLM tasks: the analysis's), `status` (`queued`, `running`, `waiting` = in an external batch, `done`, `failed`, `skipped` = dropped from the queue since its version was no longer current), `priority`, `run_after` (retry backoff), `attempts`, `last_error` (below), `rejected` (LLM tasks: the last reply a check rejected, cut at 8 KB), `locked_until`, `external_id` (Azure batch id), `model`, `output` (validated JSON), `input_tokens`, `output_tokens`, `cost` (USD, over all attempts), `created_at`, `updated_at` (last change; the monthly Azure limit sums the `cost` of the LLM jobs updated this month) |
| `ticks` | run of `tick.py` | `started_at`, `finished_at` (NULL = killed), `summary` |
| `logs` | run of the tick or a CLI script | `source` (`tick`, `collect`, `scraper`, `llm_analysis`, `rebuild`), `started_at`, `finished_at` (NULL = running or killed), `status` (`running`, `ok`, `error`), `summary`, `text` (all its output; `storage/logs.py`) |
| `llm_batches` | Azure OpenAI batch | `batch_id`, `task`, `model`, `n_jobs`, `submitted_at`, `status` (Azure's, as last polled; `gone` = Azure answered 404, its jobs queued again), `polled_at`, `finished_at`, `request_counts` (JSON), `errors`, `input_gz` / `output_gz` (the request and result lines, gzip) |

`jobs.last_error` says what failed: `fetch: …` / `store: …` (a page fetch or its storage; `store: …` also an LLM
reply that couldn't be stored), `request: …` (an LLM request that couldn't be built), `reply rejected: …` (a reply
that failed a check; this reason is fed back to the model on the retry), `batch <status>: …` (an Azure batch that
ended without a reply for the job), "the run working on this job stopped before it finished" (its lock expired:
the tick died); otherwise the exception, or Azure's status, body and request id (`content_filter` in it: the job
failed at once). A retry by hand keeps it.

**The schema's version.** `schema_version`: one row, `version`, the `db.SCHEMA_VERSION` whose schema the database has.
Written by the process that applied it. `db.copy()` leaves it out, since the target has its own, and the MCP server's
role can't read it ([development.md](development.md#database-code)).

**LLM analysis.** Definitions loaded from `analyses/<name>/` (`rebuild.py analyses`), results written by the queue
tasks `analyse_answer` and `analyse_page` (`tasks/analyse.py`); [llm_analysis.md](llm_analysis.md).

| Table | One row per | Main columns |
|---|---|---|
| `analyses` | analysis × version | `name`, `version` (hash of config, prompt and schema), `is_current` (the one the sweep uses), `config` (`analysis.yaml` as JSON), `prompt`, `schema` (JSON, with its placeholders), `created_at` |
| `prompt_analyses` | prompt × analysis switched on | `prompt_id`, `analysis`, `since` (UTC date switched on: answers from runs on or after it are analysed) |
| `analysis_results` | analysis × item | `id`, `analysis`, `version`, `item_type` (`answer`, `page`), `response_id` (answer) or `version_id` (page version), `job_id`, `model`, `status` (`ok`; `false_match`: every trigger brand found is a false match confirmed by hand, left out of figures), `output` (the validated JSON), `created_at` |
| `confirmed_false_matches` | brand × item confirmed by hand as a false match on Data quality (what a confirmation does: [llm_analysis.md](llm_analysis.md#results)) | `item_type` (`answer`, `page`), `item_id` (response id or page version id), `brand`, `editor`, `at` |
| `analysis_fields` | value in a result | `result_id`, `record` (top-level list or object; `''` for a top-level scalar), `position` (1… in a list of objects, else 0), `field` (path inside, dots between levels), `n` (1… in a list of scalars, else 0), `value` (text), `number` (numbers and booleans) |

Deleting a `responses` row deletes its sources (with their URLs, quotes and checks), organic results, products (with
their offers), ads, places, search queries, mentions and analysis results (not its pages). Deleting a brand (in the app)
deletes its mentions and its rows in `product_brands`, `ad_brands` and `place_brands`; its domain labels lose it. A
brand named by a current analysis can be neither renamed nor deleted.

### Light analyses

Cheap, deterministic facts (no LLM, no fetch) in `analysis/light.py`, written where the data arrives and rebuilt in full
when brands, labels or a rule change (where they run, the `VERSION` bump: [development.md](development.md#light-analyses)).

**Text facts** (`analysis/text.py`), the same columns for answers (`answer_facts`, from `answer_md`) and pages
(`page_facts`, from the current version's `text_md`): `words` (plain text, Markdown and URLs removed), `headings`,
`question_headings` (ending in `?`), `list_items`, `tables`, `md_links`, `prices` (amounts with USD, $,
EUR, €, GBP, £, ISK or kr), `max_year` (latest year 2000–2099 named, outside URLs).

**Brand order**, on both, from `mentions` / `page_mentions`: `n_brands`, `first_brand_id`, `names_ours`, `ours_first`
(NULL when no tracked brand is named).

`page_facts`, one row per page (an alias page gets its target's content; a page never fetched gets only the URL
rules): `version_id`, `page_type`, `type_rule` (the rule that set it), `is_home` (path `/` or a language root:
`/en`, `/en-us/`, `/index.html`), `path_depth`, text facts, brand order, `links_to_ours` (outbound links to our own
sites).

`page_type` (`analysis/pages.py`), the first rule that matches. The instance's words are those of its `page_words`
([configuration.md](configuration.md#page-type-words)):

1. On a domain whose type has the role `social`: `video` (YouTube, TikTok, Instagram reels, Facebook videos, Vimeo
   URLs), else `social_post`.
2. On one whose type has the role `forum`, unless `is_home`: `thread`.
3. `is_home`: `home`.
4. `product`: a path segment is, or starts with followed by `-`, `product`, `products` or one of the instance's
   `product_paths` (so `products-from-the-north`); or the page's types (`meta_types`) include Product, Offer,
   AggregateOffer or one of the instance's `product_schemas`, and no article type (a Product nested in a blog post's
   JSON-LD is no shop).
5. Not fetched: `unknown` (rules 1–4 work from the URL and the domain alone).
6. `listing`: a ranking title ("best …" except best time/way/month/season/price/deal, "top 5", "5 best", "10 … to
   try", "the finest … picks", "… vs …", "versus", "compar…", "alternatives"; also "10 … to" one of the instance's
   `listing_verbs`, and "most …", "top …" or a number before one of its `listing_nouns`), or 3 or more tracked brands
   named in its headings (a section per brand; a review naming others in passing isn't one).
7. `article`: types Article, NewsArticle, BlogPosting or `og:type` article; or dated (`published`) with 300+ words.
8. Otherwise `other`.

`answer_facts`, one row per `done` answer: text facts, brand order, `n_cited`, `n_listed` (sources by role),
`n_linked` (cited sources linked in the text, counted in `n_cited` too), `n_cited_domains` (cited sites), `cited_ours`
/ `cited_competitor` / `cited_third_party` (cited sites by owner: **a site counts once per answer**, however many of
its pages the answer cites; they add up to `n_cited_domains`), `cited_unclassified` (of the third-party ones, not
classified yet), `cites_ours`, `links_ours` (one of our sites is cited; is linked in the text: 0/1). Site shares are
measured this way: e.g. our share = `SUM(cited_ours) / SUM(n_cited_domains)`. The dashboard's citation metrics count
the same way from `source_details`, so that a perspective narrows "ours" to one brand's sites. In the facts of answers
and pages "ours" is all our brands, whatever the perspective.

`source_facts`, one row per source: `age_days` (the answer's run date minus the page's `published` date, from its
current version; NULL if unknown or later than the answer; approximate, as the current version may be later than
the one the engine saw; known only for fetched, dated pages), `organic_rank` (AI Overview sources: the page's rank in
the same search's organic results, matched on `url_key`).

The view **`source_details`** joins every source with its answer (engine, provider, run date), page, domain
(`domain_type`, `type_group`, `domain_role`, `domain_brand`, `owner`), `page_type` and source facts.

### Domain types

From `domain_labels` (one row per domain, applying to its subdomains unless a more specific row exists; seeded from
the configuration's `domain_types.csv`, then edited in the app). The types are the instance's own, declared in its
`settings.yaml` with a group, which the figures show, and where the code must do something with them a role
([configuration.md](configuration.md#site-types)); the table `domain_types` holds them for `source_details`
(`type_group`, `domain_role`). The code asks for a type's role, never for its name. A domain without a label goes through
two rules (`analysis/domains.py`, `classify()`), which give types named after a role:

1. **Institution:** `.gov`, `.edu`, `.mil`, `.int`, or `.gov.<cc>`, `.govt.<cc>`, `.edu.<cc>`, `.ac.<cc>`,
   `.mil.<cc>` → `institution`.
2. **Lookalike:** the domain without its TLD, folded to `a-z0-9` (lower case, accents removed, `ð` → `d`, `þ` → `th`,
   `æ` → `ae`, `ø` → `o`, dots and hyphens dropped), contains a tracked brand's folded name (`Orchard Hall` →
   `orchardhall`, so `orchardhall-tickets.com`) → `reseller` of that brand (the longest name if several). Folded names
   under 6 letters are skipped.

Else `unclassified`.

**Labelling** (Configuration › Domain labels, or the seed CSV): `python src/rebuild.py domains --unclassified` lists
the unclassified domains by the answers citing them, the worklist. **Every tracked brand's own site needs a label**,
or the lookalike rule calls it a reseller of itself (so do other businesses named after a brand or its
place). Check a lookalike hit's homepage before trusting it: other businesses share brand names (a restaurant abroad, a
place with a similar name); a wrong hit becomes a label (`official`, no brand).

**Owner** (in `source_details` and `answer_facts`, never stored): `ours` = a type with the role `official` and
a brand of kind `own` or `own_property`; `competitor` = the same with a competitor brand; `third_party` = everything
else, resellers of our brands included. This owner doesn't depend on the perspective chosen in the dashboard: under one
brand, the dashboard and the MCP server show the `ours` sites of your other brands as `our_other_brands`
(`metrics.site_owner()`, [development.md](development.md#dashboard)).

## Known limits

- **Domain labels** cover only the domains labelled so far (and the two rules); the rest is `unclassified` until
  labelled, so owner and type shares are of the labelled part.
- **Page types** are rules on the URL, the page's metadata and its headings: reliable for `home` and `listing`,
  rougher for `article` and `other`, where guides, company pages and FAQs blur.
- **`age_days`** is known for about a fifth of sources (fetched pages with a published date).
- **An engine's error message can be stored as an answer** (a Gemini "Sorry, something went wrong" as `done`): it
  counts as an answer naming no brand.
- **An ad card inside an answer can count as a mention** (a marketplace's "<Brand> offers" card in
  ChatGPT's answer text). The ads ChatGPT gives apart (`ads`) never do.
- **Products, offers, ads and places are stored and in no figure yet:** no dashboard page or MCP tool reads them.
- **An offer's or ad's `domain` can be a tracker's:** some links go through an ad network, and the shop behind isn't
  known. AI Mode's ads have none: they link to Google's redirect and show no site.
- **The offers under one ChatGPT product card** can be for other products than the card's.
- **A results page's shopping ads, hotels and local pack** are in the replies and not read
  ([providers.md](providers.md#products-ads-and-places)); `coverage` doesn't claim them.
- **Bright Data's sources** are mapped from its documentation; its AI Overview sources are often empty
  ([Where each reply gives its sources](#where-each-reply-gives-its-sources)).

## Example: visibility

The share of answered, non-branded prompts that mention your brand, by provider and engine. This is the
dashboard's "Visibility, non-branded".

```sql
SELECT ru.provider, r.engine,
       AVG(CASE WHEN m.response_id IS NOT NULL THEN 1.0 ELSE 0 END) AS visibility,
       COUNT(*) AS answers
FROM responses r
JOIN runs ru ON ru.id = r.run_id
JOIN prompts p ON p.id = r.prompt_id
LEFT JOIN mentions m ON m.response_id = r.id
     AND m.brand_id = (SELECT id FROM brands WHERE name = 'Your Brand')
WHERE r.status = 'done' AND p.branded = 0
GROUP BY ru.provider, r.engine
ORDER BY 1, 2;
```

## Example: most cited pages, with their quotes

Pages cited by the most answers, with the engines citing them and one passage they quoted.

```sql
SELECT p.url, p.domain, COUNT(DISTINCT s.response_id) AS answers,
       COUNT(DISTINCT r.engine) AS engines,
       MAX(q.text) AS a_page_quote
FROM sources s
JOIN pages p ON p.id = s.page_id
JOIN responses r ON r.id = s.response_id
LEFT JOIN quotes q ON q.source_id = s.id AND q.kind = 'page'
WHERE s.role = 'cited'
GROUP BY p.id, p.url, p.domain
ORDER BY answers DESC
LIMIT 20;
```

## Example: an analysis's risks per engine (LLM analysis)

For an analysis whose schema has a `risks` list of objects with a `risk` field:

```sql
SELECT r.engine, f.value AS risk, COUNT(DISTINCT x.id) AS answers
FROM analysis_results x
JOIN analysis_fields f ON f.result_id = x.id AND f.record = 'risks' AND f.field = 'risk'
JOIN responses r ON r.id = x.response_id
WHERE x.analysis = 'my_analysis' AND x.status = 'ok'
GROUP BY 1, 2 ORDER BY 1, 3 DESC;
```

## Example: our passages that engines quote, and whether they are still there

```sql
SELECT p.url, q.text AS passage, COUNT(DISTINCT s.response_id) AS answers, k.found AS on_current_version
FROM quotes q
JOIN sources s ON s.id = q.source_id
JOIN pages p ON p.id = s.page_id
JOIN pages t ON t.id = COALESCE(p.alias_of, p.id)
LEFT JOIN quote_checks k ON k.quote_id = q.id AND k.version_id = t.current_version_id
WHERE q.kind = 'page' AND p.domain LIKE '%yourbrand.com'
GROUP BY p.url, q.text, k.found
ORDER BY answers DESC;
```

## Example: share of cited sites by owner and domain type, per engine

A site counts once per answer (as in `answer_facts`).

```sql
WITH sites AS (
    SELECT DISTINCT response_id, engine, domain, domain_type, owner
    FROM source_details WHERE role = 'cited'
)
SELECT engine, owner, domain_type, COUNT(*) AS answer_sites,
       ROUND(100.0 * COUNT(*) / (SELECT COUNT(*) FROM sites s2 WHERE s2.engine = sites.engine), 1) AS share
FROM sites
GROUP BY engine, owner, domain_type
ORDER BY engine, answer_sites DESC;
```

## Example: Google organic results that are also AI Overview sources

```sql
SELECT o.response_id, o.rank AS organic_rank, o.url, s.rank AS aio_source_rank
FROM organic_results o
JOIN responses r ON r.id = o.response_id AND r.status = 'done'
LEFT JOIN pages p ON p.url_key = o.url_key
LEFT JOIN sources s ON s.page_id = p.id AND s.response_id = o.response_id AND s.role = 'cited'
ORDER BY o.response_id, o.rank;
```
