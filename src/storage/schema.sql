-- AI Visibility Monitor schema (SQLite). Applied by db.ensure_schema() to a database with a lower schema version, so
-- it must be safe to apply again. Every change raises db.SCHEMA_VERSION.

-- Setup: what we track ------------------------------------------------------

CREATE TABLE IF NOT EXISTS prompts (
    id          INTEGER PRIMARY KEY,
    number      INTEGER UNIQUE,          -- from prompts.csv
    group_code  TEXT,                    -- A..H
    group_name  TEXT,
    text        TEXT NOT NULL UNIQUE,    -- never edit in place: a reworded prompt is a new row
    external_id TEXT,                    -- the same prompt's id in another tracking tool, for comparison
    branded     INTEGER NOT NULL,        -- 1 if the prompt names one of our brands
    active      INTEGER NOT NULL DEFAULT 1,
    intent      TEXT,                    -- free label (informational, commercial, …), edited in the app
    weight      REAL NOT NULL DEFAULT 1, -- importance in the actions' score
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS brands (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    kind        TEXT NOT NULL CHECK (kind IN ('own', 'own_property', 'competitor')),
    patterns    TEXT NOT NULL            -- JSON list of case-insensitive regexes
);

-- Configuration (storage/config_tables.py). The database is the source of truth: prompts.csv, domain_types.csv,
-- config.BRANDS and analyses/<name>/report.yaml only seed empty tables; the app edits them and logs every change.

-- Domain labels: type and owner brand per domain (applies to subdomains); what domain_types.csv seeds.
CREATE TABLE IF NOT EXISTS domain_labels (
    domain      TEXT PRIMARY KEY,
    type        TEXT NOT NULL,         -- one of config.DOMAIN_TYPES
    brand       TEXT,                  -- brands.name: official = its owner, reseller = the brand resold
    source      TEXT,                  -- where the label came from: domain_types.csv's own value, hand or app
    note        TEXT
);

-- Settings as JSON values: `actions` (thresholds, lever weights), `report.<analysis>`, `eval.<analysis>`.
CREATE TABLE IF NOT EXISTS settings (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL
);

-- Notes drawn on trend charts (engine changes and the like).
CREATE TABLE IF NOT EXISTS annotations (
    id          INTEGER PRIMARY KEY,
    date        TEXT NOT NULL,         -- YYYY-MM-DD
    engine      TEXT,                  -- NULL = every engine
    text        TEXT NOT NULL
);

-- Backfills of an analysis requested in the app; the tick queues them and sets done_at.
CREATE TABLE IF NOT EXISTS analysis_backfills (
    id           INTEGER PRIMARY KEY,
    analysis     TEXT NOT NULL,
    prompt_ids   TEXT,                 -- JSON list; NULL = the prompts that have the analysis switched on
    date_from    TEXT,                 -- runs on or after it; NULL = all
    requested_at TEXT NOT NULL,
    editor       TEXT,
    done_at      TEXT,
    n_queued     INTEGER
);

-- Every configuration change made in the app (or by a seed): who, when, which row, before and after (JSON).
CREATE TABLE IF NOT EXISTS config_changes (
    id          INTEGER PRIMARY KEY,
    at          TEXT NOT NULL,         -- UTC ISO 8601
    editor      TEXT NOT NULL,
    table_name  TEXT NOT NULL,
    key         TEXT NOT NULL,         -- the row's key (brand name, domain, setting key, prompt id, …)
    old         TEXT,                  -- NULL = added
    new         TEXT                   -- NULL = deleted
);

-- Collection: one run per provider per collection day, one response per prompt x engine x location x sample

CREATE TABLE IF NOT EXISTS runs (
    id           INTEGER PRIMARY KEY,
    run_date     TEXT NOT NULL,          -- UTC date, YYYY-MM-DD
    provider     TEXT NOT NULL DEFAULT 'oxylabs',   -- oxylabs | brightdata: one run per provider per day
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    status       TEXT NOT NULL DEFAULT 'running',   -- running | done | partial
    n_jobs       INTEGER NOT NULL DEFAULT 0,
    n_failed     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS responses (
    id            INTEGER PRIMARY KEY,
    run_id        INTEGER NOT NULL REFERENCES runs(id),
    prompt_id     INTEGER NOT NULL REFERENCES prompts(id),
    engine        TEXT NOT NULL,         -- one of config.ENGINES
    location      TEXT NOT NULL,         -- 2-letter country
    sample_no     INTEGER NOT NULL DEFAULT 1,
    request_id    TEXT,                  -- Oxylabs async job id, or Bright Data snapshot id (shared by a batch)
    status        TEXT NOT NULL DEFAULT 'queued',  -- queued | pending | done | no_answer | failed
    attempts      INTEGER NOT NULL DEFAULT 0,      -- submissions so far; --retry-failed stops at config.MAX_ATTEMPTS
    submitted_at  TEXT,
    completed_at  TEXT,
    error         TEXT,
    model         TEXT,
    answer_md     TEXT,
    answer_text   TEXT,
    raw_json      BLOB,                  -- gzip of the full Oxylabs response, or the Bright Data record minus its HTML
    not_told      TEXT,                  -- JSON list of what the reply doesn't tell (model.OBJECTS); NULL = not read
    extractor_version TEXT,              -- extraction.extractor_version() that wrote the extracted rows; NULL = never
    extracted_hash    TEXT,              -- hash of the extraction output: unchanged = nothing rewritten
    cost          REAL,                  -- of every attempt, at the price of the day (storage/spend.py); NULL = not finished yet
    cost_unit     TEXT,                  -- USD | credits
    UNIQUE (run_id, prompt_id, engine, location, sample_no)
);
CREATE INDEX IF NOT EXISTS ix_responses_status ON responses(status);

-- When the scheduler last started each recurring task ('collect'), so a restart doesn't move the schedule
CREATE TABLE IF NOT EXISTS scheduler_state (
    task          TEXT PRIMARY KEY,
    last_started  TEXT NOT NULL,         -- UTC, ISO 8601
    version       TEXT                   -- light: light.version() of the last full rebuild
);

-- Durable (only added to by extraction and the scraper, never deleted) ------------

-- One row per page cited or listed by an AI answer (organic results don't create pages). The scraper's
-- state and content hang off it, so a rebuild of sources keeps it.
CREATE TABLE IF NOT EXISTS pages (
    id          INTEGER PRIMARY KEY,
    url_key     TEXT NOT NULL UNIQUE,
    url         TEXT NOT NULL,           -- to fetch: the first cited form, minus fragment and tracking parameters
    domain      TEXT NOT NULL,
    first_seen  TEXT NOT NULL,           -- run_date of the first answer citing it
    -- The scraper's state (scraper.py)
    status              TEXT,                 -- NULL = never fetched | ok | alias | gone | blocked | failed | skipped:<reason>
    route               TEXT,                 -- of the last fetch: direct | oxylabs | oxylabs_js, or a site method's
    http_status         INTEGER,
    last_fetched        TEXT,                 -- UTC ISO 8601
    next_fetch          TEXT,                 -- due again (retry, put off, or refetch by hand); NULL = not scheduled
    attempts            INTEGER NOT NULL DEFAULT 0,   -- failed fetches in a row
    last_error          TEXT,
    current_version_id  INTEGER,              -- page_versions.id of the latest content
    alias_of            INTEGER               -- pages.id this page redirects to or names as canonical
);

-- Page content, one row per page x distinct content (scraper.py). A refetch with the same content_hash only
-- updates pages.last_fetched.
CREATE TABLE IF NOT EXISTS page_versions (
    id            INTEGER PRIMARY KEY,
    page_id       INTEGER NOT NULL REFERENCES pages(id),
    fetched_at    TEXT NOT NULL,
    content_hash  TEXT NOT NULL,         -- sha256 of the whitespace-normalised text_md
    final_url     TEXT,                  -- after redirects
    title         TEXT,
    description   TEXT,
    site_name     TEXT,
    lang          TEXT,
    published     TEXT,                  -- dates found in the page, YYYY-MM-DD
    modified      TEXT,
    word_count    INTEGER NOT NULL,
    text_md       TEXT,                  -- main content as Markdown (trafilatura, or a site method)
    links         TEXT,                  -- JSON list of {url, text}: outbound links, resolved against final_url
    meta_types    TEXT,                  -- JSON list: "og:<og:type>" and the JSON-LD @type values (Article, Product, …)
    html_gz       BLOB,                  -- gzip of the HTML, or of a site method's JSON (by route); current version only
    route         TEXT NOT NULL,
    location      TEXT,                  -- Oxylabs routes: the country asked for (SCRAPER["location"]); NULL on the direct route
    cost          REAL NOT NULL DEFAULT 0,
    extractor_version TEXT,              -- scraping/extract.py VERSION that read the text; NULL = before versions
    UNIQUE (page_id, content_hash)
);

-- Tracked brands named in a page version (common.brands.brand_mentions on text_md).
CREATE TABLE IF NOT EXISTS page_mentions (
    version_id     INTEGER NOT NULL REFERENCES page_versions(id) ON DELETE CASCADE,
    brand_id       INTEGER NOT NULL REFERENCES brands(id) ON DELETE CASCADE,
    first_pos      INTEGER NOT NULL,
    first_char     INTEGER NOT NULL,
    mention_count  INTEGER NOT NULL,
    snippet        TEXT,
    PRIMARY KEY (version_id, brand_id)
);

-- Extracted (extraction.store.extract()): written once per answer, rewritten in place only by a new extractor version, so
-- ids are stable and analyses can point at them. --------------------------------

-- An answer's use of a page (a source): one row per answer x page. Never organic results (SEO).
-- docs/database.md, "Source".
CREATE TABLE IF NOT EXISTS sources (
    id            INTEGER PRIMARY KEY,
    response_id   INTEGER NOT NULL REFERENCES responses(id) ON DELETE CASCADE,
    page_id       INTEGER NOT NULL REFERENCES pages(id),
    role          TEXT,                  -- cited | listed; NULL = the reply doesn't tell: in no figure
    marked        INTEGER,               -- a source mark in the text; NULL = cited, but not told how
    linked        INTEGER,               -- a link in the text; NULL likewise
    rank          INTEGER NOT NULL,      -- order of first appearance within the role; pages only linked come last
    title         TEXT,                  -- only linked: the link's text
    source_name   TEXT,                  -- the engine's label for the source ("The City Gazette")
    description   TEXT,                  -- the page summary the engine showed
    UNIQUE (response_id, page_id)
);
CREATE INDEX IF NOT EXISTS ix_sources_page ON sources(page_id);

-- Every distinct URL the engine gave for a source's page, raw (tracking tags, #:~:text= fragments).
CREATE TABLE IF NOT EXISTS source_urls (
    id            INTEGER PRIMARY KEY,
    source_id     INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    url           TEXT NOT NULL,
    position      INTEGER NOT NULL,      -- 1 = first seen
    UNIQUE (source_id, url)
);

-- Quotes per source: page = a passage of the page the engine pointed at (#:~:text=); answer = answer text the
-- page backs.
CREATE TABLE IF NOT EXISTS quotes (
    id            INTEGER PRIMARY KEY,
    source_id     INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    kind          TEXT NOT NULL CHECK (kind IN ('page', 'answer')),
    text          TEXT NOT NULL,
    position      INTEGER NOT NULL,      -- order within source x kind
    UNIQUE (source_id, kind, text)
);

-- Google organic results of each AI Overview search (SEO, kept apart from AI sources).
CREATE TABLE IF NOT EXISTS organic_results (
    id           INTEGER PRIMARY KEY,
    response_id  INTEGER NOT NULL REFERENCES responses(id) ON DELETE CASCADE,
    rank         INTEGER NOT NULL,       -- Google's position
    url          TEXT NOT NULL,
    url_key      TEXT NOT NULL,          -- to compare with pages.url_key; no pages row
    domain       TEXT NOT NULL,
    title        TEXT,
    UNIQUE (response_id, rank)
);

-- Google's redirects (google.com/goto) among an answer's sources, and the page each leads to. extract() adds them,
-- collection/redirects.py resolves them. Durable: the raw reply holds only the redirect.
CREATE TABLE IF NOT EXISTS source_redirects (
    id           INTEGER PRIMARY KEY,
    response_id  INTEGER NOT NULL REFERENCES responses(id) ON DELETE CASCADE,
    url          TEXT NOT NULL,          -- the redirect
    target       TEXT,                   -- the page's URL, once resolved
    status       TEXT NOT NULL DEFAULT 'pending',  -- pending | resolved | failed (no attempt left: no source)
    attempts     INTEGER NOT NULL DEFAULT 0,
    error        TEXT,                   -- of the last attempt
    cost         REAL NOT NULL DEFAULT 0,          -- USD, Oxylabs lookups
    checked_at   TEXT,
    UNIQUE (response_id, url)
);

-- The product cards of an answer, or of Google's results page around it (placement); docs/database.md, "Product".
CREATE TABLE IF NOT EXISTS products (
    id           INTEGER PRIMARY KEY,
    response_id  INTEGER NOT NULL REFERENCES responses(id) ON DELETE CASCADE,
    placement    TEXT NOT NULL CHECK (placement IN ('answer', 'results_page')),
    position     INTEGER NOT NULL,       -- order in the reply, within the placement
    name         TEXT NOT NULL,
    description  TEXT,
    rating       REAL,
    reviews      INTEGER,
    badge        TEXT,                   -- the engine's label on the card ("Gardener's choice")
    UNIQUE (response_id, placement, position)
);

-- One merchant's price for a product: the only place a product's price is.
CREATE TABLE IF NOT EXISTS offers (
    id            INTEGER PRIMARY KEY,
    product_id    INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    position      INTEGER NOT NULL,
    merchant      TEXT,                  -- NULL = the card has a price and doesn't say whose
    price         REAL,                  -- NULL = none, or not readable as one amount
    price_before  REAL,                  -- the price struck through
    currency      TEXT,                  -- the code the reply gives; without one, the sign as shown ("$")
    url           TEXT,
    url_key       TEXT,                  -- to compare with pages.url_key; no pages row
    domain        TEXT,                  -- NULL (as url_key) for Google's own links
    UNIQUE (product_id, position)
);

-- The ads shown in an answer, or on Google's results page around it.
CREATE TABLE IF NOT EXISTS ads (
    id            INTEGER PRIMARY KEY,
    response_id   INTEGER NOT NULL REFERENCES responses(id) ON DELETE CASCADE,
    placement     TEXT NOT NULL CHECK (placement IN ('answer', 'results_page')),
    position      INTEGER NOT NULL,
    kind          TEXT,                  -- product | text, as the engine says; NULL = it doesn't
    advertiser    TEXT,
    title         TEXT,
    description   TEXT,
    price         REAL,                  -- price, price_before, currency: as in offers
    price_before  REAL,
    currency      TEXT,
    url           TEXT,
    url_key       TEXT,
    domain        TEXT,
    UNIQUE (response_id, placement, position)
);

-- The places on an answer's map.
CREATE TABLE IF NOT EXISTS places (
    id           INTEGER PRIMARY KEY,
    response_id  INTEGER NOT NULL REFERENCES responses(id) ON DELETE CASCADE,
    placement    TEXT NOT NULL CHECK (placement IN ('answer', 'results_page')),
    position     INTEGER NOT NULL,
    name         TEXT NOT NULL,
    category     TEXT,
    rating       REAL,
    reviews      INTEGER,
    price        TEXT,                   -- a level ("$$") or a range, as shown: not an amount
    address      TEXT,
    website      TEXT,                   -- the place's own site; url_key and domain are its
    url_key      TEXT,
    domain       TEXT,
    url          TEXT,                   -- the listing the engine took the place from
    UNIQUE (response_id, placement, position)
);

-- The searches the assistant ran for an answer.
CREATE TABLE IF NOT EXISTS search_queries (
    id           INTEGER PRIMARY KEY,
    response_id  INTEGER NOT NULL REFERENCES responses(id) ON DELETE CASCADE,
    position     INTEGER NOT NULL,
    text         TEXT NOT NULL,
    UNIQUE (response_id, position)
);

-- What each parser declares its replies hold (COVERS): written from the code by extraction.store.write_coverage().
CREATE TABLE IF NOT EXISTS coverage (
    provider  TEXT NOT NULL,
    engine    TEXT NOT NULL,
    object    TEXT NOT NULL,             -- extraction.model.OBJECTS
    since     TEXT,                      -- date of the first reply known to hold it; NULL = only documented
    PRIMARY KEY (provider, engine, object)
);

-- Analysis (rebuildable: never touches the extracted tables) -----------------------

CREATE TABLE IF NOT EXISTS mentions (
    response_id    INTEGER NOT NULL REFERENCES responses(id) ON DELETE CASCADE,
    brand_id       INTEGER NOT NULL REFERENCES brands(id) ON DELETE CASCADE,
    first_pos      INTEGER NOT NULL,     -- 1 = first tracked brand named in the answer
    first_char     INTEGER NOT NULL,
    mention_count  INTEGER NOT NULL,
    snippet        TEXT,                 -- text around the first match, to spot false positives
    PRIMARY KEY (response_id, brand_id)
);

-- Tracked brands in a product's name, an ad's advertiser or title, a place's name (common.brands.brand_mentions).
-- Never mentions: those are the answer's text.
CREATE TABLE IF NOT EXISTS product_brands (
    product_id  INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    brand_id    INTEGER NOT NULL REFERENCES brands(id) ON DELETE CASCADE,
    PRIMARY KEY (product_id, brand_id)
);

CREATE TABLE IF NOT EXISTS ad_brands (
    ad_id       INTEGER NOT NULL REFERENCES ads(id) ON DELETE CASCADE,
    brand_id    INTEGER NOT NULL REFERENCES brands(id) ON DELETE CASCADE,
    PRIMARY KEY (ad_id, brand_id)
);

CREATE TABLE IF NOT EXISTS place_brands (
    place_id    INTEGER NOT NULL REFERENCES places(id) ON DELETE CASCADE,
    brand_id    INTEGER NOT NULL REFERENCES brands(id) ON DELETE CASCADE,
    PRIMARY KEY (place_id, brand_id)
);

-- Whether a page quote is on a page version (scraper.check_quotes): every version of the source's page, or of
-- the page it is an alias of.
CREATE TABLE IF NOT EXISTS quote_checks (
    quote_id      INTEGER NOT NULL REFERENCES quotes(id) ON DELETE CASCADE,
    version_id    INTEGER NOT NULL REFERENCES page_versions(id) ON DELETE CASCADE,
    found         INTEGER NOT NULL,
    PRIMARY KEY (quote_id, version_id)
);

-- The domain types the instance declares (settings.yaml, domain_types), for the view source_details: a copy of
-- config.DOMAIN_TYPES, written at every start (storage/config_tables.sync_domain_types()).
CREATE TABLE IF NOT EXISTS domain_types (
    type        TEXT PRIMARY KEY,
    type_group  TEXT NOT NULL,         -- the group the figures show it under
    role        TEXT                   -- what the code does with it: config.ROLES; NULL = nothing of its own
);

-- Per domain: its type and owner brand (analysis/domains.py, from domain_types.csv and rules; rebuildable), and
-- the route the scraper starts with (pre-set in config or learned) and how it has gone.
CREATE TABLE IF NOT EXISTS domains (
    domain         TEXT PRIMARY KEY,
    type           TEXT,                 -- one of domain_types, or a label's that isn't: docs/database.md
    brand_id       INTEGER REFERENCES brands(id) ON DELETE SET NULL,   -- official: its owner; reseller: the brand resold
    type_source    TEXT,                 -- csv | rule:institution | rule:lookalike | NULL (unclassified)
    route          TEXT,                 -- learned: oxylabs after direct was blocked twice
    blocked_count  INTEGER NOT NULL DEFAULT 0,
    last_ok        TEXT
);

-- Light analyses (analysis/light.py): facts per page, answer and source; rebuildable (`rebuild.py light`).

-- One row per page, from its current version (an alias page: its target's), or from its URL alone if not fetched.
CREATE TABLE IF NOT EXISTS page_facts (
    page_id            INTEGER PRIMARY KEY REFERENCES pages(id),
    version_id         INTEGER REFERENCES page_versions(id) ON DELETE SET NULL,   -- NULL = no content
    page_type          TEXT NOT NULL,     -- video | social_post | thread | home | product | listing | article | other | unknown
    type_rule          TEXT NOT NULL,     -- the rule that set page_type
    is_home            INTEGER NOT NULL,
    path_depth         INTEGER NOT NULL,
    words              INTEGER,           -- text facts (analysis/text.py) of text_md; NULL without a version
    headings           INTEGER,
    question_headings  INTEGER,
    list_items         INTEGER,
    tables             INTEGER,
    md_links           INTEGER,
    prices             INTEGER,
    max_year           INTEGER,
    n_brands           INTEGER,           -- tracked brands named (page_mentions)
    first_brand_id     INTEGER REFERENCES brands(id) ON DELETE SET NULL,
    names_ours         INTEGER,
    ours_first         INTEGER,           -- NULL when no tracked brand is named
    links_to_ours      INTEGER            -- outbound links to our own sites
);

-- One row per answer with status done.
CREATE TABLE IF NOT EXISTS answer_facts (
    response_id        INTEGER PRIMARY KEY REFERENCES responses(id) ON DELETE CASCADE,
    words              INTEGER NOT NULL,   -- text facts (analysis/text.py) of answer_md
    headings           INTEGER NOT NULL,
    question_headings  INTEGER NOT NULL,
    list_items         INTEGER NOT NULL,
    tables             INTEGER NOT NULL,
    md_links           INTEGER NOT NULL,
    prices             INTEGER NOT NULL,
    max_year           INTEGER,
    n_brands           INTEGER NOT NULL,   -- tracked brands named (mentions)
    first_brand_id     INTEGER REFERENCES brands(id) ON DELETE SET NULL,
    names_ours         INTEGER NOT NULL,
    ours_first         INTEGER,   -- NULL when no tracked brand is named
    n_cited            INTEGER NOT NULL,   -- sources (pages) by role
    n_linked           INTEGER NOT NULL,   -- of the cited: linked in the text
    n_listed           INTEGER NOT NULL,
    n_cited_domains    INTEGER NOT NULL,
    cited_ours         INTEGER NOT NULL,   -- cited sites (domains, once per answer) by owner
    cited_competitor   INTEGER NOT NULL,
    cited_third_party  INTEGER NOT NULL,
    cited_unclassified INTEGER NOT NULL,   -- of cited_third_party: site not classified yet
    cites_ours         INTEGER NOT NULL,
    links_ours         INTEGER NOT NULL   -- a link in the text to one of our sites
);

-- One row per source: what isn't a plain join.
CREATE TABLE IF NOT EXISTS source_facts (
    source_id     INTEGER PRIMARY KEY REFERENCES sources(id) ON DELETE CASCADE,
    age_days      INTEGER,   -- run_date - the page's published date (current version); NULL if unknown or later
    organic_rank  INTEGER   -- AI Overview sources: the page's rank in that search's organic results
);

-- Full-text search over answers
CREATE VIRTUAL TABLE IF NOT EXISTS answers_fts USING fts5(
    answer_md, response_id UNINDEXED, tokenize = 'unicode61 remove_diacritics 2'
);

-- Job queue (jobqueue.py, worked by tick.py) -----------------------------------

-- One job per task × item × version. A task's rules are in config.TASKS. A failed job is queued again (after
-- backoff) until max_attempts; a job left running by a tick that died is queued again once locked_until passes.
CREATE TABLE IF NOT EXISTS jobs (
    id            INTEGER PRIMARY KEY,
    task          TEXT NOT NULL,         -- analyse_answer | analyse_page | fetch_page
    item_key      TEXT NOT NULL,         -- what the job is about, e.g. <analysis>:<response id>:<md5(answer_md)[:16]>
    version       TEXT NOT NULL,         -- the task's (LLM: the analysis's) version; a new one can make items eligible again
    status        TEXT NOT NULL DEFAULT 'queued',   -- queued | running | waiting | done | failed | skipped
    priority      INTEGER NOT NULL DEFAULT 0,       -- higher first
    run_after     TEXT,                  -- not before this (retry backoff); UTC ISO 8601
    attempts      INTEGER NOT NULL DEFAULT 0,
    last_error    TEXT,
    rejected      TEXT,                  -- LLM tasks: the last reply a check rejected (cut at 8 KB), for review
    locked_until  TEXT,                  -- while running
    external_id   TEXT,                  -- while waiting and after: e.g. the Azure batch id
    model         TEXT,                  -- LLM tasks: deployment used by the latest attempt
    output        TEXT,                  -- the result as JSON, for tasks that keep one
    input_tokens  INTEGER NOT NULL DEFAULT 0,   -- LLM tasks, summed over attempts
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost          REAL NOT NULL DEFAULT 0,      -- USD, summed over attempts (LLM: tokens x config.LLM_PRICES)
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (task, item_key, version)
);
CREATE INDEX IF NOT EXISTS ix_jobs_task_status ON jobs(task, status);

-- The output of every run of the tick and of the command-line scripts (storage/logs.py), saved while it runs, so the
-- export carries the logs wherever the code ran (on Railway, stdout is not kept with the data).
CREATE TABLE IF NOT EXISTS logs (
    id           INTEGER PRIMARY KEY,
    source       TEXT NOT NULL,         -- tick | collect | scraper | llm_analysis | rebuild
    started_at   TEXT NOT NULL,         -- UTC ISO 8601
    finished_at  TEXT,                  -- NULL while running, or if the process was killed
    status       TEXT NOT NULL,         -- running | ok | error
    summary      TEXT,
    text         TEXT                   -- stdout and stderr, cut at storage.logs.MAX_CHARS
);

-- Every Azure OpenAI batch (tasks/llm.py): its status as last polled and its raw files, gzipped (JSON lines).
CREATE TABLE IF NOT EXISTS llm_batches (
    batch_id       TEXT PRIMARY KEY,
    task           TEXT NOT NULL,       -- analyse_answer | analyse_page
    model          TEXT NOT NULL,
    n_jobs         INTEGER NOT NULL,
    submitted_at   TEXT NOT NULL,
    status         TEXT NOT NULL,       -- Azure's: validating | in_progress | finalizing | completed | failed | expired | cancelled
    polled_at      TEXT,
    finished_at    TEXT,
    request_counts TEXT,                -- JSON: total, completed, failed
    errors         TEXT,
    input_gz       BLOB,                -- the request lines sent
    output_gz      BLOB                 -- the output and error lines received (completed batches)
);

-- One row per tick.py run: finished_at stays NULL if it was killed.
CREATE TABLE IF NOT EXISTS ticks (
    id           INTEGER PRIMARY KEY,
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    summary      TEXT
);

-- LLM analysis (tasks/analyse.py; definitions in analyses/<name>/, docs/llm_analysis.md) ----------

-- Every version of every analysis definition, loaded from analyses/<name>/ (rebuild.py analyses) or saved by the app;
-- is_current marks the one the sweep uses (one per name).
CREATE TABLE IF NOT EXISTS analyses (
    name        TEXT NOT NULL,
    version     TEXT NOT NULL,         -- hash of config + prompt + schema (llm.definitions.version())
    is_current  INTEGER NOT NULL DEFAULT 0,
    config      TEXT NOT NULL,         -- analysis.yaml as JSON
    prompt      TEXT NOT NULL,
    schema      TEXT NOT NULL,         -- JSON, with its {{placeholders}}
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (name, version)
);

-- Which analyses run for which prompt, from the day each was switched on (forward only; --backfill for the past).
CREATE TABLE IF NOT EXISTS prompt_analyses (
    prompt_id   INTEGER NOT NULL REFERENCES prompts(id) ON DELETE CASCADE,
    analysis    TEXT NOT NULL,         -- analyses.name
    since       TEXT NOT NULL,         -- UTC date switched on: answers from runs on or after it are analysed
    PRIMARY KEY (prompt_id, analysis)
);

-- One validated reply per analysis x item (an answer, or a page version). A re-analysis replaces the row.
CREATE TABLE IF NOT EXISTS analysis_results (
    id           INTEGER PRIMARY KEY,
    analysis     TEXT NOT NULL,
    version      TEXT NOT NULL,        -- analyses.version that produced it
    item_type    TEXT NOT NULL,        -- answer | page
    response_id  INTEGER REFERENCES responses(id) ON DELETE CASCADE,       -- answer
    version_id   INTEGER REFERENCES page_versions(id) ON DELETE CASCADE,   -- page
    job_id       INTEGER NOT NULL REFERENCES jobs(id),
    model        TEXT NOT NULL,
    status       TEXT NOT NULL,        -- ok | false_match (every trigger brand found is a false match: not in figures)
    output       TEXT NOT NULL,        -- the validated JSON
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (analysis, response_id),
    UNIQUE (analysis, version_id)
);

-- analysis_results.output flattened (llm/flatten.py): what the dashboard reads.
CREATE TABLE IF NOT EXISTS analysis_fields (
    result_id   INTEGER NOT NULL REFERENCES analysis_results(id) ON DELETE CASCADE,
    record      TEXT NOT NULL,         -- top-level field of a list or object; '' for a top-level scalar
    position    INTEGER NOT NULL,      -- index (1…) in a top-level list of objects, else 0
    field       TEXT NOT NULL,         -- path inside the record, dots between levels
    n           INTEGER NOT NULL,      -- index (1…) in a list of scalars, else 0
    value       TEXT,
    number      REAL,                  -- numbers and booleans (1 / 0)
    PRIMARY KEY (result_id, record, position, field, n)
);

-- False matches confirmed by hand (Data quality): in this item, the brand our text search found is something
-- else. The analyses only flag them (their false_match_field); a confirmation drops the brand from the item's mentions
-- in the figures, and an analysis result whose trigger brands found are all confirmed gets status `false_match`.
-- Keyed by the item, so it survives a re-analysis. item_id: a response id (answer) or a page version id (page).
CREATE TABLE IF NOT EXISTS confirmed_false_matches (
    item_type   TEXT NOT NULL,         -- answer | page
    item_id     INTEGER NOT NULL,
    brand       TEXT NOT NULL,
    editor      TEXT NOT NULL,
    at          TEXT NOT NULL,         -- UTC ISO 8601
    PRIMARY KEY (item_type, item_id, brand)
);

-- Indexes for the dashboard's queries (dashboard/queries/)
CREATE INDEX IF NOT EXISTS ix_analysis_results_lookup ON analysis_results(analysis, item_type, status);
CREATE INDEX IF NOT EXISTS ix_mentions_brand ON mentions(brand_id);

-- The version of this schema the database has (storage/db.py, SCHEMA_VERSION): one row, written after the rest.
CREATE TABLE IF NOT EXISTS schema_version (
    version     INTEGER NOT NULL
);

-- Every source with its answer, page, domain type, owner, page type and source facts: the light analyses joined.
-- The owner rule is the one in analysis/domains.owner(). A type that isn't declared has no role, and the group `other`.
DROP VIEW IF EXISTS source_details;
CREATE VIEW source_details AS
SELECT s.id AS source_id, s.response_id, r.engine, u.provider, u.run_date,
       s.role, s.marked, s.linked, s.rank, s.page_id,
       p.url, p.domain, COALESCE(d.type, 'unclassified') AS domain_type, b.name AS domain_brand,
       COALESCE(t.type_group, 'other') AS type_group, t.role AS domain_role,
       CASE WHEN t.role = 'official' AND b.kind IN ('own', 'own_property') THEN 'ours'
            WHEN t.role = 'official' AND b.kind = 'competitor' THEN 'competitor'
            ELSE 'third_party' END AS owner,
       f.page_type, sf.age_days, sf.organic_rank
FROM sources s
JOIN responses r ON r.id = s.response_id
JOIN runs u ON u.id = r.run_id
JOIN pages p ON p.id = s.page_id
LEFT JOIN domains d ON d.domain = p.domain
LEFT JOIN domain_types t ON t.type = COALESCE(d.type, 'unclassified')
LEFT JOIN brands b ON b.id = d.brand_id
LEFT JOIN page_facts f ON f.page_id = p.id
LEFT JOIN source_facts sf ON sf.source_id = s.id;
