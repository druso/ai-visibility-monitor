# Development

How the code is organised and the rules it relies on, for anyone changing it. What the pipeline does is in
[overview.md](overview.md); the tables in [database.md](database.md); the services and the tick in
[deployment.md](deployment.md); the scraping and LLM services in [providers.md](providers.md); running the tests in
[testing.md](testing.md).

## Code layout

`src/` holds the entry scripts (`python src/<name>.py`: `tick`, `collect`, `redo`, `configuration`, `scraper`, `llm_analysis`,
`export`, `mcp_server`, `people`, `check_config`; `streamlit run src/app.py`), `config.py` (the settings we choose),
`jobqueue.py` (the queue), `past.py` (the work of a [request about the
past](llm_analysis.md#asking-for-the-past-again)), `instance.py` (a configuration folder as a whole: its check, and
[what an instance's own tests may use](testing.md#an-instances-own-tests)) and one package per layer. `scripts/` holds
the maintainer's tools, which are not in the image: `release_check.py`
([testing.md](testing.md#before-and-after-a-release)) and `check_neutral.py`
([testing.md](testing.md#brand-neutrality)).

| Package | What it holds |
|---|---|
| `connectors/` | One module per external service: `oxylabs` (AI-engine jobs and page scrapes), `brightdata`, `azure_openai`, `web` (the direct route: SSRF guard, robots.txt, throttle), `retry`. Auth, endpoints, retries, prices; no database. |
| `collection/` | Collections and their replies (`replies.py`: open, send, poll, store, end), one adapter per provider, `reading.py` (a stored reply → an answer with its analyses), `redirects.py` (Google's source redirects). |
| `extraction/` | Raw reply → answer, sources, quotes, organic results, products, ads, places, search queries (`store.py`), through one parser per provider (`parsers/`, each with its version per engine); what a parser returns is `model.py`. |
| `analysis/` | The light analysis of each record (`light.py`; `mentions.py`, `domains.py`, `pages.py`, `text.py`) and the quote checks (`quotes.py`). |
| `scraping/` | Fetch one page through its routes (`fetch.py`) and extract it (`extract.py`), or by its site's own method (`sites.py`); no database (worker threads). |
| `tasks/` | One module per queue task (`fetch_page`; `analyse`: `analyse_answer` and `analyse_page`), the LLM queue machinery (`llm.py`), the eval runner (`evaluate.py`). Importing the package registers the tasks. |
| `llm/` | LLM analyses, pure: definitions and their validation, templates, reply checks, flattening, trigger conditions as SQL, test case scoring. |
| `storage/` | Connection and schemas (`db.py`), configuration tables (`config_tables.py`), their files (`config_files.py`: reading them, and a start's; `config_exchange.py`: export, compare, import), when the next collection opens (`schedule.py`), what failed and trying it again (`retries.py`), requests about the past (`redo_requests.py`), recorded costs (`spend.py`), the tick lock, logs, rejected-key alerts, source health per engine (`health.py`), false matches confirmed by hand (`false_matches.py`), which record needs which LLM analysis (`marks.py`), export / restore. |
| `common/` | URL normalisation (`url_key`), brand matching, the site types and their rules (`site_types.py`), the light analysis's version (`light_rules.py`), helpers several layers share. |
| `figures/` | Every figure, for the dashboard and the MCP server alike, no Streamlit: what counts (`basis.py`), the metrics (`metrics.py`), a metric over time (`windows.py`), the statistics (`stats.py`), any figure by any field of an analysis (`ask.py`, with `fields.py` and `splits.py`), what each figure means (`definitions.py`), what a saved question names that is gone (`saved.py`), the action rules (`actions.py`), and the reads behind a page: `analyses`, `answers`, `sources`, `seo`, `evidence`, `compare`. |
| `operations/` | How the instance runs and is set up, no Streamlit: readiness, collections, costs and queue (`status.py`), what the Configuration page shows (`setup.py`), the sections of the configuration and the views of the pipeline's health as the web app and the MCP tools show them (`sections.py`, `health.py`), what may skew the figures (`quality.py`). |
| `dashboard/` | The Streamlit pages (`views/`). |
| `questions/` | What can be asked of the data, for the tools and the dashboards alike: figures, sources and actions (`findings.py`), answers and pages (`content.py`), the inputs they share (`scope.py`), the form of a reply (`reply.py`). |
| `dashboards/` | The web app's dashboards ([dashboards.md](dashboards.md)), nothing of how they are drawn: the kinds of module (`modules.py`), a whole one (`boards.py`), changing one (`edits.py`), the notes' text (`text.py`), `starters/`. |
| `changes.py` | The one way to change something from an assistant: prepare, apply, undo ([below](#changes-from-an-assistant)). |
| `mcpserver/` | The MCP server ([mcp.md](mcp.md)): the tools by group (those of `questions/`, `setup.py`, `health.py`, `boards.py`, `changing.py`; listed in `tools.py`), their descriptions and permissions (`descriptions.py`), the roles' tables (`editor.py`: of those that change something), who calls and how an assistant signs a person in (`oauth.py`). |
| `accounts/` | Who may sign in ([accounts.md](accounts.md)): `people.py` (add, change, reset, remove, a new password, and the rules), `roles.py`, `passwords.py`, `signin.py` (the steps of a sign-in on the database), `google.py`, `sessions.py`, `grants.py` (the assistants a person connected, their codes and tokens), `line.py` (the waiting line of slow work), `database.py` (their own connection and database role). |
| `web/` | The server-rendered web app, served by the MCP service: `app.py` (routes, guard, headers), `browser.py` (cookies, the path to go on to, the content policy), `address.py` and `reading.py` (what a page is asked, and its connection), `text.py` (words from outside as HTML), one module per page, `templates/` (Jinja2), `static/`. |

- **Imports are absolute** from `src/` (`from storage import db`), never relative. Package modules are imported,
  never run: none has `if __name__ == "__main__"`. A script's folder goes first on `sys.path`, so a runnable module
  inside a package could shadow the standard library.
- **No package named like a stdlib module** (`queue`, `http`, `email`, `html`, `json`) or `app` (clashes with
  `app.py`). That is why the queue is `jobqueue.py` and the MCP package `mcpserver`, never `mcp` (the SDK's name).
- **Imports go one way.** Entry scripts may import anything; nothing imports an entry script.

  | Layer | May import |
  |---|---|
  | `config` | nothing |
  | `common` | `config` |
  | `connectors` | `common`, `config` |
  | `storage` | `connectors` (each provider's unit, for costs), `llm` (an analysis's trigger and templates: `marks.py`; its files), `common`, `config` |
  | `jobqueue` | `storage`, `config` |
  | `extraction.model` | nothing |
  | `extraction.parsers` | `extraction.model`, `common` (pure) |
  | `extraction`, `analysis` | `storage`, `common`, `config` (`extraction` also its parsers and model) |
  | `scraping` | `connectors`, `common`, `config` |
  | `collection` | `extraction` (an adapter also its provider's parser: `incomplete()`), `analysis`, `connectors`, `storage`, `common`, `config` |
  | `llm` | `common`, `config` (pure: no connection) |
  | `tasks` | `jobqueue`, `llm`, `scraping`, `analysis`, `connectors`, `storage`, `common`, `config` |
  | `figures` | `llm` (the kinds of a schema's fields, an analysis's trigger), `storage`, `common`, `config` |
  | `operations` | `figures`, `analysis` (what a draft of the site types would read otherwise), `llm`, `storage`, `common`, `config` |
  | `dashboard` | `figures`, `operations`, `llm` (to validate an analysis edited in the app), `storage`, `common`, `config` |
  | `past` | `collection`, `tasks`, `analysis`, `storage` |
  | `instance` | `llm`, `storage`, `analysis`, `common`, `config` |
  | `changes` | `operations`, `storage` |
  | `questions` | `figures`, `operations`, `storage`, `config` |
  | `dashboards` | `changes`, `questions`, `figures`, `storage` |
  | `mcpserver` | `changes`, `dashboards`, `questions`, `figures`, `operations`, `accounts`, `storage`, `config` |
  | `accounts` | `storage`, `config` |
  | `web` | `dashboards`, `questions`, `figures`, `operations`, `accounts`, `storage`, `config` |

  `tests/test_layout.py` enforces the table, the no-`__main__` rule and that `figures/` and `operations/`
  never import Streamlit. When it fails, move the code to the right layer; don't widen the rule.
- **Adding a provider** = a connector, a collection adapter and a parser, one line in each of
  `connectors.PROVIDERS`, `collection.replies.PROVIDERS` and `extraction.parsers.PARSERS`, its name in
  `config.PROVIDERS` and its prices in `config.PROVIDER_PRICES`. **Adding an engine** = its name in `config.ENGINES` (a provider collects only the engines in
  both that list and its connector's `ENGINES`); per provider, its endpoint or dataset and payload in the connector's
  `ENGINES` and its price in `config.PROVIDER_PRICES`, its branch in the provider's parser (`parse()`) with an entry in that module's
  `VERSION` and `COVERS`, a reply in `tests/test_contract.py`, which every parser must pass, and fixtures in
  `tests/fixtures/`; its row in [database.md](database.md#where-each-reply-gives-its-sources);
  its name and colour in the dashboard (`ENGINE_NAMES` in `definitions.py` and `views/actions.py`, `ENGINE_COLORS` in
  `views/common.py`). **Adding a queue task** = a module in `tasks/`, its import line in `tasks/__init__.py`, its
  rules in `config.TASKS`.

## Conventions

- **Where a setting goes:**
  - Facts about a service (base URLs, endpoints and payloads per engine, datasets, billing unit, retry
    policy, the name of its key): its connector module.
  - Our tunable choices: `config.py` (`ENGINES`, `LOCATIONS`, `MAX_ATTEMPTS`, `SCHEDULE`, `TICK`, `TASKS`,
    `SCRAPER`, `LLM_MODELS`, `LLM_BATCH`), and the prices (`PROVIDER_PRICES`, `LLM_PRICES`), which change without the
    code.
  - Constants of one stage: that module (`POLL_EVERY_S`, `POLL_TIMEOUT_S` in `collection/replies.py`, `BATCH` in
    `collection/brightdata.py`, each task's `TASK` and `VERSION`, the parsers' `VERSION`s).
- **Terms** are defined in [database.md](database.md#concepts) and used in that sense everywhere: a *source* is any
  use of a page, *cited* only the role `cited`; a *mention* is a tracked brand named in a text, never a link.
  `page_texts.links` are a page's outbound links, not sources.
- **Nothing brand- or industry-specific in code or views.** The brands, prompts and labels are configuration; one
  deployment tracks one brand set. **The core has no list of categories,** not even a neutral one: site types, their groups
  and an industry's words are declared by the instance ([configuration.md](configuration.md#site-types)). Code that treats
  some sites differently asks for a role (`config_tables.site_types(con)`:
  `role()`, `having()`; `source_details.domain_role`); a new
  behaviour adds a role to `config.ROLES`, never a type. `tests/test_categories.py` runs a second industry and fails when a
  category or a word of one industry comes back into the code.
- **Configuration lives in the database** (`storage/config_tables.py`), every change logged in `config_changes`; files
  bring it in and take it out ([configuration.md](configuration.md#files-and-database)). The rules of a value are there
  too, one `…_problems()` function each, used by a start, an import, the app's saves and
  [`check_config.py`](configuration.md#checking-the-folder): a new rule goes in that function, once. `put_…()` writes and
  logs within the caller's transaction, `save_…()` is one edit, checked and committed. `config_tables.py` can't see an
  analysis's schema: the callers that can pass its fields in. A reworded prompt is a new row, never an edit.
- **A new kind of configuration** needs its rules in `config_tables.py`, its reader in `config_files.py`, its rows in
  `config_exchange.py` (an export brought in again must change nothing: a test checks) and its line in
  [configuration.md](configuration.md#files-and-database). Only what describes the deployment is a setting of
  `src/config.py`.
- **Which of the two:** a check that must run without network libraries (`instance.py`) may import `config_files.py`, never
  `config_exchange.py`.
- **The Docker image** holds no configuration folder ([configuration.md](configuration.md)): an instance builds `FROM`
  it and copies its own into `/app/config`, or mounts one there.
- **A configuration change** makes a new version of the light analysis (`analysis.light.version()`) when it touches what
  that reads: the brands, the labels, the declared site types or the page words. New records are read with it, past ones
  stay ([Light analysis](#light-analysis)). The dashboard writes only configuration tables (through `config_tables`,
  after `common.editor_form()`), confirmed false matches (`storage/false_matches.py`, logged), requests about the past
  and the yes or no to them (`storage/redo_requests.py`, logged) and, on the Pipeline page, queues failed work again
  (`storage/retries.py`, logged); the work itself is the tick's.
- **Secrets** come from the service's variables when hosted and, locally, from the environment, the instance's `.env`,
  then the checkout's `.env` (`config.secret()`; [configuration.md](configuration.md#secrets); list in
  `.env.example`). Never print or commit them.

## Access

Who may do what is enforced twice, by the code and by the database.

- **Every page declares the permission it needs** (`read`, `configure` or `people`), that it is for everyone signed in,
  or that it is public: its line in `web.app.ROUTES`. A route without one can't be written, and `tests/test_web.py`
  walks the service's whole route table for one added another way.
- **Every MCP tool declares one too,** beside its description: `mcpserver/descriptions.py`, `NEEDS`. A tool without one
  stops the start, and fails `tests/test_mcp.py`.
- **The permission is checked on every request,** from the account as it is then: a page's in the guard (`web/app.py`),
  a tool's before it runs (`mcpserver.server.wrap()`), with the role read when the token was. So a changed role, a
  removal or a disconnected assistant counts at once. A named token and the local server count as a reader. The code
  asks `accounts.roles.allows(role, permission)`, never which role someone has; a test fails on a role's name outside
  `accounts/roles.py`.
- **Whoever signed in with a temporary password opens nothing** until they choose their own, but for the routes marked
  `with_temporary`: `/account` and `/logout`.
- **What reads runs on a database role that can only read. What writes has its own role,** limited to the tables it
  needs: the MCP tools that read on `geo_mcp`, those that change something on `geo_editor`, the accounts on `geo_accounts` ([mcp.md](mcp.md#the-database-roles)). A tool's
  connection follows from the permission it declares and from nothing else (`server.CONNECTIONS`): one that says `read`
  and tries to write is stopped by the database, whoever calls it. At its
  start the service refuses the admin URL on either (a superuser, or a role that may add prompts or create in the
  database); it doesn't look for every grant too many, so the roles are made with `--role-sql` only.
- **A new kind of write means a new grant,** reviewed in the same change.

A permission that a tool declares needs its connection in `server.CONNECTIONS`: without it the server doesn't start.

### Changes from an assistant

`changes.py` holds the steps ([mcp.md](mcp.md#changing-something)) and knows nothing of what is changed. Every tool that needs
more than `read` goes through them: one prepares, and only `apply_change` writes. The server commits when the reply is ready, so
whatever fails on the way leaves nothing.

**Adding something that can be changed:**

1. A `changes.Kind` in the package it belongs to (`dashboards/edits.py` is the example): how one is read, written, checked and described,
   and its page. Its state is a dict that JSON can hold, the same whenever nothing changed, since it is compared.
2. The tool that turns what is asked into the whole new state and calls `changes.prepare()`. A parameter `who` is the caller's
   name: the server fills it in, as it does `con`.
3. The kind in `changing.KINDS`, its table in `editor.WRITES` (then the SQL of the role again, on every instance) and in
   `operations.setup.SECTIONS`, for the history.

**A page** is an async function that takes a `Visit` and returns a Starlette response, usually
`visit.render("x.html", …)`, plus its line in `ROUTES`. The guard has run by then: `visit.session` says who it is,
`visit.form` holds a form's text fields, and `visit.may(permission)` says what else to show.

- **A form** is a `POST` with the hidden field `csrf` (`session.csrf`). The guard refuses one whose `Origin` isn't ours
  or whose token isn't the session's, before the page's function runs. A public page has no session, so only its
  `Origin` is checked; one that wants to know who is there asks `await visit.signed_in()`.
- **Without a session** the guard leads to `/login?next=<the page>`. A `next` always passes through
  `browser.safe_next()`, which takes a path of this site only.
- **Database work** goes through `await accounts.database.run(fn, *args)`: `fn(con, *args)` in a worker thread, on a
  fresh connection, committed unless it raises, at most 3 at once, apart from the tools' 3. Nothing slow happens in it:
  a password is hashed, and Google asked, between two of them, in the threads of a `Line` (`accounts/line.py`), which
  also limits how many may wait.
- **What signs someone in or changes a password** locks `accounts` first and reads the account again, like a change to
  people, then touches `sessions` and `signin_failures`, always in this order. The assistants' tables come after:
  `oauth_clients`, `oauth_requests`, `oauth_grants`, `oauth_tokens`.
- **What an assistant sends** (`/register`, `/authorize`, `/token`, `/revoke`) is the SDK's to receive and
  `mcpserver/oauth.py`'s to judge. Its database work waits in a `Line`, since anyone may send it: one for `/register` and
  `/authorize`, one for `/token` and `/revoke`, one for the token of a call. Using a code or a refresh token
  (`accounts/grants.py`, `swap()`) locks the connection's row first, so a second use at the same moment waits, then sees
  the first. Only hashes are stored.
- **A change to people** is a function of `accounts/people.py`, which locks `accounts`, checks again that whoever asks
  may still do it, then the rules (`Refused` carries what to tell them), and logs it.
- **Headers** are added around the whole service (`web.app.Headers`), errors and redirects included: no script, no
  inline style, nothing from another site, no framing, no caching. A reply that needs another content policy sets its
  own, with `browser.content_policy()`: the login page lets its forms go on to Google.
- **Errors:** an exception's message may quote what someone typed, so it is neither shown nor logged: only its type and
  the line of code.

## Database code

- **One code path for both engines** (`storage/db.py`): `DATABASE_URL` set → Postgres through `PgConnection`, which
  takes SQLite-style SQL (`?` placeholders, rewritten to `%s`; a literal `%` is escaped for you); otherwise SQLite at
  `config.DB_PATH`, created if missing. `DATABASE_URL=` (empty) forces SQLite. The data folder is the instance folder's
  `data/` when `GEO_CONFIG_DIR` names one, else the checkout's `data/`; `GEO_DATA_DIR` / `GEO_DB` override the data
  folder and the SQLite path ([configuration.md](configuration.md#several-instances-on-one-checkout)).
- **SQL both accept:** `?` placeholders, `ON CONFLICT`, `RETURNING`. No `INSERT OR
  IGNORE`, no `lastrowid`, no SQLite date functions (compute dates in Python).
- **Never `INSERT OR REPLACE`:** it deletes and re-inserts, giving a new id and breaking references. Upsert with `ON
  CONFLICT … DO UPDATE … RETURNING id`.
- **Replies and answers are never rewritten.** What a provider sent (`replies.raw_json`) is stored once; an answer and
  its parts are inserted once, by `extraction/store.py` alone, and a new reading is a new answer. `tests/test_layout.py`
  fails on a statement that changes or deletes them, and names the modules that may write each of these tables.
- **Read answers through `current_answers`** ([database.md](database.md#tables)), never `answers` or `replies` joined by
  hand: it holds the answer that counts of each reply. A figure adds `ended_at IS NOT NULL`. The same test names the few
  modules that read the tables themselves; those that need every question, whatever became of it, take
  `storage.health.QUESTIONS`.
- `db.savepoint(con)` runs a block whose writes are rolled back alone if it raises (used for per-item guards). It raises
  `db.TransactionLost` instead when the whole transaction is gone (a dropped connection).
  `db.pipeline(con)` batches many writes into few round trips on Postgres.
- **No transaction is open while the code waits** on anything outside the database: a provider, a page, an LLM, a pool
  of calls, a pause. On Postgres any `SELECT` opens one, and it keeps its locks until the next commit: a slow provider
  would then hold up every process that needs one of those tables, the dashboard included. So a function commits what it
  has read or written just before it waits. Not autocommit: the rollbacks that undo a failed item or a dry run need the
  transaction. The tests enforce it ([testing.md](testing.md#no-transaction-while-waiting)); no
  `idle_in_transaction_session_timeout` does in production, since it could cut a tick between a submit and storing the
  paid job's id.
- **The schema has a version,** `db.SCHEMA_VERSION`, which the database keeps in `schema_version`. On its first connect
  a process compares the two (`db.ensure_schema()`):
  - the same: it only reads, and takes no lock on another table;
  - lower or none: it applies the whole file, then writes the version. On Postgres in one transaction, one process at a
    time (an advisory lock), waiting at most `LOCK_TIMEOUT_S` for each lock, since every other query on a table queues
    behind it meanwhile (it keeps the locks it has while it waits for the next, so a query can wait several times that);
    after `LOCK_TRIES` tries it raises `SchemaBusy` with nothing changed
    ([deployment.md](deployment.md#upgrading-the-schema)). On SQLite in steps, each safe to run again;
  - higher (an older version of the code, after a newer one): it leaves the database alone and prints a line.
- **After any change to `schema.sql` or `schema_pg.sql`,** raise `SCHEMA_VERSION`, or a database that has the current
  one never gets it. `tests/test_schema.py` pins the version next to a hash of both files, and checks that the two
  define the same. Both files and [database.md](database.md) change together, and applying a file again must be
  harmless.
- **A new table** also goes in `db.TABLES`, which `db.copy()` copies (all but `schema_version`: a copy
  has its own), or in `db.PRIVATE` when it is about who may
  sign in: no export or copy holds a row of those, and the accounts' role is granted them. A change to a private table
  also raises `db.ACCOUNTS_VERSION`, the lowest schema version the web app starts on.
- **No migrations.** Applying the schema adds the tables, views and indexes a database lacks (`CREATE … IF NOT EXISTS`)
  and never changes a table it has. A release that changes one starts from an empty database: an older one is refused
  before anything is written to it, and [its export loaded](deployment.md#upgrading-the-schema). `db.ensure_schema()` knows it by
  the table `responses`, which every earlier release had, not by its version, which may have been deleted to [apply the
  schema again](deployment.md#upgrading-the-schema). So a change to an existing table also makes that check tell the
  table of before apart.
- A view the Postgres schema recreates loses its grants: re-grant it in `schema_pg.sql`
  ([mcp.md](mcp.md#the-database-roles)).
- Values from a DataFrame row are numpy types: cast them (`int()`, `float()`) before passing them as SQL parameters.

## Collection

`collection/replies.py`, CLI `collect.py`; the tick calls the same functions ([deployment.md](deployment.md#the-tick)).
What each state of a reply means: [database.md](database.md#reply).

- **Opening** (`open_collections()`): one collection per provider with a key, with a `queued` reply per prompt × engine
  × location × sample. The provider's earlier collections give up what they still wait for (`close_older()`). The tick
  opens `scheduled` ones, for a slot; `collect.py` a `manual` one, dated now, so on a scheduled day both are made and
  both count. The same provider, kind and time is never opened twice.
- **Sending** (`submit_queued()`): what is `queued` in the provider's latest collection, for the first time or again. A
  question of an older one, queued by hand while the next collection opened, isn't sent: every poll fails such ones
  (`fail_unsent()`).
- **Polling** (`poll_pending()`): every reply under way, whatever its collection, every `POLL_EVERY_S`; the tick for
  `TICK["collect_poll_s"]`, `collect.py` for up to `POLL_TIMEOUT_S` (4 h) or until the next slot. Two limits: polls
  that keep failing (network, 429/5xx) for `config.POLL_ERROR_GRACE_S` (2 h) after it was sent, and
  `config.REPLY_WAIT_S` (24 h) for any reply, also when its provider can't be polled (`expire()`). Past either, the
  attempt has failed.
- **Trying again** needs no command: a failed attempt puts the reply back to `queued` while `attempts <
  config.MAX_ATTEMPTS` and its collection is the provider's latest. `collect.py` sends it again itself, else the next
  tick does; `collect.py --resume` works on what is under way without opening a collection.
- **Adapters** (`collection/oxylabs.py`, `collection/brightdata.py`) give each provider the same shape: `submit(rows) ->
  [(reply_id, request_id, error)]` and `fetch(request_id, rows) -> None` while running, else `[(reply_id, raw reply,
  error)]`. Oxylabs: one job per row, 8 in parallel. Bright Data: one snapshot per engine per `BATCH` prompts.
- **Stored, then read.** `received()` commits the raw reply before anything reads it, so a killed process or a parser
  that fails never loses it or buys it again. `reading.read()` is the one place collection calls extraction and
  analysis: `extract()`, then the light analysis of that answer, in one savepoint. A reply the parser
  can't read (`extraction.Unreadable`) is `unreadable`, and the others go on.
- **An error that isn't the reply's** (a deadlock, a bug after the parser)
  leaves it `received`, with the reason in `error` and nothing of the answer, and the tick ends as an error.
  `read_received()`, at the start of every tick, reads it again, and what a killed process left. The provider's next
  collection is the last try (`read_last()`): what still fails then is `unreadable`, so its collection can end. A reply
  that had been read before keeps its answer. After `db.TransactionLost` nothing is marked: the error ends the process,
  and the next tick reads the reply.
- **Ending** (`end()`): run after every step that can finish a reply; it sets `ended_at` once none is `queued`,
  `pending` or `received`. Figures and LLM analyses take a collection from then on.
- **An unreachable provider** leaves rows `queued`/`pending` without using an attempt. A rejected key or a used-up
  quota: the first submit goes alone, so the others aren't sent; the provider is skipped for the rest of the tick, its
  rows untouched, and `storage/alerts.py` records it (with its reason, "key rejected" or "quota used up") for the
  Pipeline page until a call works. Each tick then sends one request.
- **Giving up on Oxylabs for this tick:** after `GIVE_UP_AFTER` (8) submits in a row refused as unreachable or failing,
  each after its own retries, the rest aren't sent: they stay `queued` without using an attempt, and the next tick sends
  them. An accepted submit starts the count again. So an outage costs a tick a few minutes, whatever the number of rows.
- **Costs:** `storage.spend.charge()` adds each finished attempt's price to `replies.cost`. An adapter's `fetch()`
  returns the raw reply together with an error when the reply was delivered, so paid, but must be collected again; no
  reply means nothing to pay. On the last attempt such a reply is stored and read for what it holds. What is recorded:
  [deployment.md](deployment.md#spending).

## Connectors

- One module per service: auth, endpoints, payloads, retries. They know no database and no pipeline.
- **`retry.py`** retries 429/5xx and network errors with backoff, a POST only when it never connected (a resent job
  could be paid twice); `transient()` says whether an error is worth waiting out; 401/403 raise `KeyRejected`, a
  used-up quota `QuotaExceeded` (its subclass), neither retried.
  Numbers: [providers.md](providers.md#retries).
- Collection polls retry once (the next round polls again). Page scrapes are one attempt (`retries=0`): the
  scraper's route escalation and the sweep do the retrying.
- The per-run Oxylabs allowance for page fetches and "key rejected or quota used up, stop" are pipeline policy, in
  `scraping.fetch.OxylabsRoute`, not in the connector; `tasks/fetch_page.py` records the alert and stops the task.
- `azure_openai.py` is the only LLM client and knows nothing of tasks or jobs. Another LLM vendor needs its own
  connector.
- Every direct request goes through `connectors.web.unsafe()` (see [Page scraper](#page-scraper)).

## Extraction

`extraction/`: `parsers.parse(provider, engine, raw)` returns an `Answer` (`model.py`): the text, the model, and typed
lists of what the reply holds. One module per provider (`parsers/oxylabs.py`, `parsers/brightdata.py`), pure, the only
place that knows the shape of its replies; what belongs to an engine whoever scrapes it is in `parsers/google.py` and
`parsers/chatgpt.py`, helpers in `parsers/common.py`. `extraction.read()` raises `Unreadable` for a reply without the
text it should have: only an AI Overview can have none, when the page's organic results came with the reply. `store.py`
stores an `Answer` and knows no provider.

- **A parser says what it can't tell.** `COVERS` declares, per engine, the objects its replies hold and the date of the
  first reply known to hold them (none: only documented); `Answer.not_told` lists those one reply couldn't tell. A role
  is never guessed: when a reply doesn't settle it, the sources have role NULL and `cited` is in `not_told`.
- **`COVERS` is the truth, the `coverage` table its copy,** for SQL. `store.write_coverage()` makes it equal at the
  start of every process that reads replies or shows figures (the tick, the app, `collect.py`, `redo.py`).
- **Extraction is not analysis.** `store.extract()` writes a new answer: it merges the uses of a page (`url_key`) into
  one row of `sources`, with its `quotes`, adds new pages to `pages` (never deleted or rewritten: the scraper's state
  hangs off it), and writes Google organic results to `organic_results` (SEO, never in `sources`). Products, offers,
  ads, places and search queries go to their own tables, numbered in the reply's order; their URLs add no page. Then
  `replies.answer_id` names it. `analysis/` never writes extracted rows.
- **Google's source redirects** (`google.com/goto`, [providers.md](providers.md#ai-mode)) need a request, which
  extraction never makes. The parsers return them as they are; `extract()` records new ones in `reply_redirects` as
  `pending` and writes no answer: the reply waits as `received`. `collection/redirects.py` `resolve()`, called by the
  tick (up to `TICK["redirects_s"]`) and by `collect.py`, looks them up, newest replies first: a direct GET that reads
  only `Location`, and Oxylabs' page endpoint, in the order `REDIRECTS["proxy"]` gives. One attempt per call,
  `MAX_ATTEMPTS` in all, then `failed`. Once a reply's redirects are all looked up it is read, once, with the pages they
  lead to. When no route can be used, it stops without using an attempt, and they wait for the next call.
- **A redirect not looked up is `given_up`,** and its reply read without that source: at once while
  `REDIRECTS["obey_robots"]` is on, since Google's robots.txt disallows them
  ([configuration.md](configuration.md#proxy-and-robotstxt)), else when the provider's next collection starts. A reply
  that arrives after that start has no such moment to wait for: its redirects are given up as soon as no route can be
  used, and a lookup that fails keeps its `MAX_ATTEMPTS`, one per tick. When every page a reply cites is a redirect
  without a page, `not_told` says that it doesn't tell its cited pages, so it is in no citation figure instead of
  counting as an answer that cites nothing.
- **After changing a parser,** bump its engine's number in that parser module's `VERSION` (for `google.py` and
  `chatgpt.py`: their engines' numbers in every provider's module; for `common.py`, `model.py` and `store.by_page()`:
  `parsers/common.py`'s `VERSION`). `parser_version()` is `c<common>.e<engine>`. New replies are read with it; the
  stored ones stay as they were read until you ask ([llm_analysis.md](llm_analysis.md#asking-for-the-past-again)):
  1. `python src/redo.py extraction --dry-run`: reads again the replies another version read, and the unreadable ones,
     and rolls back, printing how many texts would change, how many sources are added and removed, and how many LLM
     analyses would follow;
  2. `python src/redo.py extraction` writes a new answer for each, which counts from then on; the earlier ones stay and
     count no more. An answer with the same text takes over the LLM outputs of the earlier one; those of a changed text
     wait for an OK. A reply the new parser can't read keeps the answer it had, and the request counts it.
- **Parser bugs are the biggest accuracy risk:** keep fixtures per engine (`tests/fixtures/`) and bump the version with
  every fix.
- **`url_key()`** (`common/urls.py`) must stay stable ([database.md](database.md#tables)). It raises `ValueError` on an
  unreadable URL (bad port, broken IPv6 brackets); the parsers drop such URLs.
- Provider-specific reply quirks are in [providers.md](providers.md); how Google answer text is read in
  [database.md](database.md#google-answer-text-oxylabs).

## Light analysis

`analysis/light.py` (`mentions.py`, `domains.py`, `pages.py`, `text.py`); what it finds, and when, is in
[database.md](database.md#light-analysis).

- **`light.load(con)`** gives the `Setup`: today's rules and configuration, read once for a pass over many records and
  passed to every function. A pass keeps the one it started with.
- **Where it runs:** `light.answers()` from `collection.reading.read()`, `light.page()` after each page fetch,
  `light.text_replaced()` for a stored page that newer rules read as another text, `light.let_go()` for an alias that is a
  page of its own again, and `src/past.py` for a request. The caller commits.
- **Version** (`common/light_rules.py`) = a hash of its `VERSION`, its `MENTIONS` and `config_tables.light_settings()`.
  After changing a rule, bump `VERSION` (`light.py`, `domains.py`, `pages.py`, `text.py`) or `MENTIONS` (`mentions.py`,
  `common/brands.py`): new records are read with the new rule, and past ones keep the old until someone runs `redo.py
  light`. A setting the light analysis reads goes in `light_settings()`.
- **`redo.py light`** changes past figures, and there is no way back but a copy: export the database first
  (`python src/export.py export`). It calls no API.
- **Figures read the records**, never today's kinds or labels: `kind` of the mention tables, `answer_sites`,
  `source_light`, `question_brands`. `tests/test_layout.py` lists the few that ask about today (the filters' choices,
  the configuration pages).
- Pure functions take plain values; only `light.py`, `mentions.py` and `quotes.py` touch the database.
- `analysis` may not import `scraping`: helpers both need (`in_domains()`) live in `common/`.
- **The owner rule exists twice:** in `domains.owner()` and in SQL in the `source_details` view. A test checks they
  agree; change both. `basis.page_sites()` reads it for a page's main address, which answers may cite only
  through an alias; a test holds it to the view too. It is the part that doesn't depend on whose figures "us" are
  (Dashboard, "Perspective").
- A record read again with nothing changed gives the same rows (tested).
- **Brand patterns** are matched on `common.brands.squeeze(text)` (every run of whitespace as one space, offsets
  mapped back), so patterns are written with plain spaces, not `\s+`: Python look-behinds must be fixed-width.
- Labelling domains: [database.md](database.md#domain-types).

## Job queue

`jobqueue.py`, table `jobs`; tasks register themselves from `tasks/`, their rules in `config.TASKS` (documented
there). The module docstring describes the cycle; the rules a task must respect:

- **Jobs are unique per (task, `item_key`, version).** A task's `version(con)` may return several versions (the LLM
  tasks: those of their queued jobs, worked next to each other). Queued jobs the task no longer wants (`wanted=`; by
  default those of another version) are skipped *before* items are listed, and never claimed in between.
- **Sweeps** return the (item key, version) pairs that are due; `enqueue()` adds those without a job, and queues a
  skipped one again. Follow-ups need no hook: each sweep reads what other tasks produced (the LLM tasks: the marks that
  are due, view `mark_states`).
- **A failed job stays failed** until a retry by hand (`storage/retries.py`: the same row, its attempts and its age
  starting over; [llm_analysis.md](llm_analysis.md#what-failed)).
- **Two processes may work the queue at once.** Claims don't overlap, and a batch collected by both counts once:
  `poll()` goes over its jobs with `jobqueue.still_waiting()`.
- **Claims:** `running` + `locked_until` (now + `TICK["lease_s"]`) + an attempt counted; `FOR UPDATE SKIP LOCKED` on
  Postgres. A job left `running` by a tick that died is queued again, after its `backoff_s`, once its lock
  expires (at the start of `work()`).
- **Exceptions:**
  - one of the task's declared `errors`: retried with backoff up to `max_attempts`, then `failed`;
  - `Permanent`: fails at once;
  - `Stop` (configuration problem, e.g. a rejected key): released without using an attempt, the task stops for the
    run;
  - `Defer` (a batch task out of room: Azure's token limit, or Azure unreachable at submit): what was submitted
    stays, the rest of the claim is released without an attempt, the task stops claiming for the run;
  - `Busy` (a sync call still refused for the rate limit after its waits): that job is released without an
    attempt and the pool halves;
  - anything else is a bug: in sync mode that job fails; in batch mode the whole claim is released without an
    attempt; either way the task stops for the run, so a bug can't burn every job's attempts.
- **The end of a run:** a task's `ended(con)` is called at the end of each `work()`, after a `Stop` too, on the main
  thread. The LLM tasks record there what Azure answered to the run's calls (`tasks/llm.py`, `record_access()`).
- **Modes per version:** a task's `modes(con)` gives the versions not on its mode (an LLM analysis with only `sync`
  models); `work()` works the batch versions, then the sync ones through `work_pool()`.
- **The sync pool** (`work_pool()`): the task registers `prepare` (main thread), `call` (a worker thread: never the
  database; it gets the deadline and a thread-safe `note()` to count events) and `finish` (main thread). Only the
  main thread touches the connection (tested with a connection that asserts its thread). It commits before it waits for
  a call, and rolls back before an error makes it wait for the ones in flight.
- **Batch tasks guard each item:** `jobqueue.item_failed(con, job, stage, e)` inside a `db.savepoint()` fails only
  that job (`<stage>: …`). A declared error in a poll leaves that batch waiting. LLM batches also commit
  request-build failures at once, and a reply that fails to store keeps its token usage on the job.

## Page scraper

Task `fetch_page` (`tasks/fetch_page.py`), fetching and extraction in `scraping/`, the direct route in
`connectors/web.py`, settings in `config.SCRAPER`, CLI `scraper.py`.

- **The scrape list:** pages with role `cited` (not only `listed`) in answers that count, of collections on or after
  `SCRAPER["since"]`, not aliases (an alias's citations count for the page it points to). A new kind of page to fetch is
  its own explicit rule there. One job per page and due date (`<page id>:<next_fetch>`, `<page id>:new` without one, or
  `<page id>:again:<last_fetched>`, next), ordered round-robin by domain (`scatter()`).
- **Fetched again for a new citation** ([configuration.md](configuration.md#fetching-again)): `light.awaited()` says
  which pages are due, and nothing is stored about it. The page has a text, its `checked_at` is old enough, and an
  answer that counts, of a collection started after the page was last tried, cites it with a citation that has no text
  yet. When the fetch is one made due by hand, its retries are waited for too. So a changed setting, or an answer that
  no longer counts, ends it by itself.
  - **The citation waits:** `light._citations()`, which every pass goes through, gives it no text while its page is
    awaited, so no LLM is asked about the old one for it. Not the citations that only a request about the past brought:
    they take the text there is, and make no page due.
  - **What comes of it:** `store(again=True)`. The same text moves `checked_at`; another is a new row, or the row the
    page had with it before; `gone` changes the status; anything else (failed, blocked, skipped) only leaves its reason
    in `last_error`, isn't retried and isn't under Failed work. Whatever it was, the page has been tried
    (`last_fetched`), so its citations take the text there is, as new ones of it.
  - **An answer read again** isn't a new citation: it keeps the text an earlier reading of the reply read that page with,
    whichever of the page's addresses each of them found (`light._before()`).
  - **Every wait ends:** `settle()`, at each sweep, gives the text to the citations without one whose page isn't awaited
    (any more), and takes a job that crashed out of its attempts for a try. A page that raises there is left for the
    next sweep and the others go on; while one is left (`unsettled()`), each tick ends as an error naming `fetch_page`.
    `submit()` asks once more before it fetches.
  - A gone page that is still cited is tried again like any other.
- **Fetched again by hand:** `refetch()` (`scraper.py --refetch-page <id or url>`) makes a page due. A failure then is a
  failure like that of a new page: its status, and its retries. `scraper.py --versions <page>` prints a page's versions
  and how each differs from the previous.
- **An alias refetched by hand** asks for its own address, not its target's: `leave_target()` makes it a page of its own
  again (with the text it had itself, if any), and the fetch decides: an alias again if it still leads there, `gone`, or
  a page with its own text. One that no answer cites stays an alias, since it isn't on the scrape list. An address of a
  video or thread refetches the page that holds the text.
- **Per page:** its site's method, if one reads it ([below](#site-methods)). Otherwise: skip rules (social hosts in
  `skip_hosts`, PDFs and other files, `skipped:*`) → SSRF check → robots.txt → routes.
- **Routes** escalate `direct` → `oxylabs` → `oxylabs_js` (`SCRAPER["proxy"]`: `never` keeps only `direct`, `first` puts
  it last). The site's own status decides on each of them, before anything of the page is read, so an error page is
  never stored nor makes an alias: 401/403/429 or a challenge page is blocked, any other error failed → the next route;
  404/410 → `gone`. An Oxylabs reply that names no status is judged by its text, and `http_status` stays NULL. Thin text
  (under `min_words`) → straight to `oxylabs_js`, the thin result kept as a fallback if no route does better; a 404/410
  there is `gone` all the same. A domain where direct was blocked twice starts at the route that worked
  (`domains.route`); `SCRAPER["domain_routes"]` presets some, and an instance adds its own.
- **Routes that can't be used** (no Oxylabs key, `--direct-only`, `proxy: never`, a `max_oxylabs_per_run` of 0) aren't
  in the list (`routes()`), and a site that would start at one starts at the first there is: every page has a route.
- **Put off:** Oxylabs routes run within the run's allowance (`max_oxylabs_per_run`). When it is used up before a route
  a page still needed, the page is *deferred*, also after a refused direct request: it keeps its status (NULL if it was
  never fetched), uses no attempt and is due for the next run. A thin text already in hand is stored instead. A page
  that had a whole run's allowance to itself isn't put off, since no later run has more for it. When Oxylabs refuses the
  account, the pages it refused or kept from a route give their jobs back, unless another route reads them. A page
  fetched again for a new citation that is put off keeps its job, for the next run (`jobqueue.put_off()`).
- **Given up:** once Oxylabs has refused us for 7 days (`alerts.GIVE_UP_AFTER`), a page that it refuses and whose job is
  7 days old is `failed` with the reason ("Oxylabs has refused us since …"), until someone has it tried again under
  Failed work. One fetched again for a new citation keeps its text and status, and its citations take that text. A pause
  of the pipeline starts the 7 days over, and a page put off for our own allowance is never given up.
- **Challenge pages** count as blocked: on an error status, a challenge pattern anywhere in the page's start; on a 200,
  only in its `<title>` (real pages mention captchas).
- **Retries:** a failed or blocked page is retried by the sweep after 1, 3, 7 days (`retry_after_days`), then given up.
  A failed name lookup is such a failure, on the page's address or on a redirect's, and no other route is asked for it.
  The Pipeline page lists those given up and makes them due for one more fetch. Fetch errors are stored on the page and
  never raise. Queue retries (`max_attempts` 2) are only for crashes.
- **Direct route limits:** 15 s timeout, ≤5 redirects followed by hand, 4 tries (network errors, 5xx, 429/503 with
  `Retry-After` up to 60 s, longer gives up), 5 MB (`skipped:too_large`), browser-like headers from a small pool of user
  agents, at least 1.5 s between requests to one host (slot reserved under a lock), 5 workers, 40 pages per claim.
- **SSRF guard** (`web.unsafe()`): the URLs come from AI answers and the cron service shares a private network with
  Postgres. http/https only, ports 80/443, no credentials, no `localhost`/`*.internal`/`*.local`, and no loopback,
  private, link-local, CGNAT, multicast or ULA address: `unsafe`, so the page is `skipped:unsafe`, for good. A name that
  can't be looked up is `unresolved`, a failure to retry. Checked on every redirect hop and on every route (so all
  routes refuse the same URLs); the connection goes to the checked IP (SNI and certificate checked against the host).
  Keep it that way.
- **robots.txt** is obeyed on every route unless `SCRAPER["obey_robots"]` is off: `*` rules, cached per host. A
  disallowed page is `skipped:robots` and never goes through Oxylabs either (so Reddit is skipped, unless its site
  method is on).
- **Aliases:** a redirect, or a `rel=canonical` on the same domain, makes the page an alias of the target page (created
  if new), which gets the content. A canonical that switches the path's language segment (`/en/` → `/it/`) or points to
  another domain is ignored. If the target is an alias itself, the page it points to is taken; the aliases of a page
  that becomes one follow it.
- **Extraction** (`scraping/extract.py`): trafilatura's main text as Markdown (tables kept), run in recall mode and in
  its default mode, the longer kept (recall mode alone can settle on one block, such as a customer review on a shop's
  product page, and miss the copy default mode finds), falling back to the page's visible text under `min_words`;
  metadata, structured-data types, outbound links, brand mentions, and `content_hash` of the normalised text (a new
  version only when it changes).
- **Thin pages:** fetched, but under `min_words` words even rendered (a bot or paywall page, a page built in the
  browser): page analyses skip them, and the Pipeline page lists them, most cited first.
- **After changing the extraction,** bump `scraping/extract.py`'s `VERSION` (recorded per text as
  `page_texts.extractor_version`). `python src/redo.py extraction --dry-run` also reads the stored pages of the stale
  versions and rolls back, printing how many changed and are no longer (or now) thin; `python src/redo.py extraction`
  reads them. Until someone asks, stored pages keep the text they have. A page takes about 0.2 s to read again (both
  modes, measured on 200 stored pages, database writes not included), so ~3,000 stored pages take about 10 minutes. One
  that reads the same only gets the newer version's number. Another text becomes a row of its own, with the date and the
  route of the fetch: the old row stays and points to it (`page_texts.replaced_by`), and what was read with the old one
  follows, with today's light analysis (the page, every citation, the quote checks, the confirmed false matches and what
  the LLM analyses want of it, which waits for an OK). Every text keeps its stored page (HTML or JSON), an older one
  too, so each is read again; a text that newer rules read as another one hands it over.
- **No headless browser:** `oxylabs_js` covers JavaScript pages and challenges; Chromium would add ~400 MB to the image.
- **Workers never touch the database** (SQLite connections are per thread): `scraping.fetch.fetch_page()` returns an
  outcome, `store()` writes it in the main thread, then runs the text's light analysis, and the citations' that waited
  for it.
- **Bump `tasks.fetch_page.VERSION` after fixing a fetch bug:** the sweep counts only this version's jobs, so pages
  whose job the bug failed are queued again. A change to what `store()` keeps needs no bump: pages fetched before keep
  NULL in the new field, so rules reading it must accept NULL.

### Site methods

`scraping/sites.py`: a site whose pages the general fetch can't read, or reads badly, has a method of its own. The
settings (`SCRAPER["site_methods"]`) and what they mean: [configuration.md](configuration.md#site-methods); the requests
and replies: [providers.md](providers.md#pages).

- **A method** (`Method`) is the hosts it covers, the id of the video or thread at a URL (`item()`, None for a page it
  can't read), its one clean address, the requests a read takes, how to fetch it, how to read the stored reply, and its
  route: `oxylabs_youtube`, `oxylabs_reddit`. The route is recorded on the page and the version, and says how the stored
  reply is read.
- **`active()` decides which are on** (setting, key, `proxy`, allowance) and `find()` which one reads a URL. The scrape
  list, `--list`, `--retry-skipped` and `fetch_page()` all ask them, so they agree. A page a method reads meets no skip
  rule, robots.txt check, route or SSRF check: only its id leaves, in a request to the provider.
- **One read per video or thread:** its addresses (`&t=`, `youtu.be`, `/shorts/`, a consent wall's `continue`, a
  thread's short address or one of its comments) become aliases of the page with the clean address, created if new.
  `one_read()` groups those of one claim before the fetches; a page whose video was read before becomes an alias without
  a request, the clean address's own job is completed without one unless it was refetched by hand, and one asked for in
  vain earlier in the run shares that outcome. `url_key()` knows nothing of this.
- **Allowance:** a read reserves all its requests or isn't made. Without room for it (or with `--direct-only`) the
  page is put off, like any other.
- **All or nothing:** a video whose metadata came and whose subtitles request failed is `failed` and retried, both
  requests, like any page; what was paid is recorded. A video or thread that no longer exists is `gone`.
- **YouTube's text** is the title, the description, then the transcript: automatic captions misspell names that the
  title and description spell right, so a brand is found there. The uploader's subtitles come before the automatic ones,
  in the spoken language first. A video without subtitles keeps its title and description, often a thin page.
- **Reddit's text** is the title, the post, then the comments in order, each followed by its replies; removed and
  deleted ones are left out, and so are those Reddit only counts (past 500). A crosspost has the original's text.
- **No Reddit user is stored:** `without_users()` blanks the fields that name one, crossposts included, and cuts
  `u/name` and Reddit addresses that name a user (their page, a message to them; also inside another site's URL) out of
  every text, before the reply is stored. A name written without `u/` stays.
- **What is stored** in `page_texts.html_gz` is the reply as JSON: for YouTube both replies of the provider, for
  Reddit the site's own JSON without its users. `fetch_page.read_again()` reads it with the route's method, on or off. A change to
  a method's reading bumps `scraping/extract.py`'s `VERSION`, like any extraction rule.
- **Page analyses** count the citations of such a page's aliases, since answers may never cite the clean address
  ([llm_analysis.md](llm_analysis.md)).
- **Adding a provider for a site,** or a site: a `Method` in `METHODS` and its name in `config.SITE_METHODS`.

## LLM analyses

How analyses are defined and behave is in [llm_analysis.md](llm_analysis.md). The code:

- `llm/` is pure: `definitions.py` (read and validate an analysis folder; version = hash of the parsed YAML + prompt
  + schema), `templates.py`, `checks.py` (schema, quotes), `flatten.py` (a reply as rows, and the kinds of a schema's
  fields), `triggers.py` (trigger and stopper as SQL), `evaluate.py` (test cases: read, check against the schemas,
  build the request as production does, score by field kind, report).
- `tasks/analyse.py`: the tasks `analyse_answer` and `analyse_page` (sweep, request, check, store).
  `tasks/llm.py`: the queue machinery every LLM task shares (requests, sync calls, batch files, reply validation,
  tokens, the enqueued-token limit). `connectors/azure_openai.py`: the client.
- `tasks/evaluate.py` runs the test cases with production's request body, sync call, checks and retry; it only reads the
  database (`llm_analysis.py --eval` writes its results to a folder).
- Request parameters per model family are in `config.LLM_MODELS`: a parameter a model doesn't accept fails every
  request ([providers.md](providers.md#azure-openai)).

## Dashboard

`src/app.py` (password, sidebar filters, `st.navigation`) and `dashboard/`; its figures are in `figures/`, read by the
MCP server too.

- **Pages** are modules in `dashboard/views/`, each with `render(filters)`; `views/home.py` is the landing page.
  Configuration (`views/configuration.py`) reads through `operations/setup.py` and writes only through
  `config_tables` (logged) after `common.editor_form()`.
- **Reads** are in `figures/` and `operations/` (plain pandas, no Streamlit: a test checks). `basis.py` holds `Filters`
  (the window and every filter) and what counts; `metrics.py` every metric; `stats.py` the statistics; `definitions.py` the tooltip and Methodology
  texts (a metric without an entry fails a test); `analyses/<name>/explain.yaml` what an LLM field and its values
  mean (setting `explain.<name>`).
- **Views call queries through `views.common.q()` / `q_compare()` / `q_trend()`:** a fresh connection per call (read
  with `frame()`, not `pd.read_sql_query`), results cached 10 minutes. Never cache a connection: Streamlit reruns on
  other threads.
- **Perspective:** `Filters.perspective` and `basis.with_perspective()` make "us" one brand of ours with its own
  branded prompts. `Filters` are built in two places: the sidebar (`views.common.sidebar_filters()`, options from
  `basis.perspective_options()`) and `figures/inputs.py`, for the MCP server and the web app (`filters()`, and `no_window()`
  where there is no window); both start from the instance's default, `config_tables.default_perspective()`. Label "us" with `basis.us(f)`, never `basis.US`.
  LLM figures show only under a perspective the analysis is about (`metrics.analysis_applies()`).
- **One function per rule**, all in `figures/basis.py`. Every reader asks it, the detail views too (they take `f`):

  | Question | Function | Rule |
  |---|---|---|
  | Is this brand us? | `is_ours(f, brand, kind)` | As one: any brand of kind `own` or `own_property`. Under a brand: that brand only |
  | Whose site is this source? | `site_owner(f, owner, brand)` | The view's `owner`; under a brand, that brand's official sites are `ours` whatever its kind was then, and an `ours` site of another of our brands is `our_other_brands` |
  | Which linked domains are our sites? (a page's links; the sites of an answer, organic results included, are as recorded: `with_owner()`) | `our_sites(con, f, domains)` | Those whose type has the role `official` and whose brand is us, by today's labels, the most specific one |
  | Did this answer's question name us? | `branded_sql(f)` | Its `question_brands`, as recorded: as one, a brand of kind `own` or `own_property`; under a brand, that brand |
  | Does this prompt name us today? (prompts shown without an answer) | `config_tables.prompts_naming()` | Today's patterns on the prompt's text |
  | Which of these page texts name us? | `versions_naming_us(con, f, text_ids)` | Mentions of a brand that is us |
  | What was a page's site and type? | `page_sites(con, f, roles)` | As recorded with the latest answer of the window that cites it |
  | Was the window read with one version of the light analysis? | `light_versions(con, f)` | How many versions its answers, their citations and the texts these were read with have: with more than one, every figure page says so in one line |
  | What is a share of answers citing something out of? | `answers_citing(con, f, roles)` | The base set's answers with at least one source in these roles |
- **Pages and domains:** a page counts once, under its main address (`COALESCE(alias_of, id)`); a domain counts as
  cited, its subdomains apart. An action about a page takes its site from the main address too (`page_sites()`); a
  reseller, and whether answers cite our sites, go by the address cited, as the citation figures do.
- **Filters** are all in `Filters`, and `basis.base_sql()` turns them into SQL conditions, so every function that starts from it
  follows them: none takes a filter as an argument of its own. `branded` is 0 by default (the prompts that don't name
  us); `replace(f, branded=1)` reads the others, `basis.every_prompt(f)` both, for lists and counts only.
- **Any figure by any field** ([llm_analysis.md](llm_analysis.md#asking-for-a-field)): `ask.figures()` checks the question,
  computes and writes the notes; `fields.py` reads the schemas (names, kinds, which versions could have given a value,
  filters as SQL); `splits.py` puts answers and cited pages in groups. A question that can't be answered raises
  `fields.CannotAnswer`, whose message goes to the reader.
- **A new metric** is a function `(con, f, by=())` in `metrics.py` with `@metric(key)`, its text in `definitions.METRICS`. It
  splits by anything if it takes its groups from `splits.grouped()`. `unit`: the column it has a row per, and the
  argument naming which (`("site", "sites")`); `every_reply`: it also counts replies without an answer.
- **Comparisons:** `windows.compare()` lists every brand of either window in both. Share of voice and citation share
  have no interval or arrow (`metrics.NO_INTERVAL`).
- **What we changed between the two windows:** `windows.setup_changes(con, f, key, analysis)` gives the numbers,
  `definitions.setup_text()` the sentence, for the Overview page and the MCP server alike.
  - It counts collections, not dates: two on one day are two.
  - A collection counts, from the start of the previous window to the end of the current one, when it has ended and at
    least one answer came back in the metric's base set (for the AI answer rate, also one that says Google showed no AI
    Overview).
  - The base set is the metric's own: the chosen provider, engines and prompt groups; every prompt asked for
    `ai_answer_rate`, the non-branded ones as seen from the chosen brand for the others, and for `headline_rate` only
    those the analysis was on for by the collection's date
    (`config_tables.switched_on_since()`, from the change log). Prompts switched off since count:
    their answers are in the figures.
  - In a collection, a prompt was asked whatever came back; an engine was there if at least one of its answers came
    back, so one that failed for a whole collection is reported and one failed answer isn't.
  - Reported: each prompt or engine in some of the counted collections but not in all. None when there is none, or when
    a window has no counted collection. A collection of a few prompts only (`collect.py --prompts`) counts, so the
    others are reported.
- **Actions:** one function per rule in `figures/actions.py` (`RULES`, with `STEPS`), texts in `definitions.RULES`,
  levers in `config_tables.ACTION_DEFAULTS`: a test checks all four agree. What a rule looks for in an LLM analysis
  comes from the main analysis's report settings and schema, never from a name in the code
  ([llm_analysis.md](llm_analysis.md#what-the-core-reads-in-an-analysis)). `rules_off(con, f)` lists the rules that are
  off and why: nothing declared, a lever of 0, or an analysis that doesn't read pages or isn't about the perspective's
  brand. The Actions and Methodology pages and the MCP server's `get_actions` say it; a new rule that can be off adds
  its reason there.
- **Examples:** `views/examples.py` and `figures/evidence.py` list the items behind a figure; other pages open it preset
  with `common.examples_button()`. Its rates (`metrics.brand_rate()`, `field_rate()`, `citation_rate()`) are those the
  metrics are made of, so a condition that is a metric's gives the same counts.
- **Display gotchas:** a delta leads with its sign (`views.common.delta_text()`): Streamlit colours only a leading `-`.
  Brand colours are fixed per brand (ours first, then the most named competitors), never by rank. Altair bars on a
  categorical axis need `height=alt.Step(n)`: a fixed height is ignored.

## Logs

- The tick and the CLI scripts (`collect`, `scraper`, `llm_analysis`, `redo`) run inside
  `storage.logs.capture(source)`: everything printed goes to stdout and to a `logs` row, saved every 20 s on Postgres
  (a killed tick keeps what it printed) and at the end on SQLite (a second writer would wait for the pipeline's lock).
  The copy uses its own connection and a failure to save never stops the run.
- Every Azure batch is an `llm_batches` row with its request and result lines (gzip).
- The logs zip (`storage/export.py`) writes rows one at a time (a batch's lines can be MBs).

## MCP server

`src/mcp_server.py`, `mcpserver/`; usage and roles in [mcp.md](mcp.md).

- **Tools read through `figures/` and `operations/`,** which the pages use too, and hold only what is about a reply:
  inputs, wording, order. A new metric or analysis field needs nothing here: `get_figures` and `get_data_model` take it
  from `figures/`.
- **What every reply shares is in one place,** `questions/`: `reply.py` (whose view and which window first, rows that go on from
  `next_from`, texts in parts, no reply over 15,000 characters) and `scope.py` (the filters as inputs,
  read by `figures/inputs.py`). An error says what to ask instead: raise `reply.Invalid`, or `fields.CannotAnswer` in
  `figures/`.
- **Adding a tool:** the function in its group, a line in `tools.py`, and in `descriptions.py` its description, its
  permission (`NEEDS`) and whether it can carry web text (`WEB_TEXT`); without one of the last two the server doesn't
  start. The descriptions and the instructions were tested with fresh assistants on real questions: change them with
  such a test. Its calls go in `EVERY_CALL` (`tests/test_mcp.py`).
- **Web text:** a reply with words of an answer or a page, which could speak to the assistant. A tool that only sometimes
  carries some marks the reply (`reply.carries_web_text()`); the call log records it, and `tests/tool_calls.py` fails a
  reply that contradicts the declaration.
- **Nothing stays out of reach unnoticed:** `tests/test_mcp_coverage.py` fails when a table, a setting or a function that
  a page reads with is neither read by a tool nor listed there with its reason.
- **A tool reading a new table** fails `tests/test_mcp.py` (an SQLite authorizer records the tables read) until the
  table is in `mcpserver.GRANTED` (a table only a page reads is added there by hand); then the role's grants are re-run ([mcp.md](mcp.md#the-database-roles)).
- Each call opens `db.connect_readonly()` (no schema step) when one of the few places is free (`storage/readers.py`).
- **A reply has a `link`** (`reply.Link`, from `inputs.address()`) when a page of the web app shows the same.
- `mcp_server.py` never runs in `logs.capture()`: its tools' connection can't write.
- Hosted, it also serves the web app ([Access](#access)): `mcp_server.http_app()` puts the two together, with the
  signing in of assistants. Without accounts, `server.http_app()` serves `/mcp` alone, for the named tokens.
- `mcp` is pinned exactly (v2 API, `MCPServer`, not FastMCP).

## Dashboards on the web

[dashboards.md](dashboards.md) says what they are. `dashboards/` answers them, `web/` draws them.

- **A module is a question of `questions/` saved with its inputs.** It never holds SQL, HTML or code, and its inputs are read
  from the question's own signature: a new filter or metric is there for the modules too, with nothing to add.
- **Adding a kind of module:** a `Kind` in `KINDS` (`dashboards/modules.py`: its question, the inputs it settles or narrows,
  what to do before and after asking), its drawing in `DRAWN` (`web/draw.py`, only when the template needs more than the
  reply), its template `web/templates/modules/<name>.html`, a line in [dashboards.md](dashboards.md#modules). A test fails
  while one has no template.
- **Charts are SVG made on the server** (`web/charts.py`: positions only, in % across and pixels down, so a chart fills its
  place without growing its text; the template writes the SVG), as pages take no script; colours are classes of
  `style.css`, `s1` to `s6`, in a fixed order.
- **What a change of the configuration breaks** is found by one function, `figures.saved.affected()`, for Configuration, `get_config`
  and `configuration.py`. It takes the change as rows of a comparison (`config_exchange.Row`), so a preview of any other edit can
  ask it too. It reads modules by the names of the inputs: a new input that names something of the configuration is added there.
- **A dashboard's form** is checked in `storage/dashboards.py`, which a start uses; its modules', one layer up, in `dashboards/boards.py`,
  which `configuration.py` and `check_config.py` pass down.
- **Starters** (`dashboards/starters/*.yaml`) are written by the start that creates the table, never again. A test answers
  each, on both databases.

## Web pages

The pages of the web app that show the data: `web/dashboards.py`, `about.py`, `prompts.py`, `answers.py`, `pages.py`, `configuration.py`,
their templates and `static/style.css`.

- **They read what the tools read,** through the same functions of `figures/` and `operations/`, on the same kind of
  connection and out of the same few places (`web/reading.py`, `storage/readers.py`). A page's function gives its template
  a dict; `reading.show()` adds the line above every page: the latest collection, one under way, the engines that lost
  their sources, work that failed for good.
- **What is asked is in the address,** under the names of the tools' inputs: `/answers?brand=…&engines=…&weeks=8`, a list
  as its name repeated. `web/address.py` reads it, `figures/inputs.py` turns it into `Filters` or says what is wrong with
  it, and `asked.link()` makes the next address. So a filter form is a plain form sent with GET.
- **Adding a page:** its line in `web.app.ROUTES`, and its line in `SAME` (`tests/test_web_reading.py`), which holds it to
  the tool that says the same. Without the second a test fails.
- **Configuration** shows what `operations/sections.py` (a section's values, and what needs attention) and
  `operations/health.py` (the views of Health) return, as `get_config` and `get_health` do: a new value or table there
  appears in both, in the generic tables of `_configuration.html`. Only the run logs have no tool, on purpose.
- **No script.** The content policy forbids scripts, inline style and anything from another site: folding is `<details>`,
  sorting a link.
- **Words from outside** (answers, pages, titles, what an analysis quotes) are escaped by the templates. Only an answer's
  text is formatted, by `web/text.py`: HTML in it is shown as text, images aren't loaded, only `http` and `https` addresses
  become links.
- **"Won" and "lost"** on Prompts are `stats.change()`'s verdict and nothing looser: a prompt with fewer than 30 answers in
  either window only shows both counts.

## Documentation

- Docs live at the top level of `docs/`, one doc per topic, current state only; the README says what the project is
  and how to run it, then points there.
- Update the doc in the same change as the code or behaviour it describes.
- Code comments point to a doc section (e.g. `database.md, "Source types"`), never to task documents.
- An instance documents its own choices (its prompts, analyses, domain labels) next to its configuration folder,
  not here.
