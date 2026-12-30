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
    active      INTEGER NOT NULL DEFAULT 1,
    intent      TEXT,                    -- free label (informational, commercial, …), edited in the app
    weight      REAL NOT NULL DEFAULT 1, -- importance in the actions' score
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS brands (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    kind        TEXT NOT NULL CHECK (kind IN ('own', 'own_property', 'competitor')),
    patterns    TEXT NOT NULL, -- JSON list of case-insensitive regexes
    deleted_at  TEXT -- UTC ISO 8601; NULL = tracked. A deleted brand's past mentions stay
);

-- What we say of a brand, for the people who edit it. '' = taken away.
CREATE TABLE IF NOT EXISTS brand_notes (
    brand_id    INTEGER PRIMARY KEY REFERENCES brands(id),
    note        TEXT NOT NULL
);

-- Configuration (storage/config_tables.py). The database holds it, and the app edits it and logs every change; the files
-- of the configuration folder are read into what a database doesn't have yet, and by an import (storage/config_files.py).

-- Domain labels: type and owner brand per domain (applies to subdomains); domain_types.csv, as a file.
CREATE TABLE IF NOT EXISTS domain_labels (
    domain      TEXT PRIMARY KEY,
    type        TEXT NOT NULL,         -- one of domain_types
    brand_id    INTEGER REFERENCES brands(id),   -- official = its owner, reseller = the brand resold
    source      TEXT,                  -- where the label came from: domain_types.csv's own value, hand or app
    note        TEXT
);

-- Settings as JSON values: `schedule`, `perspective`, `type_order`, `page_words`, `main_analysis`, `actions` (thresholds,
-- lever weights), `report.<analysis>`, `explain.<analysis>`, `eval.<analysis>` (published results), `scheduler`.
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

