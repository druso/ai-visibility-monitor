# Database

Everything the tool collects and derives is in one database: **Postgres** when `DATABASE_URL` is set (a deployed
instance), otherwise **SQLite** in `data/geo.db`, which the app creates on first use (local
development). Both have the same tables and column types. The schema is in `src/storage/schema.sql` (SQLite) and
`src/storage/schema_pg.sql` (Postgres); the app creates it on first connect, and applies it again when the code has a
newer version of it than the database (`schema_version`). How to write SQL both accept and how to change the schema:
[development.md](development.md#database-code).

The other database roles (the MCP server's, which only reads, and the accounts'): [mcp.md](mcp.md#the-database-roles).

Conventions:
- Dates and timestamps are ISO 8601 **text** in UTC: dates are `YYYY-MM-DD`; timestamps are like
  `2026-11-05T14:28:00+00:00`, or `2026-11-05 14:28:00` for column defaults.
- Flags are integers 0/1. Lists inside a column are JSON text.
- `replies.raw_json` is the provider's full reply, gzip-compressed JSON (`bytea` / BLOB).

## Concepts

What the database holds, each thing defined here once; [Tables](#tables) says where it is stored.

- **Collection** (`collections`): one provider's round of questions, every active **prompt** on every engine,
  `scheduled` or `manual` (by hand). It stands for a time, `due_at`, whose date is the collection's day in every figure,
  whenever its replies arrive. It is **under way** until every reply has ended (`ended_at`), and only then in the
  figures.
- **Reply** (`replies`): what the provider sent back for one question: one prompt on one engine, from one country. Its
  row is there from the question on, and says how far it is ([Reply](#reply)). It is stored once, whole (`raw_json`),
  and never changes: everything below down to *search query* is read from it by a parser.
- **Answer** (`answers`): one reading of a reply. Written once and never changed: a reply read again, by a newer parser,
  gets another answer beside the first, and the ids of the earlier one keep what hangs off them. **The answer that
  counts** is the one `replies.answer_id` names, the last read; the view `current_answers` holds these, one per reply
  that has been read, and is what every figure and every LLM analysis starts from. An answer with `has_answer` 0 is a
  search for which Google showed no AI Overview.
- **Page** (`pages`): a web page, whoever uses it and however its URL was written (`url_key`). Its text is fetched
  separately: each distinct text is kept (`page_texts`), and one is the page's **current text**.
- **Source** (`sources`): an answer's use of a page. One row per page and answer, however often and in whatever ways the
  answer uses it. An image's page is not a source, nor is the page of an ad, an offer or a place, unless the answer
  cites it too.
- **Role** (`sources.role`): how the answer uses the page.
  - `cited`: the answer points at it, as the basis of something it says or as a link to follow. Every citation figure
    counts these, and only these are fetched and analysed.
  - `listed`: the engine shows or found it for this answer, and the answer points at it nowhere (Gemini's Sources panel,
    the pages ChatGPT's search found).
  - NULL, unknown: the reply names the page and doesn't tell which of the two it is. An answer with unknown roles is in
    no citation figure: neither in the count nor in the total it is a share of.
- **Marked, linked** (`sources.marked`, `sources.linked`): how a `cited` page is pointed at. *Marked*: by a source mark
  or the engine's list of citations; *linked*: by a link in the answer's text. A page can be both; a `listed` one is
  neither; both are NULL when the role is unknown.
- **Rank** (`sources.rank`): the page's place among the answer's pages of the same role, 1 first, by first appearance;
  cited pages that are only linked come after the marked ones.
- **Quote** (`quotes`): a passage tied to a source: `page`, one of the page the engine pointed at; `answer`, the part of
  the answer the page backs.
- **Not told** (`answers.not_told`): the things this one reply couldn't tell, by their names in `coverage`, so that "it
  has none" and "it doesn't say" stay apart.
- **Coverage** (`coverage`): what a provider's replies for an engine can hold (`cited`, `listed`, `organic`, `products`,
  `ads`, `places`, `search_queries`), and since when; without a date, it is only documented. An answer without products
  shows none only if its provider and engine cover products and its collection is not older: a count of any of these is
  over the answers it covers.
- **Organic result** (`organic_results`): one of Google's search results shown under an AI Overview. SEO: never a
  source.
- **Placement** (`placement` of products, ads and places): `answer`, in the AI's answer; `results_page`, on Google's
  page around it, whether or not that shows an AI Overview.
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
- **Brands of the question** (`question_brands`): the tracked brands the prompt names. An answer is **branded** when
  they include one of ours or, under one brand's perspective, that brand.
- **Mention** (`mentions`, `page_mentions`): a tracked **brand** named in an answer's text or a page's.
- **Site, domain type, owner**: a page's domain, what kind of site it is, and whose it is, ours, a competitor's or a
  third party's ([Domain types](#domain-types)).
- **Light analysis**: what the code itself finds in an answer, a citation or a page text (brands, sites, page types,
  ages, counts), kept as it was found ([Light analysis](#light-analysis)).
- **Analysis**: an LLM reading of an answer or a page text, defined by the instance
  ([llm_analysis.md](llm_analysis.md)).

## Tables

```mermaid
erDiagram
    prompts ||--o{ replies : "asked as"
    collections ||--o{ replies : "collects"
    replies ||--o{ answers : "read as"
    replies ||--o{ reply_redirects : "cites through"
    answers ||--o{ sources : "uses"
    pages ||--o{ sources : "is used in"
    sources ||--o{ quotes : "has"
    quotes ||--o{ quote_checks : "checked in"
    page_texts ||--o{ quote_checks : "checks"
    answers ||--o{ organic_results : "SEO results"
    answers ||--o{ products : "shows"
    products ||--o{ offers : "sold as"
    answers ||--o{ ads : "shows"
    answers ||--o{ places : "shows"
    answers ||--o{ search_queries : "searched"
    products ||--o{ product_brands : "names"
    ads ||--o{ ad_brands : "names"
    places ||--o{ place_brands : "names"
    brands ||--o{ product_brands : "named in"
    brands ||--o{ ad_brands : "named in"
    brands ||--o{ place_brands : "named in"
    answers ||--o{ mentions : "names"
    brands ||--o{ mentions : "named in"
    pages ||--o{ page_texts : "fetched as"
    pages |o..o{ pages : "alias_of (no FK)"
    page_texts ||--o{ page_mentions : "names"
    brands ||--o{ page_mentions : "named in"
    prompts ||--o{ prompt_analyses : "has switched on"
    answers ||--o{ marks : "may need"
    page_texts ||--o{ marks : "may need"
    redo_requests |o--o{ marks : "asked for"
    redo_requests |o--o{ answers : "had read again"
    redo_requests |o--o{ reply_redirects : "had looked up"
    page_texts |o..o{ page_texts : "replaced_by (no FK)"
    marks ||--o{ outputs : "analysed as"
    jobs ||--o{ outputs : "produced"
    outputs ||--|{ analysis_fields : "flattened as"
    brands |o--o{ domain_labels : "owns or is resold by"
    answers ||--o{ question_brands : "its question names"
    brands ||--o{ question_brands : "named in"
    answers ||--o{ answer_sites : "had as sites"
    brands |o--o{ answer_sites : "owned or was resold by"
    answers ||--o| answer_light : "described by"
    sources ||--o| source_light : "described by"
    page_texts |o--o{ source_light : "is what was read"
    page_texts ||--o| text_light : "described by"
    light_versions ||--o{ answer_light : "made"
    light_versions ||--o{ source_light : "made"
    light_versions ||--o{ text_light : "made"
    replies |o--o{ false_matches : "confirmed in"
    page_texts |o--o{ false_matches : "confirmed in"
    brands ||--o{ false_matches : "isn't meant"

    prompts {
        int id PK
    }
    brands {
        int id PK
    }
    collections {
        int id PK
    }
    replies {
        int id PK
        int collection_id FK
        int prompt_id FK
        int answer_id "the one that counts, soft link"
    }
    answers {
        int id PK
        int reply_id FK
        int request_id FK
        text parser_version
    }
    sources {
        int id PK
        int answer_id FK
        int page_id FK
        text role
    }
    quotes {
        int id PK
        int source_id FK
        text kind
    }
    quote_checks {
        int quote_id PK,FK
        int text_id PK,FK
    }
    organic_results {
        int id PK
        int answer_id FK
        text url_key "matches pages.url_key, no FK"
    }
    products {
        int id PK
        int answer_id FK
    }
    offers {
        int id PK
        int product_id FK
        text url_key "matches pages.url_key, no FK"
    }
    ads {
        int id PK
        int answer_id FK
        text url_key "matches pages.url_key, no FK"
    }
    places {
        int id PK
        int answer_id FK
        text url_key "matches pages.url_key, no FK"
    }
    search_queries {
        int id PK
        int answer_id FK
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
    reply_redirects {
        int id PK
        int reply_id FK
        int request_id FK
    }
    mentions {
        int answer_id PK,FK
        int brand_id PK,FK
    }
    pages {
        int id PK
        text url_key UK
        int alias_of "soft link"
        int current_text_id "soft link"
    }
    page_texts {
        int id PK
        int page_id FK
    }
    page_mentions {
        int text_id PK,FK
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
    marks {
        int id PK
        int answer_id FK
        int text_id FK
        int request_id FK
    }
    outputs {
        int id PK
        int mark_id FK
        int job_id FK
    }
    analysis_fields {
        int output_id PK,FK
    }
    redo_requests {
        int id PK
    }
    jobs {
        int id PK
        text item_key "soft link to its item"
    }
    domains {
        text domain PK
    }
    domain_labels {
        text domain PK
        int brand_id FK
    }
    light_versions {
        text version PK
    }
    answer_light {
        int answer_id PK,FK
        text light_version FK
    }
    question_brands {
        int answer_id PK,FK
        int brand_id PK,FK
    }
    answer_sites {
        int answer_id PK,FK
        text domain PK
        int brand_id FK
    }
    source_light {
        int source_id PK,FK
        text light_version FK
        int text_id FK
    }
    text_light {
        int text_id PK,FK
        text light_version FK
    }
    false_matches {
        int id PK
        int reply_id FK
        int text_id FK
        int brand_id FK
    }
    scheduler_state {
        text task PK
    }
```

Soft links (not enforced): `replies.answer_id` (its answer that counts), `pages.current_text_id`, `pages.alias_of`,
`page_texts.replaced_by`, the `url_key` of `organic_results`, `offers`, `ads` and `places` ↔ `pages.url_key`, `answer_sites.domain` and
`domains.domain` ↔ the `domain` of `pages` and of those four, `jobs.item_key` ↔ its item, `marks.collection_id` ↔
`collections`, `prompt_analyses.analysis`, `marks.analysis` (with `wanted_version`, `pinned_version` and
`outputs.version`) ↔ `analyses`. SQLite also has `answers_fts` (search index, keyed by `answer_id`). Foreign keys to
`collections`, `pages`, `jobs`, `redo_requests`, `brands` and `light_versions`, `replies.prompt_id` and
`source_light.text_id` don't cascade; every other foreign key (`prompt_analyses.prompt_id` included) cascades on delete.

The views:
- **`current_answers`**: the answers that count, one per reply that has been read, with the collection each belongs to:
  `answer_id`, `reply_id`, `collection_id`, `provider`, `due_at`, `ended_at`, `collected_on` (the date of `due_at`),
  `prompt_id`, `engine`, `location`, `has_answer`, `answer_md`. A query that skips it counts a reply once per reading. A
  figure also asks for `ended_at IS NOT NULL`.
- **`source_details`**: their sources, with page, site and type ([Light analysis](#light-analysis)).
- **`current_analyses`**: each analysis's current version, the one made so last (`current_since`).
- **`current_outputs`**: the LLM outputs that count, one per mark still needed that has one: that of the version set by
  hand, else that of the version made current last. `output_id`, `mark_id`, `analysis`, `answer_id` or `text_id`,
  `wanted_version`, `pinned_version`, `version`, `light_version`, `out_of_step`, `job_id`, `model`, `output`,
  `created_at`. What the figures read, together with `ended_at IS NOT NULL` of the collection.
- **`mark_outputs`**: the same with `needed`, also of the marks no longer needed (a confirmed false match).
- **`mark_states`**: how far each mark is: `state` (`not needed`, `waiting for OK`, `declined`, `due`, `under way`,
  `failed`, `done`) of the version wanted, its job (`job_id`, `job_status`, `reason`: why it failed last), and of the
  output that counts, also when making it again failed, `output_id`, `version`, `out_of_step` and `other_version` (1:
  not the version wanted).

Two kinds of derived data:
- **Extracted** (`extraction.store.extract()`): what a raw reply contains: answer text, sources, quotes, organic
  results, products, offers, ads, places, search queries. Written once with the answer, and never changed: a newer parser
  writes a new answer, only when asked to (`python src/redo.py extraction`), and what pointed at the earlier one stays.
- **Analysis**: light analysis, quote checks, LLM analyses. Reads extracted data, writes only its own tables. Each
  record keeps the analysis it got when it arrived: a changed brand, label or rule reads new records only, and past ones
  again only when asked to ([Light analysis](#light-analysis)).

**What we track (configuration).** Edited in the app or imported from files, logged in `config_changes`
([configuration.md](configuration.md#files-and-database)).

| Table | One row per | Main columns |
|---|---|---|
| `prompts` | prompt | `number` (as in prompts.csv), `group_code`/`group_name` (the prompt's group, as in prompts.csv), `text` (unique; a reworded prompt is a new row), `external_id` (the same prompt's id in another tracking tool, for comparison), `active` (0 = switched off), `intent`, `weight` (in the actions' score, default 1) |
| `brands` | tracked brand | `name`, `kind` (`own`, `own_property`, `competitor`), `patterns` (JSON list of case-insensitive regexes, written with plain spaces: they are matched on the text with every run of whitespace, non-breaking spaces and line breaks included, read as one space), `deleted_at` (NULL = tracked; a deleted brand is in no new record and stays in the past ones) |
| `brand_notes` | brand with a note | `brand_id`, `note`: for whoever edits the brands; nothing reads it |
| `domain_types` | site type the instance declares | `type`, `type_group`, `role` ([configuration.md](configuration.md#site-types)); the roles' own types are always there. Their order is the setting `type_order` |
| `domain_labels` | labelled domain | `domain` (applies to subdomains), `type` (domain types below), `brand_id` (owner of an official site, brand resold), `source` (where the label came from: the CSV's own value, e.g. `hand`; `app` when set in the app), `note` |
| `settings` | setting | `key`, `value` (JSON); the keys are below |
| `eval_cases` | test case of an analysis | `analysis`, `case_id`, `position` (their order), `expected` (JSON: its entry of `cases.yaml`), `front` (JSON: its text's front matter), `text` ([llm_analysis.md](llm_analysis.md#test-cases)). The MCP server's role can't read it |
| `annotations` | note on trend charts | `date`, `engine` (NULL = all), `text`. The trend charts also mark each analysis version's creation (`analyses.created_at`) |
| `dashboards` | dashboard of the web app | `key` (in its address), `title`, `description`, `weeks` (the window it opens on), `pinned` and `position` (in the menu), `modules` (JSON list: [dashboards.md](dashboards.md#modules)). The starters are written once, with the table |
| `prepared_changes` | change prepared by an assistant ([mcp.md](mcp.md#changing-something)) | `at`, `editor` (who may apply it), `table_name`, `key`, `old` (what it was then), `new` (JSON; NULL = not there), `applied_at` (NULL = not applied). Removed after 7 days, when another is prepared |
| `config_changes` | change of the configuration or a dashboard, retry, version set by hand, or change to an account | `at`, `editor`, `table_name`, `key`, `old`, `new` (JSON; NULL = added / deleted) |

The `settings` keys:

| Key | Value |
|---|---|
| `scheduler` | `{"enabled": …}`: the pipeline's on/off switch (Pipeline page) |
| `schedule` | `{"every": "7 days", "start": "2027-01-04T17:45:00+00:00"}`: the rhythm of the scheduled collections, either key over `config.SCHEDULE`'s ([configuration.md](configuration.md#schedule)). Set in Configuration › Schedule; the tick adds the `start` when the first collection opens without one |
| `actions` | the action rules' thresholds and lever weights (0 turns a rule off) that differ from `config_tables.ACTION_DEFAULTS`; no row until one is changed in the app, and a key the code doesn't know is ignored |
| `perspective` | the brand whose perspective the dashboard and the MCP server open on; not stored: our brands as one ([configuration.md](configuration.md#default-perspective)) |
| `type_order` | the declared site types, in the order the figures show their groups |
| `page_words` | the industry's words for the page-type rules, per list ([configuration.md](configuration.md#page-type-words)) |
| `main_analysis` | the name of the main LLM analysis: what Overview, Sources, Actions and the MCP server report, and whose missed brands and false-match flags are read ([llm_analysis.md](llm_analysis.md#analyses-side-by-side)) |
| `report.<analysis>` | which fields and values the core reads, for the Perception page, the action rules and the brand candidates: `headline` (`field`, `value`, `label`, `weak`, e.g. `prominence`, `key`, "Key rate", `[passing]`), `tone` (`field`), `risks` and `strengths` (each a list of objects: `field`, `enum`, `quote`), `stances` (`field`, `weak`), `missed_brands_field`; every section, `label`, `quote` and `weak` optional ([what each turns on](llm_analysis.md#what-the-core-reads-in-an-analysis)). Seeded from `analyses/<name>/report.yaml`; a change is not a new analysis version |
| `explain.<analysis>` | what each field and value of the analysis means, for the dashboard's explanations (`analyses/<name>/explain.yaml`) |
| `eval.<analysis>` | the published eval run ([llm_analysis.md](llm_analysis.md#evaluation)): `version` (the analysis version it measured), `date` (the run's folder name), `model`, `cases`, `runs`, `case_pass` (share of case × runs passed), `fields` (pass rate per field, e.g. `risks`, `risks.booking`). A field counts as evaluated only while `version` is the current one |

`report.<analysis>` and `explain.<analysis>` are checked on save (`config_tables.report_problems()` /
`explain_problems()`), the fields and values a report names against the analysis's schema too. A stored one is read
by its form alone: one that fails that check reads as missing, and a section or key the code doesn't know is ignored.

A brand rename changes its name everywhere at once, as records point at its id. Past LLM results keep the old name (in
their false-match field); readers map old names to the current one through the brand renames in `config_changes`.

**People.** Who may sign in to the web app, and the assistants they connected ([accounts.md](accounts.md)); written by `accounts/`. No export or copy holds
a row of these (`db.PRIVATE`).

| Table | One row per | Main columns |
|---|---|---|
| `accounts` | person | `username` (unique, lowercase; the name in `config_changes`), `role` (`reader`, `editor`, `admin`; checked by the code, not here), `password_hash` (NULL = no password), `password_temporary_until` (NULL = chosen by the person), `google_email` (unique, lowercase; NULL = no Google), `google_sub` (unique; Google's id of the account, NULL until the first sign-in with it), `created_at`, `last_signin_at` |
| `sessions` | signed-in browser | `id_hash` (SHA-256 of the cookie's value), `account_id` (deleted with the account), `csrf` (what its forms carry), `must_choose` (1 = signed in with a temporary password: nothing else opens until the person chooses one), `created_at`, `seen_at` (its last use, written at most once an hour), `expires_at` |
| `signin_failures` | wrong password, or one being compared | `account_id` (deleted with the account), `at`. Those of the last 15 minutes count |
| `pending_signins` | sign-in that Google hasn't answered yet | `state_hash` (SHA-256 of the `state` that comes back), `verifier`, `nonce`, `next` (the path to go on to), `expires_at` |
| `oauth_clients` | assistant that registered | `id`, `registration` (JSON: its name, return addresses and secret), `created_at`, `last_used_at`. Without a connection, deleted after 30 days |
| `oauth_requests` | request of an assistant that no person has answered yet | `id_hash` (SHA-256 of the id in the page's address), `client_id` (deleted with the assistant), `parameters` (JSON: where the answer goes and what the code is checked against), `expires_at` |
| `oauth_grants` | connection of an assistant to a person | `account_id` (deleted with the account), `client_id`, `resource` (the address of this service it is for), `created_at`, `last_used_at` (written at most once an hour) |
| `oauth_tokens` | one-time code or token of a connection | `token_hash` (SHA-256), `kind` (`code`, `access`, `refresh`), `grant_id` (deleted with the connection), `parameters` (a code's, JSON), `expires_at`, `used_at` (a code or refresh token that was used: a second use ends the connection) |

**Collection.** Written by `collection/` (`src/collect.py`, or the tick).

| Table | One row per | Main columns |
|---|---|---|
| `collections` | provider × kind × time it stands for | `provider` (`oxylabs`, `brightdata`), `due_at`, `kind` (`scheduled`, `manual`), `started_at`, `ended_at` (NULL = under way) |
| `replies` | prompt × engine × location × sample in a collection | `collection_id`, `prompt_id`, `engine` (`chatgpt`, `gemini`, `google_ai_overview`, `google_ai_mode`), `location` (country code), `sample_no`, `status` ([Reply](#reply)), `attempts` (times sent), `error` (why the last attempt failed, or why it can't be read or isn't yet), `request_id` (provider job id), `submitted_at`, `received_at`, `answer_id` (the answer that counts; NULL = none), `raw_json`, `cost` and `cost_unit` (`USD`, `credits`: every finished attempt, at the price of its day; empty until one finishes; [deployment.md](deployment.md#spending)) |
| `reply_redirects` | Google redirect (`google.com/goto`) among a reply's sources | `id`, `reply_id`, `url` (the redirect), `target` (the page it leads to), `status` (`pending`, `resolved`, `failed` = no attempt left, `given_up` = not looked up: forbidden by the settings, or the next collection started), `attempts`, `error`, `cost` (USD, lookups through Oxylabs), `checked_at`, `request_id` (the [request](#requests) it is looked up for, of a reply read before). Unique: `reply_id`, `url`. Added when the reply is first read, looked up by `collection/redirects.py`, never deleted: the raw reply has only the redirect ([development.md](development.md#extraction)) |
| `scheduler_state` | recurring task, or state the pipeline keeps | `task`, `last_started` (when it last ran), `version` (text or JSON); the rows are below |

The `scheduler_state` rows:

| `task` | What it records |
|---|---|
| `tick_heartbeat` | the last tick's time, core version, commit (hosted: the instance repository's), database and the keys it sees (never their values), as JSON in `version` |
| `key_rejected` | the providers whose key was rejected, whose quota is used up or that can't be reached (Azure), and not yet working again, as JSON `{provider: {since, last, error, reason}}` in `version`, reason `key rejected`, `quota used up` or `not reachable` (`storage/alerts.py`) |
| `links_refused` | `last_started`: since when no route could be used for Google's redirects; no row while one can (`storage/alerts.py`) |
| `urls` | `version`: the `common.urls.VERSION` the pages' keys were last made with; when the code's differs, the tick makes them again (below, after the `pages` table) |

### Reply

A reply ends as `read`, `unreadable` or `failed`; its collection ends when all of its replies have (`replies.status`,
written by `collection/`):

| Status | Meaning |
|---|---|
| `queued` | To be sent. `error` says why the last attempt failed, or "submit: …" when the provider couldn't be reached (no attempt used; the next tick sends it) |
| `pending` | Sent, waiting for the provider |
| `received` | Stored, and not read yet: normally for an instant. An AI Mode reply stays here while its redirects are looked up, one whose process was killed until the next tick reads it. With an `error`: the last try to read it met one that isn't the reply's fault (a deadlock, say); the next tick tries again |
| `read` | It has an answer (`answer_id`) |
| `unreadable` | Stored, and no answer could be read from it: `error` says why ("parse: …", the parser fails on it; "AI Overview not loaded"; "the reply has no answer text"; "the reply has neither an AI Overview nor organic results"; or the error it still met when the provider's next collection started). Paid, so never sent again: a fixed parser reads it ([development.md](development.md#extraction)) |
| `failed` | The provider gave nothing to keep in `config.MAX_ATTEMPTS` attempts, or it wasn't sent before the provider's next collection |

- **An attempt fails** when the provider refuses the question or reports a failed job; when its polls keep failing for
  `config.POLL_ERROR_GRACE_S` ("unanswered: …"); when nothing has come `config.REPLY_WAIT_S` (24 hours) after it was
  sent, whatever the polls say; and for an AI Overview that Google hadn't loaded or showed only part of ([Google answer
  text](#google-answer-text-oxylabs)). The reply is then `queued` again, or `failed` after the last attempt.
- **Only a provider's latest collection sends.** When its next one starts, what the older ones haven't sent is `failed`
  ("not sent before the next collection"), the redirects still waiting are given up, so their replies are read without
  them, and what an error kept from being read is tried a last time. What was already sent is still received, for as
  long as any reply may take; its redirects then wait only while they can be looked up.
- **By hand**, a `failed` reply of the latest collection can be sent again (Pipeline page). Its answer joins the
  collection's figures; `ended_at` stays. If the next collection starts before it is sent, it is `failed` again.

**Extracted.** Written by `extraction.store.extract()` (see above): an answer and its parts, in one transaction with its
light analysis.

| Table | One row per | Main columns |
|---|---|---|
| `answers` | reading of a reply | `reply_id`, `parser_version` (`extraction.parser_version()`), `extracted_at`, `has_answer` (0 = Google showed no AI Overview), `answer_md`, `model`, `not_told` (JSON list, see [Concepts](#concepts)), `request_id` (the [request](#requests) its reply was read again for; NULL: when it arrived) |
| `sources` | page an AI answer uses | `id`, `answer_id`, `page_id` (→ `pages`), `url` (the first address the engine gave for the page, raw: tracking tags and `#:~:text=` fragments kept; any other is only in the reply), `role`, `marked`, `linked`, `rank` ([Concepts](#concepts)), `title` (of a page only linked: the link's text), `source_name` (the engine's label for the site), `description` (the summary the engine showed). Unique: `answer_id`, `page_id` |
| `quotes` | quote attached to a source | `id`, `source_id`, `kind` (`page`, `answer`), `text`, `position` |
| `organic_results` | Google organic result of an AI Overview search | `id`, `answer_id`, `rank` (the order among the results kept, 1 = first, unique per answer; not Google's own position number, which counts what isn't kept), `url`, `url_key` (to compare with `pages.url_key`; no `pages` row), `domain`, `title` |
| `products` | product card of an answer or results page | `id`, `answer_id`, `placement`, `position` (the reply's order within the placement; carousels follow one another), `name`, `description`, `rating`, `reviews` (how many), `badge` (the engine's label, "Gardener's choice"). Unique: `answer_id`, `placement`, `position` |
| `offers` | merchant's price for a product | `id`, `product_id`, `position`, `merchant`, `price`, `price_before` (the price struck through), `currency` (see [Prices](#prices)), `url`, `url_key`, `domain`. Unique: `product_id`, `position` |
| `ads` | ad of an answer or results page | `id`, `answer_id`, `placement`, `position`, `kind`, `advertiser`, `title`, `description`, `price`, `price_before`, `currency`, `url`, `url_key`, `domain`. Unique: `answer_id`, `placement`, `position` |
| `places` | place on an answer's map | `id`, `answer_id`, `placement`, `position`, `name`, `category`, `rating`, `reviews`, `price` (a level, "$$", or a range, as shown), `address`, `website` (the place's own; `url_key` and `domain` are its), `url_key`, `domain`, `url` (the listing the engine took it from). Unique: `answer_id`, `placement`, `position` |
| `search_queries` | search run for an answer | `id`, `answer_id`, `position`, `text`. Unique: `answer_id`, `position` |
| `coverage` | provider × engine × object its replies can hold | `provider`, `engine`, `object`, `since` (NULL = only documented). A copy of the parsers' `COVERS`, written by `extraction.store.write_coverage()` when a process that reads or shows answers starts |
| search index | answer | SQLite: the FTS5 table `answers_fts`. Postgres: the generated column `answers.answer_tsv` (English stemming, GIN index). |

The `url_key` and `domain` of an offer, an ad or a place are there to compare with `pages`: they create no
`pages` row, so nothing fetches them. Both are NULL without a URL and for Google's own links (its product viewer,
its ad redirects). An ad that shows its site has that as `domain`, whatever it links to.

The dashboard's search reads the text as a phrase (`phraseto_tsquery` on Postgres, a quoted FTS5 phrase on SQLite).
With "web search syntax" ticked, Postgres takes `websearch_to_tsquery` syntax (quotes, `OR`, `-word`; no `NEAR`) and
SQLite the FTS5 query syntax as typed, so the same query can behave differently on the two engines.

**Analysis.** Written by `analysis/` as each record arrives. `kind`, in every table that has it, is the brand's kind at
that time.

| Table | One row per | Main columns |
|---|---|---|
| `light_versions` | version of the light analysis | `version` (a hash of the two next), `rules` (JSON: the `VERSION` of `analysis/light.py` and `analysis/mentions.py`), `config` (JSON: the brands, labels, domain types and page words read), `first_used` |
| `answer_light` | answer, with a text or without | `light_version`, `words`, `n_cited`: see [Light analysis](#light-analysis) |
| `mentions` | tracked brand named in an answer | `answer_id`, `brand_id`, `kind`, `first_pos` (1 = first tracked brand named), `mention_count`, `snippet` (text around the first match) |
| `question_brands` | tracked brand named in an answer's question | `answer_id`, `brand_id`, `kind` |
| `product_brands`, `ad_brands`, `place_brands` | tracked brand in a product, an ad or a place | `product_id` / `ad_id` / `place_id`, `brand_id`, `kind`. Same patterns as `mentions` (`analysis.mentions.object_brands()`); an ad's advertiser and title are matched each on its own |
| `answer_sites` | answer × domain among its sources, organic results, offers, ads and places | `answer_id`, `domain`, `site_type` (see [Domain types](#domain-types)), `site_role`, `brand_id` (role `official`: its owner; `reseller`: the brand it resells), `brand_kind` |
| `source_light` | source | `source_id`, `light_version`, `text_id` (the page text the citation was read with; NULL = none yet, or it waits for the page to be fetched again), `page_type`, `age_days`: see [Light analysis](#light-analysis) |
| `text_light` | page text | `text_id`, `light_version`, `words`, `question_headings`, `site_type` (of its page's domain) |
| `page_mentions` | tracked brand named in a page text | `text_id`, `brand_id`, `kind`, `first_pos`, `mention_count`, `snippet` |
| `false_matches` | brand × reply or page text confirmed by hand as a false match on Data quality ([False matches](#false-matches)) | `id`, `reply_id` or `text_id`, `brand_id`, `editor`, `at`, `removed` (JSON: the mention left out; NULL = the brand isn't found there) |
| `quote_checks` | page quote × the text its citation was read with | `quote_id`, `text_id`, `found` (0/1): whether the passage is in that text (`analysis.quotes.check_quotes()`), checked once |
| `domains` | domain fetched | the scraper's `route` (learned start route: Oxylabs after direct was blocked twice) and `blocked_count` |

**Durable.** Only added to, by extraction and the scraper: never deleted, so whatever hangs off a page (sources,
the scraper's content) survives.

| Table | One row per | Main columns |
|---|---|---|
| `pages` | page that is a source of an answer (organic results, offers, ads and places don't create pages) | `id`, `url_key` (unique), `url` (to fetch: the first URL given for it, minus fragment and tracking parameters), `domain`. The scraper's state: `status` (NULL = never fetched, also when put off for want of Oxylabs requests, `ok`, `alias`, `gone`, `blocked`, `failed`, `skipped:social`/`pdf`/`binary`/`robots`/`unsafe`/`too_large`/`unusable`), `route` (`direct`, `oxylabs`, `oxylabs_js`; `oxylabs_youtube`, `oxylabs_reddit`: a [site method](development.md#site-methods)), `http_status` (the site's own; NULL when an Oxylabs reply names none), `last_fetched` (the last try), `checked_at` (the last fetch that gave a text, the same one too: its age says when a new citation has the page [fetched again](configuration.md#fetching-again)), `next_fetch` (due again: a failed fetch's retry, a page put off by a run without Oxylabs requests left, or made due by hand; not set by a new citation), `attempts` (failed fetches in a row), `last_error`, `current_text_id`, `alias_of` (the page a redirect or canonical link points to, or the one with the clean address of the same video or thread) |

`url_key` (`common.urls.url_key()`) is the URL with `https`, a lower-case host without `www.` or a default port, no
fragment, tracking tags or shop state (`common.urls.TRACKING`: `utm_*`, `gclid`, `fbclid`, `srsltid`, `mc_*`, `ref`,
`ref_src`; the shop and AI-shopping tags `oppcref`, `_gsid`, `smsclickid`, `smscode`, `cmpid`, `mkcid`, `mkevt`,
`mkrid`, `chn`, `google_free_listing_action`, `site_refer`; and `variant`, `country`, `currency`, so one product is one
page whichever variant or price list the link opened; product options such as `sku`, `size`, `color` and `lang` stay),
the other parameters sorted, uniform percent-encoding, and no trailing `/` except on the root. It never follows
redirects or `rel=canonical` (those need a fetch: the scraper records them as aliases, `pages.alias_of`), so it stays
a pure function of the URL given: every reading of a reply finds the same pages. Its rules are pinned by
`tests/test_urls.py`.

**When the rules change**, `common.urls.VERSION` is bumped, and the first tick after the deploy (a
paused one too) runs `extraction.store.remap_pages()` once: each page's key is recomputed from its old key. A page whose
new key is free takes it in place. If another page already has it, the two are one page: the one with a fetched version,
or the one the other already redirects to, keeps (or takes, by swapping keys) the new key, the other becomes its alias
(`status` `alias`, `alias_of`), as a redirect would; its aliases follow. Ids never change, so versions, analyses and
sources stay attached; nothing is fetched again. `pages.url` and the `url_key` of `organic_results`, `offers`, `ads` and
`places` follow the new rules too. Done again, it changes nothing.

### Tracing a page back to its answers

Every fetched page leads back to why it was fetched: which answers used it, what they quoted, for which prompts. The
trace is kept by keys, never by copies:

```
page_texts ─► pages (and the pages that are its aliases) ─► sources ─► current_answers ─► prompts, collections
   text_md                                                   quotes      answer_md           (date, provider, engine)
   fetched_at                                                role, rank
```

- **Nothing from the sources is copied into the scraper's tables.** Quotes and counts are read from `sources` and
  `quotes` when needed, of the answers that count, so they stay right when replies are read again.
- **`url_key` is the link**, so it must stay stable (above, after the `pages` table): `pages` and the scraped content
  behind them are kept whenever replies are read again.
- **The text a citation was read with** is `source_light.text_id`: the page's text when the answer arrived, or the first
  fetched after it when there was none or the page was due to be [fetched again](configuration.md#fetching-again),
  flagged `fetched_after_answer` (it may differ from what the engine saw). A later
  text of the page changes nothing for the earlier citations. `quote_checks` says whether each page quote is on it.

`page_context(con, f, text_id)` in `figures/sources.py` assembles this per page text: the page, its
versions (its own, and any of another address that one of its citations was read with), brands found, links to our sites (from the perspective of the filters `f`), and every source of it or of its
aliases with the answer, prompt, engine, date, first URL as given, its answer quotes, and its page quotes with
`found_at_answer` (whether each is on the text the citation was read with).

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

**ChatGPT on Oxylabs is read twice.** The stream's marks and the `text` origin must name the same pages. The roles of
the whole answer are unknown when they don't, or when the answer shows source chips and neither names a page: an answer
missing from a figure is better than one that counts everything the search found as cited. Source health then flags the
collection ([deployment.md](deployment.md#the-tick), "Source health"). When only one of the two can be read, it is used.
Pages whose only origin is `images`, `shopping` or `offers` are no sources. Replies from before 18 November 2026 have no
origins: the stream alone gives their cited and listed pages, and `listed` is not told where it holds no search.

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
  reply arrives): the attempt fails, and the question is sent again. *Not loaded* (~15% of pages: "Loading..."
  / "Show more" where the overview should be, sometimes after "Can't generate an AI overview right now. Try again
  later."; the json then shows none, which would otherwise read as no AI Overview): on the last attempt the reply is kept
  as `unreadable`. *Truncated* (Google itself showed only part): the answer's last line ends with ":", or is a short
  line (under 80 characters, not a list item or table row) without closing punctuation, i.e. a title with nothing under
  it; or "Loading..." follows within 300 characters after the answer's end marker (only the first sentence loaded). On
  the last attempt a truncated reply is read as it is.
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
| `page_texts` | page × distinct content | `page_id`, `fetched_at` (first with this text), `content_hash` (of the normalised text), `final_url`, `title`, `description`, `site_name`, `lang`, `published`, `modified`, `word_count`, `text_md` (main text, Markdown; of a video its title, description and transcript, of a thread its post and comments), `links` (JSON list of `{url, text}`: the page's outbound links, not sources), `meta_types` (JSON list: `og:<og:type>` and the JSON-LD `@type` values), `html_gz` (the stored page behind the text, kept for every text; NULL once `replaced_by` took it over: gzip HTML, or on a [site method](development.md#site-methods)'s route its JSON reply, a Reddit one without its users), `route`, `location` (country asked of Oxylabs, `SCRAPER["location"]`; NULL on the direct route, which fetches from wherever the code runs, and for YouTube), `extractor_version` (`scraping/extract.py` `VERSION` that read the text; another than the current one: read again by `redo.py extraction`), `replaced_by` (the text that newer rules read in the same stored page: this one counts no more) |

**Job queue.** Written by `jobqueue.py` and the tasks, worked by `tick.py`.

| Table | One row per | Main columns |
|---|---|---|
| `jobs` | task × item × version | `task` (`analyse_answer`, `analyse_page`, `fetch_page`), `item_key` (text: LLM tasks the mark's id, `fetch_page` `<page id>:<due>`, or `<page id>:again:<last try>` for a new citation), `version` (the task's version; LLM tasks: the analysis's), `status` (`queued`, `running`, `waiting` = in an external batch, `done`, `failed`, `skipped` = dropped from the queue: no longer wanted; queued again if it is), `run_after` (retry backoff), `attempts`, `last_error` (below), `rejected` (LLM tasks: the last reply a check rejected, cut at 8 KB), `locked_until`, `external_id` (Azure batch id), `model`, `light_version` and `input_hash` (LLM tasks: what the request last sent was made from), `output` (JSON, of `fetch_page`), `input_tokens`, `output_tokens`, `cost` (USD, over all attempts), `created_at` (queued first, or again by hand: its age), `updated_at` (last change; the monthly Azure limit sums the `cost` of the LLM jobs updated this month) |
| `logs` | run of the tick or a CLI script | `source` (`tick`, `collect`, `scraper`, `llm_analysis`, `redo`), `started_at`, `finished_at` (NULL = running or killed), `status` (`running`, `ok`, `error`), `summary`, `text` (all its output; `storage/logs.py`) |
| `llm_batches` | Azure OpenAI batch | `batch_id`, `task`, `model`, `n_jobs`, `submitted_at`, `status` (Azure's, as last polled; `gone` = Azure answered 404, its jobs queued again; `no room` = failed for the deployment's quota with nothing else of ours open there), `polled_at`, `finished_at`, `request_counts` (JSON), `errors`, `input_gz` / `output_gz` (the request and result lines, gzip) |

`jobs.last_error` says what failed: `fetch: …` / `store: …` (a page fetch or its storage; `store: …` also an LLM
reply that couldn't be stored), `request: …` (an LLM request that couldn't be built), `reply rejected: …` (a reply
that failed a check; this reason is fed back to the model on the retry), `batch <status>: …` (an Azure batch that
ended without a reply for the job), "the run working on this job stopped before it finished" (its lock expired:
the tick died); otherwise the exception, or Azure's status, body and request id (`content_filter` in it: the job
failed at once), and "Azure has refused us since …" for a job given up. A retry by hand keeps it.

**The schema's version.** `schema_version`: one row, `version`, the `db.SCHEMA_VERSION` whose schema the database has.
Written by the process that applied it. `db.copy()` leaves it out, since the target has its own, and the MCP server's
role can't read it; the accounts' can ([development.md](development.md#database-code)).

**LLM analysis.** Definitions loaded from `analyses/<name>/` (by each tick), marks written with the
light analysis (`storage/marks.py`), outputs by the queue tasks `analyse_answer` and `analyse_page`
(`tasks/analyse.py`); [llm_analysis.md](llm_analysis.md).

| Table | One row per | Main columns |
|---|---|---|
| `analyses` | analysis × version | `name`, `version` (hash of config, prompt and schema), `current_since` (when it was last made current, UTC with microseconds; the latest is the current one), `config` (`analysis.yaml` as JSON), `prompt`, `schema` (JSON, with its placeholders), `created_at` |
| `prompt_analyses` | prompt × analysis switched on | `prompt_id`, `analysis`; when: in `config_changes` |
| `marks` | analysis × answer or page text that needed it at some time | `id`, `analysis`, `answer_id` or `text_id`, `needed` (1: the record counts and the trigger of the version wanted selects it), `wanted_version` (what the queue makes), `pinned_version` (set by hand: the version whose output counts), `request_id` (of a past record: the [request](#requests) that asked for it), `waits` (1: until someone says yes to that request), `collection_id` (the latest collection that asked for it: only a later one makes a text want the current version) |
| `outputs` | mark × version | `id`, `mark_id`, `version`, `light_version` and `input_hash` (what it was made from), `out_of_step` (1: the record gives something else now), `job_id`, `model`, `output` (the validated JSON), `created_at` |
| `analysis_fields` | value in an output | `output_id`, `record` (top-level list or object; `''` for a top-level scalar), `position` (1… in a list of objects, else 0), `field` (path inside, dots between levels), `n` (1… in a list of scalars, else 0), `value` (text; booleans `true` / `false`) |
| `redo_requests` | [request](#requests) to make something of the past again | `kind` (`extraction`, `light`, `llm`), `date_from`, `date_to`, `prompts` (JSON list of ids; NULL: all), `analysis`, `version` (`llm`), `editor`, `requested_at`, `approved_at` (the last yes), `declined_at`, `done_at` (nothing left), `step` (of its own work: `replies`, `pages`, `redirects`, `answers`, `marks`; NULL: done), `last_id` (the last record done in it), `counts` (JSON: what it did), `agreed` and `est_cost` (the number and the USD last said yes to) |

Deleting a `replies` row deletes its redirects, its answers and its confirmed false matches; deleting an `answers` row,
its sources (with their quotes and checks), organic results, products (with their offers), ads, places, search queries,
light analysis, marks and LLM outputs (not its pages). A brand deleted in the app is only marked (`brands.deleted_at`):
past records keep it, its domain labels lose it, and its name can't be taken by another brand; added again, it is the
same brand. A brand named by a current analysis can be neither renamed nor deleted.

### Light analysis

Cheap, deterministic facts (no LLM, no fetch) in `analysis/light.py`: the brands, sites, page types, ages and counts of
the tables above.

**Each record keeps its own.** An answer, a citation and a page text are read with the rules and the configuration of
the day they arrive, and `light_version` says which. A version is a hash of the rules' own versions and of what they
read: the brands, the domain labels, the declared domain types and the page type words; `light_versions` keeps it,
whole, from its first use. After a change, new records are read with the new version and past ones stay as they are;
figures over both (the window's answers, their citations and the texts these were read with) say so in one line, on the
dashboard. A few things are always today's, for every record: a brand's name, a prompt's group, intent and weight, a
domain type's group, and the default perspective.

**When it runs:**
- An answer is written: the answer, its question, its sites and its citations (each with the page's current text, if the
  page has one and isn't due to be [fetched again](configuration.md#fetching-again)). An error there undoes the answer
  too: the reply stays `received` and is tried again.
- A page's text arrives: the text; and the citations that had none are read with it. A page fetched again gives those
  that waited its text whatever came of the fetch.
- An answer of a new collection cites a page fetched earlier: the text again, if its version isn't today's. A page only
  listed doesn't.
- A false match is confirmed or withdrawn: that reply or text alone ([below](#false-matches)).
- Someone asks for it ([Requests](#requests)): the answers, their citations and texts, with today's rules and
  configuration. Citations keep the text they were read with, or take its newer reading. There is no way back to the
  earlier figures but a restored copy ([development.md](development.md#light-analysis)).

**`page_type`** (`analysis/pages.py`), of the address a citation leads to (an alias's: its target's), the first rule
that matches. The instance's words are those of its `page_words` ([configuration.md](configuration.md#page-type-words)):

1. On a domain whose type has the role `social`: `video` (YouTube, TikTok, Instagram reels, Facebook videos, Vimeo
   URLs), else `social_post`.
2. On one whose type has the role `forum`, unless it is a home page: `thread`.
3. `home`: a home page, i.e. the path `/` or a language root (`/en`, `/en-us/`, `/index.html`).
4. `product`: a path segment is, or starts with followed by `-`, `product`, `products` or one of the instance's
   `product_paths` (so `products-from-the-north`); or the page's types (`meta_types`) include Product, Offer,
   AggregateOffer or one of the instance's `product_schemas`, and no article type (a Product nested in a blog post's
   JSON-LD is no shop).
5. Read with no text: `unknown` (rules 1–4 work from the URL and the domain alone).
6. `listing`: a ranking title ("best …" except best time/way/month/season/price/deal, "top 5", "5 best", "10 … to
   try", "the finest … picks", "… vs …", "versus", "compar…", "alternatives"; also "10 … to" one of the instance's
   `listing_verbs`, and "most …", "top …" or a number before one of its `listing_nouns`), or 3 or more tracked brands
   named in its headings (a section per brand; a review naming others in passing isn't one).
7. `article`: types Article, NewsArticle, BlogPosting or `og:type` article; or dated (`published`) with 300+ words.
8. Otherwise `other`.

**Counts and ages:** `words` (of `answer_md` or `text_md`, as plain text, Markdown and URLs removed: `analysis/text.py`;
0 for an answer without a text), `question_headings` (headings ending in `?`), `n_cited` (the pages the answer cites),
and `age_days` (the answer's date minus the `published` date of the text the citation was read with; NULL if unknown or
later than the answer; approximate, as the text may be later than the one the engine saw).

The view **`source_details`** joins every source of the answers that count with its answer (engine, provider, date),
page, site as it was for that answer (`domain_type`, `type_group`, `domain_role`, `domain_brand`, `brand_kind`,
`owner`), `page_type`, `age_days` and `text_id`. Shares of cited sites are counted from it: **a site counts once per
answer**, however many of its pages the answer cites
([example](#example-share-of-cited-sites-by-owner-and-domain-type-per-engine)).

### Requests

The past changes only for a **request** (`redo_requests`; [how to ask, and what is paid
for](llm_analysis.md#asking-for-the-past-again)). Its own work runs step by step (`src/past.py`):

- `extraction`: the stored **replies** that another parser version read, or that are `unreadable`. A new answer is
  written beside the earlier one, with `answers.request_id`, and counts; one that can't be read leaves the earlier
  answer in place. Then the stored **pages** of the texts these answers cite (of every page, when no day or prompt is
  given). Then it waits for the **redirects** that the new parser found (`reply_redirects.request_id`), whose replies
  are read as the tick looks them up. If no route can be used for 7 days, and the request is as old as that, they are
  given up and their replies read without them; `redo.py failed` and the Pipeline page can try them again.
- `light`: the **answers** whose light version isn't today's, their citations, and every text these were read with.
- `llm`: the **marks**, in one transaction: the version wanted, and what has to run in the queue.

A mark that a request brings has its `request_id`, and `waits` until someone says yes. A request is done once its own
work is and none of its marks waits, is due or is under way; without LLM work, by itself.

### False matches

The text search finds a brand's words where another thing is meant. The LLM analyses flag these
([llm_analysis.md](llm_analysis.md#results)) and a person confirms or withdraws each on Data quality
(`storage/false_matches.py`). A confirmation takes the brand out of the reply's or the text's mentions at once, brands
named after it move up one place, and `removed` keeps the mention, to put it back on withdrawal. It holds for every
later light analysis of that reply (each reading of it) or text. A record that an LLM analysis's trigger no longer
selects without the brand stops needing it: its output is kept and is in no figure; a withdrawal brings it back. A
confirmation and a redo of the same record wait for each other (`false_matches.lock()`).

### Domain types

From `domain_labels` (one row per domain, applying to its subdomains unless a more specific row exists).
The types are the instance's own, declared in Configuration › Site types with a group, which the figures show, and where the code must do something with them a role
([configuration.md](configuration.md#site-types)); the table `domain_types` holds them for `source_details`
(`type_group`). The code asks for a type's role, never for its name. A domain without a label goes through
two rules (`analysis/domains.py`, `classify()`), which give types named after a role:

1. **Institution:** `.gov`, `.edu`, `.mil`, `.int`, or `.gov.<cc>`, `.govt.<cc>`, `.edu.<cc>`, `.ac.<cc>`,
   `.mil.<cc>` → `institution`.
2. **Lookalike:** the domain without its TLD, folded to `a-z0-9` (lower case, accents removed, `ð` → `d`, `þ` → `th`,
   `æ` → `ae`, `ø` → `o`, dots and hyphens dropped), contains a tracked brand's folded name (`Orchard Hall` →
   `orchardhall`, so `orchardhall-tickets.com`) → `reseller` of that brand (the longest name if several). Folded names
   under 6 letters are skipped.

Else `unclassified`.

**Labelling** (Configuration › Domain labels): that page lists the unclassified domains by the answers
citing them, the worklist. A label is read by new answers; `python src/redo.py light`, or the button on that page,
applies it to the past ones. **Every tracked brand's own site needs a label**, or the lookalike rule calls it a reseller of itself (so do other
businesses named after a brand or its place). Check a lookalike hit's homepage before trusting it: other businesses
share brand names (a restaurant abroad, a place with a similar name); a wrong hit becomes a label (`official`, no
brand).

**Owner** (in `source_details`, never stored): `ours` = a type with the role `official` and
a brand of kind `own` or `own_property`; `competitor` = the same with a competitor brand; `third_party` = everything
else, resellers of our brands included. This owner doesn't depend on the perspective chosen in the dashboard: under one
brand, the dashboard and the MCP server show the `ours` sites of your other brands as `our_other_brands`
(`basis.site_owner()`, [development.md](development.md#dashboard)).

## Known limits

- **Domain labels** cover only the domains labelled so far (and the two rules); the rest is `unclassified` until
  labelled, so owner and type shares are of the labelled part.
- **Page types** are rules on the URL, the page's metadata and its headings: reliable for `home` and `listing`,
  rougher for `article` and `other`, where guides, company pages and FAQs blur.
- **`age_days`** is known for about a fifth of sources (fetched pages with a published date).
- **An engine's error message can be stored as an answer** (a Gemini "Sorry, something went wrong"): it
  counts as an answer naming no brand.
- **An ad card inside an answer can count as a mention** (a marketplace's "<Brand> offers" card in
  ChatGPT's answer text). The ads ChatGPT gives apart (`ads`) never do.
- **Products, offers, ads and places are in no figure yet:** the MCP server's `get_answer` shows those of one answer.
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
SELECT a.provider, a.engine,
       AVG(CASE WHEN m.answer_id IS NOT NULL THEN 1.0 ELSE 0 END) AS visibility,
       COUNT(*) AS answers
FROM current_answers a
LEFT JOIN mentions m ON m.answer_id = a.answer_id
     AND m.brand_id = (SELECT id FROM brands WHERE name = 'Your Brand')
WHERE a.has_answer = 1 AND a.ended_at IS NOT NULL
  AND NOT EXISTS (SELECT 1 FROM question_brands q
                  WHERE q.answer_id = a.answer_id AND q.kind IN ('own', 'own_property'))
GROUP BY a.provider, a.engine
ORDER BY 1, 2;
```

## Example: most cited pages, with their quotes

Pages cited by the most answers, with the engines citing them and one passage they quoted.

```sql
SELECT p.url, p.domain, COUNT(DISTINCT s.answer_id) AS answers,
       COUNT(DISTINCT a.engine) AS engines,
       MAX(q.text) AS a_page_quote
FROM sources s
JOIN pages p ON p.id = s.page_id
JOIN current_answers a ON a.answer_id = s.answer_id
LEFT JOIN quotes q ON q.source_id = s.id AND q.kind = 'page'
WHERE s.role = 'cited'
GROUP BY p.id, p.url, p.domain
ORDER BY answers DESC
LIMIT 20;
```

## Example: an analysis's risks per engine (LLM analysis)

For an analysis whose schema has a `risks` list of objects with a `risk` field:

```sql
SELECT a.engine, f.value AS risk, COUNT(DISTINCT x.output_id) AS answers
FROM current_outputs x
JOIN analysis_fields f ON f.output_id = x.output_id AND f.record = 'risks' AND f.field = 'risk'
JOIN current_answers a ON a.answer_id = x.answer_id
WHERE x.analysis = 'my_analysis' AND a.ended_at IS NOT NULL
GROUP BY 1, 2 ORDER BY 1, 3 DESC;
```

## Example: our passages that engines quote, and whether they were on the page

```sql
SELECT p.url, q.text AS passage, COUNT(DISTINCT s.answer_id) AS answers, k.found AS on_the_page
FROM quotes q
JOIN sources s ON s.id = q.source_id
JOIN current_answers a ON a.answer_id = s.answer_id
JOIN pages p ON p.id = s.page_id
LEFT JOIN quote_checks k ON k.quote_id = q.id
WHERE q.kind = 'page' AND p.domain LIKE '%yourbrand.com'
GROUP BY p.url, q.text, k.found
ORDER BY answers DESC;
```

## Example: share of cited sites by owner and domain type, per engine

A site counts once per answer, however many of its pages it cites.

```sql
WITH sites AS (
    SELECT DISTINCT answer_id, engine, domain, domain_type, owner
    FROM source_details WHERE role = 'cited'
)
SELECT engine, owner, domain_type, COUNT(*) AS answer_sites,
       ROUND(100.0 * COUNT(*) / (SELECT COUNT(*) FROM sites s2 WHERE s2.engine = sites.engine), 1) AS share
FROM sites
GROUP BY engine, owner, domain_type
ORDER BY engine, answer_sites DESC;
```

## Example: Google organic results that are also AI Overview sources

`url_key` matches the two, whatever the address each gave.

```sql
SELECT o.answer_id, o.rank AS organic_rank, o.url, s.rank AS aio_source_rank
FROM organic_results o
JOIN current_answers a ON a.answer_id = o.answer_id AND a.has_answer = 1
LEFT JOIN pages p ON p.url_key = o.url_key
LEFT JOIN sources s ON s.page_id = p.id AND s.answer_id = o.answer_id AND s.role = 'cited'
ORDER BY o.answer_id, o.rank;
```