-- The dashboards (docs/dashboards.md): what each module asks, as saved. The core's starters are written once, with this
-- table; from then on they are the instance's own.
CREATE TABLE IF NOT EXISTS dashboards (
    key         TEXT PRIMARY KEY,      -- in the address; never changes
    title       TEXT NOT NULL,
    description TEXT,
    weeks       INTEGER NOT NULL,      -- the window it opens on
    pinned      INTEGER NOT NULL,      -- 1 = in the menu
    position    INTEGER NOT NULL,      -- its place among the others
    modules     TEXT NOT NULL          -- JSON: a list of modules (dashboards/modules.py)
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

-- A change an assistant prepared, until apply_change does it (src/changes.py): what it was when prepared and what it would
-- become (JSON). Old ones are removed when another is prepared.
CREATE TABLE IF NOT EXISTS prepared_changes (
    id          INTEGER PRIMARY KEY,
    at          TEXT NOT NULL,         -- UTC ISO 8601
    editor      TEXT NOT NULL,         -- who prepared it: nobody else may apply it
    table_name  TEXT NOT NULL,         -- as in config_changes, with the next three
    key         TEXT NOT NULL,
    old         TEXT,
    new         TEXT,
    applied_at  TEXT                   -- NULL = not applied
);

-- People (docs/accounts.md). These tables never leave the database: db.PRIVATE keeps them out of every export and copy.

-- A person who may sign in. role is one of accounts/roles.py, checked there and not here.
CREATE TABLE IF NOT EXISTS accounts (
    id            INTEGER PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE,  -- lowercase; the name in config_changes
    role          TEXT NOT NULL,
    password_hash TEXT,                  -- NULL = no password
    password_temporary_until TEXT,       -- UTC ISO 8601; NULL = chosen by the person
    google_email  TEXT UNIQUE,           -- trimmed, lowercase; NULL = no Google
    google_sub    TEXT UNIQUE,           -- Google's id of the account, from the first sign-in with it
    created_at    TEXT NOT NULL,         -- UTC ISO 8601, as the next one
    last_signin_at TEXT
);

-- A browser signed in.
CREATE TABLE IF NOT EXISTS sessions (
    id_hash     TEXT PRIMARY KEY,      -- SHA-256 of the cookie's value, which is stored nowhere
    account_id  INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    csrf        TEXT NOT NULL,         -- what every form of the session carries
    must_choose INTEGER NOT NULL,      -- 1 = signed in with a temporary password: opens nothing else until one is chosen
    created_at  TEXT NOT NULL,         -- UTC ISO 8601, as the next two
    seen_at     TEXT NOT NULL,
    expires_at  TEXT NOT NULL
);

-- A try at a person's password that failed, or is under way. Those of the last minutes are counted (accounts/signin.py).
CREATE TABLE IF NOT EXISTS signin_failures (
    id          INTEGER PRIMARY KEY,
    account_id  INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    at          TEXT NOT NULL          -- UTC ISO 8601
);
CREATE INDEX IF NOT EXISTS ix_signin_failures_account ON signin_failures(account_id);

-- A sign-in with Google that hasn't come back yet; it is deleted when it does.
CREATE TABLE IF NOT EXISTS pending_signins (
    state_hash  TEXT PRIMARY KEY,      -- SHA-256 of what Google sends back with the browser
    verifier    TEXT NOT NULL,         -- PKCE's, sent to Google with the code
    nonce       TEXT NOT NULL,         -- what Google's ID token must repeat
    next        TEXT NOT NULL,         -- the path to go on to
    expires_at  TEXT NOT NULL          -- UTC ISO 8601
);

-- An assistant that registered itself. Anyone may: one that connected nobody is deleted in the end (accounts/grants.py).
CREATE TABLE IF NOT EXISTS oauth_clients (
    id           TEXT PRIMARY KEY,
    registration TEXT NOT NULL,        -- JSON: what it sent, and the secret it was given if it wanted one
    created_at   TEXT NOT NULL,        -- UTC ISO 8601, as the next one
    last_used_at TEXT NOT NULL         -- by a sign-in or a new token
);

-- An assistant's request that waits for a person to allow or refuse it; it is deleted when they do.
CREATE TABLE IF NOT EXISTS oauth_requests (
    id_hash     TEXT PRIMARY KEY,      -- SHA-256 of the id in the address of the question
    client_id   TEXT NOT NULL REFERENCES oauth_clients(id) ON DELETE CASCADE,
    parameters  TEXT NOT NULL,         -- JSON: where the answer goes, and what it must be checked against
    expires_at  TEXT NOT NULL          -- UTC ISO 8601
);
CREATE INDEX IF NOT EXISTS ix_oauth_requests_client ON oauth_requests(client_id);

-- A connection: this person allowed this assistant. Without it, none of its tokens is left.
CREATE TABLE IF NOT EXISTS oauth_grants (
    id           INTEGER PRIMARY KEY,
    account_id   INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    client_id    TEXT NOT NULL REFERENCES oauth_clients(id),
    resource     TEXT NOT NULL,        -- the address of the server its tokens are for
    created_at   TEXT NOT NULL,        -- UTC ISO 8601, as the next one
    last_used_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_oauth_grants_account ON oauth_grants(account_id);
CREATE INDEX IF NOT EXISTS ix_oauth_grants_client ON oauth_grants(client_id);

-- A connection's one-time code, access tokens and refresh tokens. A used one stays until it expires, to know it again.
CREATE TABLE IF NOT EXISTS oauth_tokens (
    token_hash  TEXT PRIMARY KEY,      -- SHA-256 of the token, which is stored nowhere
    kind        TEXT NOT NULL CHECK (kind IN ('code', 'access', 'refresh')),
    grant_id    INTEGER NOT NULL REFERENCES oauth_grants(id) ON DELETE CASCADE,
    parameters  TEXT,                  -- of a code: those of its request, as JSON
    expires_at  TEXT NOT NULL,         -- UTC ISO 8601, as the next one
    used_at     TEXT                   -- NULL = not used; an access token never says so
);
CREATE INDEX IF NOT EXISTS ix_oauth_tokens_grant ON oauth_tokens(grant_id);

-- Collected: what we bought -------------------------------------------------

-- One provider asked every prompt x engine x location x sample. It ends when none of its replies is queued, pending or
-- received (collection/replies.py, end()); the figures read the ended ones.
CREATE TABLE IF NOT EXISTS collections (
    id           INTEGER PRIMARY KEY,
    provider     TEXT NOT NULL,          -- one of config.PROVIDERS
    due_at       TEXT NOT NULL,          -- the time it stands for, UTC ISO 8601: what the figures group by
    kind         TEXT NOT NULL CHECK (kind IN ('scheduled', 'manual')),
    started_at   TEXT NOT NULL,
    ended_at     TEXT,                   -- NULL = under way
    UNIQUE (provider, kind, due_at)
);

-- What a provider sent back for one question, stored once and never changed. States: docs/database.md, "Reply".
CREATE TABLE IF NOT EXISTS replies (
    id            INTEGER PRIMARY KEY,
    collection_id INTEGER NOT NULL REFERENCES collections(id),
    prompt_id     INTEGER NOT NULL REFERENCES prompts(id),
    engine        TEXT NOT NULL,         -- one of config.ENGINES
    location      TEXT NOT NULL,         -- 2-letter country
    sample_no     INTEGER NOT NULL DEFAULT 1,
    status        TEXT NOT NULL DEFAULT 'queued'
                  CHECK (status IN ('queued', 'pending', 'received', 'read', 'unreadable', 'failed')),
    attempts      INTEGER NOT NULL DEFAULT 0,   -- times sent so far, up to config.MAX_ATTEMPTS
    error         TEXT,                  -- why the last attempt failed, or why it can't be read
    request_id    TEXT,                  -- Oxylabs async job id, or Bright Data snapshot id (shared by a batch)
    submitted_at  TEXT,
    received_at   TEXT,
    answer_id     INTEGER,               -- the answer that counts (answers.id); NULL = none read from it
    raw_json      BLOB,                  -- gzip of the full Oxylabs response, or the Bright Data record minus its HTML
    cost          REAL,                  -- of every attempt, at the price of the day (storage/spend.py); NULL = never sent
    cost_unit     TEXT,                  -- USD | credits
    UNIQUE (collection_id, prompt_id, engine, location, sample_no)
);
CREATE INDEX IF NOT EXISTS ix_replies_status ON replies(status);
CREATE INDEX IF NOT EXISTS ix_replies_answer ON replies(answer_id);

-- What was asked to be made again of the past (storage/redo_requests.py): which records, by whom, how far it is, and
-- whether the LLM work it brings (marks.waits) was approved or declined. docs/database.md, "Requests".
CREATE TABLE IF NOT EXISTS redo_requests (
    id           INTEGER PRIMARY KEY,
    kind         TEXT NOT NULL CHECK (kind IN ('extraction', 'light', 'llm')),
    date_from    TEXT,                 -- answers collected on this day or later; NULL = all
    date_to      TEXT,                 -- on this day or earlier; NULL = all
    prompts      TEXT,                 -- JSON list of prompts.id; NULL = all (llm: those the analysis is switched on for)
    analysis     TEXT,                 -- llm: analyses.name
    version      TEXT,                 -- llm: the version wanted
    editor       TEXT NOT NULL,        -- who asked
    requested_at TEXT NOT NULL,        -- UTC ISO 8601, like the other three
    approved_at  TEXT,                 -- the last yes to its LLM work; llm: from the start
    declined_at  TEXT,                 -- no: what waits for it is not analysed, and its own work stops
    done_at      TEXT,                 -- nothing left to do and nothing waiting
    step         TEXT CHECK (step IN ('replies', 'pages', 'redirects', 'answers', 'marks')),   -- its own work: what
                                       -- it is at (src/past.py); NULL = done
    last_id      INTEGER NOT NULL DEFAULT 0,   -- the last record done in this step
    counts       TEXT,                 -- JSON: what it did so far
    agreed       INTEGER,              -- how many LLM analyses the last yes was for
    est_cost     REAL                  -- USD, estimated for them; NULL = unknown
);

-- Google's redirects (google.com/goto) among a reply's sources, and the page each leads to: extraction adds them,
-- collection/redirects.py looks them up. The raw reply holds only the redirect.
CREATE TABLE IF NOT EXISTS reply_redirects (
    id           INTEGER PRIMARY KEY,
    reply_id     INTEGER NOT NULL REFERENCES replies(id) ON DELETE CASCADE,
    url          TEXT NOT NULL,          -- the redirect
    target       TEXT,                   -- the page's URL, once resolved
    status       TEXT NOT NULL DEFAULT 'pending'   -- failed: no attempt left; given_up: not looked up
                 CHECK (status IN ('pending', 'resolved', 'failed', 'given_up')),
    attempts     INTEGER NOT NULL DEFAULT 0,
    error        TEXT,                   -- of the last attempt
    cost         REAL NOT NULL DEFAULT 0,          -- USD, Oxylabs lookups
    checked_at   TEXT,
    request_id   INTEGER REFERENCES redo_requests(id),   -- what had it looked up for a reply read before
    UNIQUE (reply_id, url)
);

-- Read: one row per reading of a reply, written once and never changed. A reply read again gets a new row beside the
-- old; replies.answer_id says which one counts.
CREATE TABLE IF NOT EXISTS answers (
    id             INTEGER PRIMARY KEY,
    reply_id       INTEGER NOT NULL REFERENCES replies(id) ON DELETE CASCADE,
    parser_version TEXT NOT NULL,        -- extraction.parser_version()
    extracted_at   TEXT NOT NULL,
    has_answer     INTEGER NOT NULL,     -- 0 = Google showed no AI Overview for the search
    answer_md      TEXT,
    model          TEXT,
    not_told       TEXT,                 -- JSON list of what the reply doesn't tell (extraction.model.OBJECTS)
    request_id     INTEGER REFERENCES redo_requests(id),   -- what had the reply read again; NULL = read as it came in
    CHECK (has_answer IN (0, 1))
);
CREATE INDEX IF NOT EXISTS ix_answers_reply ON answers(reply_id);

-- What the ticks keep between them, a row each: the last heartbeat, the rejected keys, the version of the pages' keys
CREATE TABLE IF NOT EXISTS scheduler_state (
    task          TEXT PRIMARY KEY,
    last_started  TEXT NOT NULL,         -- when the row was last written: UTC, ISO 8601
    version       TEXT                   -- the row's content (docs/database.md), e.g. common.urls.VERSION for urls
);

-- Durable (only added to by extraction and the scraper, never deleted) ------------

-- One row per page cited or listed by an AI answer (organic results don't create pages). The scraper's
-- state and content hang off it, so a reply read again keeps it.
CREATE TABLE IF NOT EXISTS pages (
    id          INTEGER PRIMARY KEY,
    url_key     TEXT NOT NULL UNIQUE,
    url         TEXT NOT NULL,           -- to fetch: the first cited form, minus fragment and tracking parameters
    domain      TEXT NOT NULL,
    -- The scraper's state (scraper.py)
    status              TEXT,                 -- NULL = never fetched | ok | alias | gone | blocked | failed | skipped:<reason>
    route               TEXT,                 -- of the last fetch: direct | oxylabs | oxylabs_js, or a site method's
    http_status         INTEGER,
    last_fetched        TEXT,                 -- the last try, UTC ISO 8601
    checked_at          TEXT,                 -- the last fetch that gave a text, the same one too
    next_fetch          TEXT,                 -- due again (retry, put off, or refetch by hand); NULL = not scheduled
    attempts            INTEGER NOT NULL DEFAULT 0,   -- failed fetches in a row
    last_error          TEXT,
    current_text_id     INTEGER,              -- page_texts.id of the latest content
    alias_of            INTEGER               -- pages.id this page redirects to or names as canonical
);

-- Page content, one row per page x distinct content (scraper.py). A refetch with the same content_hash only
-- updates pages.last_fetched.
CREATE TABLE IF NOT EXISTS page_texts (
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
    html_gz       BLOB,                  -- gzip of the HTML, or of a site method's JSON (by route); NULL: replaced_by has it
    route         TEXT NOT NULL,
    location      TEXT,                  -- Oxylabs routes: the country asked for (SCRAPER["location"]); NULL on the direct route
    extractor_version TEXT,              -- scraping/extract.py VERSION that read the text; another = stale
    replaced_by   INTEGER,               -- page_texts.id of the same page read by newer rules, with another text
    UNIQUE (page_id, content_hash)
);

-- The parts of an answer (extraction.store.extract()): written with it, once, so analyses can point at them. ------

-- An answer's use of a page (a source): one row per answer x page. Never organic results (SEO).
-- docs/database.md, "Source".
CREATE TABLE IF NOT EXISTS sources (
    id            INTEGER PRIMARY KEY,
    answer_id     INTEGER NOT NULL REFERENCES answers(id) ON DELETE CASCADE,
    page_id       INTEGER NOT NULL REFERENCES pages(id),
    url           TEXT NOT NULL,         -- the first address the engine gave for it, raw (tracking tags, #:~:text=)
    role          TEXT,                  -- cited | listed; NULL = the reply doesn't tell: in no figure
    marked        INTEGER,               -- a source mark in the text; NULL = cited, but not told how
    linked        INTEGER,               -- a link in the text; NULL likewise
    rank          INTEGER NOT NULL,      -- order of first appearance within the role; pages only linked come last
    title         TEXT,                  -- only linked: the link's text
    source_name   TEXT,                  -- the engine's label for the source ("The City Gazette")
    description   TEXT,                  -- the page summary the engine showed
    UNIQUE (answer_id, page_id)
);
CREATE INDEX IF NOT EXISTS ix_sources_page ON sources(page_id);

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
    answer_id    INTEGER NOT NULL REFERENCES answers(id) ON DELETE CASCADE,
    rank         INTEGER NOT NULL,       -- the order among the results kept, not Google's own position number
    url          TEXT NOT NULL,
    url_key      TEXT NOT NULL,          -- to compare with pages.url_key; no pages row
    domain       TEXT NOT NULL,
    title        TEXT,
    UNIQUE (answer_id, rank)
);

-- The product cards of an answer, or of Google's results page around it (placement); docs/database.md, "Product".
CREATE TABLE IF NOT EXISTS products (
    id           INTEGER PRIMARY KEY,
    answer_id    INTEGER NOT NULL REFERENCES answers(id) ON DELETE CASCADE,
    placement    TEXT NOT NULL CHECK (placement IN ('answer', 'results_page')),
    position     INTEGER NOT NULL,       -- order in the reply, within the placement
    name         TEXT NOT NULL,
    description  TEXT,
    rating       REAL,
    reviews      INTEGER,
    badge        TEXT,                   -- the engine's label on the card ("Gardener's choice")
    UNIQUE (answer_id, placement, position)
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
    answer_id     INTEGER NOT NULL REFERENCES answers(id) ON DELETE CASCADE,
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
    UNIQUE (answer_id, placement, position)
);

-- The places on an answer's map.
CREATE TABLE IF NOT EXISTS places (
    id           INTEGER PRIMARY KEY,
    answer_id    INTEGER NOT NULL REFERENCES answers(id) ON DELETE CASCADE,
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
    UNIQUE (answer_id, placement, position)
);

-- The searches the assistant ran for an answer.
CREATE TABLE IF NOT EXISTS search_queries (
    id           INTEGER PRIMARY KEY,
    answer_id    INTEGER NOT NULL REFERENCES answers(id) ON DELETE CASCADE,
    position     INTEGER NOT NULL,
    text         TEXT NOT NULL,
    UNIQUE (answer_id, position)
);

-- What each parser declares its replies hold (COVERS): written from the code by extraction.store.write_coverage().
CREATE TABLE IF NOT EXISTS coverage (
    provider  TEXT NOT NULL,
    engine    TEXT NOT NULL,
    object    TEXT NOT NULL,             -- extraction.model.OBJECTS
    since     TEXT,                      -- date of the first reply known to hold it; NULL = only documented
    PRIMARY KEY (provider, engine, object)
);

-- Light analysis (analysis/light.py): what the code itself finds, kept with each record as it was found, with the version
-- of the rules and the configuration it was made with. docs/database.md, "Light analysis".

-- One row per version of the light analysis: what light.version() is a hash of.
CREATE TABLE IF NOT EXISTS light_versions (
    version     TEXT PRIMARY KEY,
    rules       TEXT,                  -- the rules' own versions (analysis/light.py, analysis/mentions.py)
    config      TEXT,                  -- JSON: the brands, labels, domain types and page words they read
    first_used  TEXT NOT NULL          -- UTC ISO 8601
);

-- One row per answer, with a text or without.
CREATE TABLE IF NOT EXISTS answer_light (
    answer_id      INTEGER PRIMARY KEY REFERENCES answers(id) ON DELETE CASCADE,
    light_version  TEXT NOT NULL REFERENCES light_versions(version),
    words          INTEGER NOT NULL,   -- of answer_md (analysis/text.py); 0 without a text
    n_cited        INTEGER NOT NULL    -- pages it cites (sources)
);

-- The tracked brands an answer's question names. kind, here and below: the brand's when the record was analysed.
CREATE TABLE IF NOT EXISTS question_brands (
    answer_id      INTEGER NOT NULL REFERENCES answers(id) ON DELETE CASCADE,
    brand_id       INTEGER NOT NULL REFERENCES brands(id),
    kind           TEXT NOT NULL,
    PRIMARY KEY (answer_id, brand_id)
);

-- The tracked brands an answer's text names, less the confirmed false matches.
CREATE TABLE IF NOT EXISTS mentions (
    answer_id      INTEGER NOT NULL REFERENCES answers(id) ON DELETE CASCADE,
    brand_id       INTEGER NOT NULL REFERENCES brands(id),
    kind           TEXT NOT NULL,
    first_pos      INTEGER NOT NULL,     -- 1 = first tracked brand named in the answer
    mention_count  INTEGER NOT NULL,
    snippet        TEXT,                 -- text around the first match, to spot false positives
    PRIMARY KEY (answer_id, brand_id)
);

-- Tracked brands in a product's name, an ad's advertiser or title, a place's name (common.brands.brand_mentions).
-- Never mentions: those are the answer's text.
CREATE TABLE IF NOT EXISTS product_brands (
    product_id  INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    brand_id    INTEGER NOT NULL REFERENCES brands(id),
    kind        TEXT NOT NULL,
    PRIMARY KEY (product_id, brand_id)
);

CREATE TABLE IF NOT EXISTS ad_brands (
    ad_id       INTEGER NOT NULL REFERENCES ads(id) ON DELETE CASCADE,
    brand_id    INTEGER NOT NULL REFERENCES brands(id),
    kind        TEXT NOT NULL,
    PRIMARY KEY (ad_id, brand_id)
);

CREATE TABLE IF NOT EXISTS place_brands (
    place_id    INTEGER NOT NULL REFERENCES places(id) ON DELETE CASCADE,
    brand_id    INTEGER NOT NULL REFERENCES brands(id),
    kind        TEXT NOT NULL,
    PRIMARY KEY (place_id, brand_id)
);

-- Every domain an answer has (its sources, organic results, ads, places and offers, and the main address of a page
-- cited through another one): what the site was when the answer was analysed.
CREATE TABLE IF NOT EXISTS answer_sites (
    answer_id   INTEGER NOT NULL REFERENCES answers(id) ON DELETE CASCADE,
    domain      TEXT NOT NULL,
    site_type   TEXT NOT NULL,           -- one of domain_types, or a label's that isn't: docs/database.md
    site_role   TEXT,                    -- what the code does with the type: config.ROLES; NULL = nothing of its own
    brand_id    INTEGER REFERENCES brands(id),   -- official: its owner; reseller: the brand resold
    brand_kind  TEXT,
    PRIMARY KEY (answer_id, domain)
);

-- One row per source: the page as it was for this citation.
CREATE TABLE IF NOT EXISTS source_light (
    source_id      INTEGER PRIMARY KEY REFERENCES sources(id) ON DELETE CASCADE,
    light_version  TEXT NOT NULL REFERENCES light_versions(version),
    text_id        INTEGER REFERENCES page_texts(id),   -- the text it was read with; NULL = none fetched yet
    page_type      TEXT NOT NULL,        -- video | social_post | thread | home | product | listing | article | other | unknown
    age_days       INTEGER               -- collected_on - the text's published date; NULL if unknown or later
);
CREATE INDEX IF NOT EXISTS ix_source_light_text ON source_light(text_id);

-- One row per page text analysed.
CREATE TABLE IF NOT EXISTS text_light (
    text_id            INTEGER PRIMARY KEY REFERENCES page_texts(id) ON DELETE CASCADE,
    light_version      TEXT NOT NULL REFERENCES light_versions(version),
    words              INTEGER NOT NULL,   -- of text_md (analysis/text.py), as question_headings
    question_headings  INTEGER NOT NULL,   -- headings ending in "?"
    site_type          TEXT NOT NULL       -- of its page's domain
);

-- The tracked brands a page text names, less the confirmed false matches.
CREATE TABLE IF NOT EXISTS page_mentions (
    text_id        INTEGER NOT NULL REFERENCES page_texts(id) ON DELETE CASCADE,
    brand_id       INTEGER NOT NULL REFERENCES brands(id),
    kind           TEXT NOT NULL,
    first_pos      INTEGER NOT NULL,
    mention_count  INTEGER NOT NULL,
    snippet        TEXT,
    PRIMARY KEY (text_id, brand_id)
);

-- False matches confirmed by hand (Data quality): in this reply or page text, the brand our text search found is
-- something else. The light analysis leaves it out; the LLM analyses only flag one (their false_match_field).
CREATE TABLE IF NOT EXISTS false_matches (
    id          INTEGER PRIMARY KEY,
    reply_id    INTEGER REFERENCES replies(id) ON DELETE CASCADE,      -- one of the two
    text_id     INTEGER REFERENCES page_texts(id) ON DELETE CASCADE,
    brand_id    INTEGER NOT NULL REFERENCES brands(id),
    editor      TEXT NOT NULL,
    at          TEXT NOT NULL,         -- UTC ISO 8601
    removed     TEXT,                  -- JSON: the mention left out, to put back; NULL = the brand isn't found
    UNIQUE (reply_id, brand_id),
    UNIQUE (text_id, brand_id),
    CHECK ((reply_id IS NULL) <> (text_id IS NULL))
);

-- Whether a page quote is on the page text its citation was read with.
CREATE TABLE IF NOT EXISTS quote_checks (
    quote_id      INTEGER NOT NULL REFERENCES quotes(id) ON DELETE CASCADE,
    text_id       INTEGER NOT NULL REFERENCES page_texts(id) ON DELETE CASCADE,
    found         INTEGER NOT NULL,
    PRIMARY KEY (quote_id, text_id)
);

-- The site types: those the instance declares (their order is the setting `type_order`) and the roles' own, which are
-- always there (config.ROLE_TYPES).
CREATE TABLE IF NOT EXISTS domain_types (
    type        TEXT PRIMARY KEY,
    type_group  TEXT NOT NULL,         -- the group the figures show it under
    role        TEXT                   -- what the code does with it: config.ROLES; NULL = nothing of its own
);

-- Per domain: the route the scraper starts with (pre-set in config or learned) and how it has gone.
CREATE TABLE IF NOT EXISTS domains (
    domain         TEXT PRIMARY KEY,
    route          TEXT,                 -- learned: oxylabs after direct was blocked twice
    blocked_count  INTEGER NOT NULL DEFAULT 0
);

-- Full-text search over answers
CREATE VIRTUAL TABLE IF NOT EXISTS answers_fts USING fts5(
    answer_md, answer_id UNINDEXED, tokenize = 'unicode61 remove_diacritics 2'
);

-- Job queue (jobqueue.py, worked by tick.py) -----------------------------------

-- One job per task × item × version. A task's rules are in config.TASKS. A failed job is queued again (after
-- backoff) until max_attempts; a job left running by a tick that died is queued again once locked_until passes.
CREATE TABLE IF NOT EXISTS jobs (
    id            INTEGER PRIMARY KEY,
    task          TEXT NOT NULL,         -- analyse_answer | analyse_page | fetch_page
    item_key      TEXT NOT NULL,         -- what the job is about: LLM tasks, marks.id; fetch_page, <page id>:<due date>
    version       TEXT NOT NULL,         -- the task's (LLM: the analysis's) version
    status        TEXT NOT NULL DEFAULT 'queued',   -- queued | running | waiting | done | failed | skipped
    run_after     TEXT,                  -- not before this (retry backoff); UTC ISO 8601
    attempts      INTEGER NOT NULL DEFAULT 0,
    last_error    TEXT,
    rejected      TEXT,                  -- LLM tasks: the last reply a check rejected (cut at 8 KB), for review
    locked_until  TEXT,                  -- while running
    external_id   TEXT,                  -- while waiting and after: e.g. the Azure batch id
    model         TEXT,                  -- LLM tasks: deployment used by the latest attempt
    light_version TEXT,                  -- LLM tasks: the light analysis the latest request was filled from
    input_hash    TEXT,                  -- LLM tasks: of what it was filled with (storage/marks.py, input_hash())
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
    source       TEXT NOT NULL,         -- tick | collect | scraper | llm_analysis | redo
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
                                        -- ours: gone | no room (tasks/llm.py, ENDED)
    polled_at      TEXT,
    finished_at    TEXT,
    request_counts TEXT,                -- JSON: total, completed, failed
    errors         TEXT,
    input_gz       BLOB,                -- the request lines sent
    output_gz      BLOB                 -- the output and error lines received (completed batches)
);

-- LLM analysis (tasks/analyse.py; definitions in analyses/<name>/, docs/llm_analysis.md) ----------

-- Every version of every analysis definition, loaded from analyses/<name>/ or saved by the app.
-- The one made current last is the current one (current_analyses): new records want it, and its outputs count first.
CREATE TABLE IF NOT EXISTS analyses (
    name          TEXT NOT NULL,
    version       TEXT NOT NULL,         -- hash of config + prompt + schema (llm.definitions.version())
    current_since TEXT NOT NULL,         -- made current last at: UTC ISO 8601, always with microseconds
    config        TEXT NOT NULL,         -- analysis.yaml as JSON
    prompt        TEXT NOT NULL,
    schema        TEXT NOT NULL,         -- JSON, with its {{placeholders}}
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (name, version),
    UNIQUE (name, current_since)
);

-- The test cases of an analysis (docs/llm_analysis.md, "Test cases"). The MCP server's role has no right to them.
CREATE TABLE IF NOT EXISTS eval_cases (
    analysis    TEXT NOT NULL,         -- analyses.name
    case_id     TEXT NOT NULL,
    position    INTEGER NOT NULL,      -- in the order of cases.yaml
    expected    TEXT NOT NULL,         -- JSON: its entry of cases.yaml: the problem it tests, what is expected, notes
    front       TEXT NOT NULL,         -- JSON: its text's front matter: item_type, context, brands_found
    text        TEXT NOT NULL,
    PRIMARY KEY (analysis, case_id)
);

-- Which analyses run for which prompt: on what is collected from the switch on. Its date is in the change log.
CREATE TABLE IF NOT EXISTS prompt_analyses (
    prompt_id   INTEGER NOT NULL REFERENCES prompts(id) ON DELETE CASCADE,
    analysis    TEXT NOT NULL,         -- analyses.name
    PRIMARY KEY (prompt_id, analysis)
);

-- Which record needs which analysis, and in which version (storage/marks.py): one per analysis x answer or page text.
-- A record no longer needed keeps its mark and its outputs, out of every figure.
CREATE TABLE IF NOT EXISTS marks (
    id             INTEGER PRIMARY KEY,
    analysis       TEXT NOT NULL,      -- analyses.name
    answer_id      INTEGER REFERENCES answers(id) ON DELETE CASCADE,
    text_id        INTEGER REFERENCES page_texts(id) ON DELETE CASCADE,
    needed         INTEGER NOT NULL,   -- 1: the record counts and the wanted version's trigger selects it
    wanted_version TEXT NOT NULL,      -- analyses.version the queue makes
    pinned_version TEXT,               -- set by hand: the version whose output counts
    request_id     INTEGER REFERENCES redo_requests(id),   -- of a past record: what asked for it
    waits          INTEGER NOT NULL DEFAULT 0,   -- 1: nobody has said yes to it yet, on that request
    collection_id  INTEGER NOT NULL,   -- the latest collection (its id) that asked for it: only a later one asks again
    UNIQUE (analysis, answer_id),
    UNIQUE (analysis, text_id),
    CHECK ((answer_id IS NULL) <> (text_id IS NULL)),
    CHECK (waits = 0 OR request_id IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS ix_marks_answer ON marks(answer_id);
CREATE INDEX IF NOT EXISTS ix_marks_text ON marks(text_id);
CREATE INDEX IF NOT EXISTS ix_marks_request ON marks(request_id);

-- One validated reply per mark x version; the same version made again replaces it.
CREATE TABLE IF NOT EXISTS outputs (
    id            INTEGER PRIMARY KEY,
    mark_id       INTEGER NOT NULL REFERENCES marks(id) ON DELETE CASCADE,
    version       TEXT NOT NULL,       -- analyses.version that made it
    light_version TEXT NOT NULL,       -- the light analysis it was made from
    input_hash    TEXT NOT NULL,       -- of what its request was filled with (storage/marks.py, input_hash())
    out_of_step   INTEGER NOT NULL DEFAULT 0,   -- 1: the record gives something else now
    job_id        INTEGER NOT NULL REFERENCES jobs(id),
    model         TEXT NOT NULL,
    output        TEXT NOT NULL,       -- the validated JSON
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (mark_id, version)
);

-- outputs.output flattened (llm/flatten.py): what the dashboard reads.
CREATE TABLE IF NOT EXISTS analysis_fields (
    output_id   INTEGER NOT NULL REFERENCES outputs(id) ON DELETE CASCADE,
    record      TEXT NOT NULL,         -- top-level field of a list or object; '' for a top-level scalar
    position    INTEGER NOT NULL,      -- index (1…) in a top-level list of objects, else 0
    field       TEXT NOT NULL,         -- path inside the record, dots between levels
    n           INTEGER NOT NULL,      -- index (1…) in a list of scalars, else 0
    value       TEXT,
    PRIMARY KEY (output_id, record, position, field, n)
);

-- Indexes for the figures (figures/)
CREATE INDEX IF NOT EXISTS ix_mentions_brand ON mentions(brand_id);

-- The version of this schema the database has (storage/db.py, SCHEMA_VERSION): one row, written after the rest.
CREATE TABLE IF NOT EXISTS schema_version (
    version     INTEGER NOT NULL
);

-- The views, dropped in the order they depend on each other.
DROP VIEW IF EXISTS mark_states;
DROP VIEW IF EXISTS current_outputs;
DROP VIEW IF EXISTS mark_outputs;
DROP VIEW IF EXISTS current_analyses;
DROP VIEW IF EXISTS source_details;
DROP VIEW IF EXISTS current_answers;

-- The answers that count, one per reply that has been read, with the collection each belongs to: what the figures and
-- the analyses read. The figures leave out the collections under way (ended_at IS NULL).
CREATE VIEW current_answers AS
SELECT a.id AS answer_id, r.id AS reply_id, c.id AS collection_id, c.provider, c.due_at, c.ended_at,
       substr(c.due_at, 1, 10) AS collected_on, r.prompt_id, r.engine, r.location, a.has_answer, a.answer_md
FROM replies r
JOIN collections c ON c.id = r.collection_id
JOIN answers a ON a.id = r.answer_id;

-- Every source with its answer, page and light analysis: the site and the page as they were for that answer. Live: the
-- brand's name and the type's group. The owner rule is the one in analysis/domains.owner(). A type that isn't declared
-- has the group `other`.
CREATE VIEW source_details AS
SELECT s.id AS source_id, s.answer_id, a.engine, a.provider, a.collected_on,
       s.role, s.marked, s.linked, s.rank, s.page_id,
       p.url, p.domain, w.site_type AS domain_type, b.name AS domain_brand, w.brand_kind,
       COALESCE(t.type_group, 'other') AS type_group, w.site_role AS domain_role,
       CASE WHEN w.site_role = 'official' AND w.brand_kind IN ('own', 'own_property') THEN 'ours'
            WHEN w.site_role = 'official' AND w.brand_kind = 'competitor' THEN 'competitor'
            ELSE 'third_party' END AS owner,
       l.page_type, l.age_days, l.text_id
FROM sources s
JOIN current_answers a ON a.answer_id = s.answer_id
JOIN pages p ON p.id = s.page_id
LEFT JOIN answer_sites w ON w.answer_id = s.answer_id AND w.domain = p.domain
LEFT JOIN domain_types t ON t.type = w.site_type
LEFT JOIN brands b ON b.id = w.brand_id
LEFT JOIN source_light l ON l.source_id = s.id;

-- Each analysis's current version: the one made current last.
CREATE VIEW current_analyses AS
SELECT a.name, a.version, a.current_since, a.config, a.prompt, a.schema, a.created_at
FROM analyses a
WHERE NOT EXISTS (SELECT 1 FROM analyses b WHERE b.name = a.name AND b.current_since > a.current_since);

-- Per mark that has any, the output that would count: the pinned version's, else that of the version made current last.
CREATE VIEW mark_outputs AS
SELECT o.id AS output_id, o.mark_id, m.analysis, m.answer_id, m.text_id, m.needed, m.wanted_version, m.pinned_version,
       o.version, o.light_version, o.out_of_step, o.job_id, o.model, o.output, o.created_at
FROM marks m
JOIN outputs o ON o.id = COALESCE(
    (SELECT x.id FROM outputs x WHERE x.mark_id = m.id AND x.version = m.pinned_version),
    (SELECT x.id FROM outputs x JOIN analyses v ON v.name = m.analysis AND v.version = x.version
     WHERE x.mark_id = m.id ORDER BY v.current_since DESC LIMIT 1));

-- The outputs that count, one per mark still needed: what the figures read.
CREATE VIEW current_outputs AS
SELECT output_id, mark_id, analysis, answer_id, text_id, wanted_version, pinned_version, version, light_version,
       out_of_step, job_id, model, output, created_at
FROM mark_outputs
WHERE needed = 1;

-- How far each mark is, for the queue, the captions, Data quality, the Pipeline page and the retries. state: of the
-- version wanted; one made again by hand that failed is failed, and its earlier output still counts. output_id, version
-- out_of_step and other_version (1: not the one wanted): of the output that counts, if any. It is found as mark_outputs
-- finds it, not through that view: Postgres may join the two row by row when it has no statistics (after a load).
CREATE VIEW mark_states AS
SELECT m.id AS mark_id, m.analysis, m.answer_id, m.text_id, m.needed, m.wanted_version, m.pinned_version, m.request_id,
       CASE WHEN m.needed = 0 THEN 'not needed'
            WHEN j.status IN ('queued', 'running', 'waiting') THEN 'under way'
            WHEN j.status = 'failed' THEN 'failed'
            WHEN w.id IS NOT NULL THEN 'done'
            WHEN m.waits = 1 AND r.declined_at IS NULL THEN 'waiting for OK'
            WHEN m.waits = 1 THEN 'declined'
            ELSE 'due' END AS state,
       j.id AS job_id, j.status AS job_status, j.last_error AS reason, c.id AS output_id, c.version, c.out_of_step,
       CASE WHEN c.version <> m.wanted_version THEN 1 ELSE 0 END AS other_version, r.declined_at
FROM marks m
LEFT JOIN jobs j ON j.task = CASE WHEN m.answer_id IS NULL THEN 'analyse_page' ELSE 'analyse_answer' END
                AND j.item_key = CAST(m.id AS TEXT) AND j.version = m.wanted_version
LEFT JOIN outputs w ON w.mark_id = m.id AND w.version = m.wanted_version
LEFT JOIN outputs c ON m.needed = 1 AND c.id = COALESCE(
    (SELECT x.id FROM outputs x WHERE x.mark_id = m.id AND x.version = m.pinned_version),
    (SELECT x.id FROM outputs x JOIN analyses v ON v.name = m.analysis AND v.version = x.version
     WHERE x.mark_id = m.id ORDER BY v.current_since DESC LIMIT 1))
LEFT JOIN redo_requests r ON r.id = m.request_id;
