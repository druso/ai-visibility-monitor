# Deployment

A deployment is three services built from one image plus a Postgres database. Nothing has to stay on: the dashboard
and the MCP server can sleep when idle, and the work is done by a cron service that starts, works and exits (the
**tick**). This doc covers the image and how an instance builds on it, releasing, the services and their variables, the
tick, spending, what to check after a deploy, logs and backups, and the known limits, with Railway as the worked example
(any platform that runs a container, a cron container and Postgres will do). How the code is organised:
[development.md](development.md); the providers' APIs: [providers.md](providers.md).

## The image

The repository's `Dockerfile` builds the code and its pinned dependencies, with an **empty** configuration folder
(`/app/config`, [configuration.md](configuration.md)): started as it is, an instance has empty tables, set up in the
dashboard's Configuration page. The image runs as uid 1000; its default command is the dashboard (`src/start.sh`:
Streamlit on :8501).

**Releases.** Pushing a version tag `vX.Y.Z` runs `.github/workflows/release.yml`, which builds the
image and publishes it to GitHub Container Registry as `ghcr.io/<owner>/<repo>:vX.Y.Z` and `:latest`.
Work is merged into `develop`; `main` holds only released code: a release merges `develop` into `main`, then
tags it. Instances pin a released tag, never a branch. When to release and what to check: [Releasing](#releasing).

**The version it runs.** The release workflow passes the tag to the build (`CORE_VERSION`), and the image keeps it as
`GEO_CORE_VERSION`. An instance's image inherits it: its own `ARG CORE_VERSION` only picks the base image.
`config.core_version()` reads it; without it, in a checkout, it is `git describe --tags --always`, else "unreleased" (an
image built by hand, unless with `--build-arg CORE_VERSION=…`). In a checkout that is the last tag among the commit's
ancestors, so a branch that a release's merge never came back to shows an older one. It shows on the Pipeline page (the
dashboard's, and the tick service's from its heartbeat, with a warning when the two services run different versions), in
that page's tick check, in the MCP server's `get_overview` (`core_version`) and in that server's start-up line. A
heartbeat written by a core that didn't record it reads "unknown". The commit shown next to it, "instance commit", is
the one the platform built: the instance repository's, not the core's.

**Version numbers** say what raising the pin asks of an instance: a **patch** (`v0.5.1`) has only fixes, nothing new to
use and nothing to change; a **minor** (`v0.6.0`) has new features, or, below 1.0, something an instance must adapt to,
which the tag's message then names; `v1.0.0` promises stability, and after it only a breaking change raises the major.

**An instance** keeps its configuration folder in its own repository, with a `Dockerfile` that builds on a pinned
release and copies the folder in:

```dockerfile
ARG CORE_VERSION=v0.3.0
FROM ghcr.io/<owner>/ai-visibility-monitor:${CORE_VERSION}
COPY --chown=app:app config/ /app/config/
RUN python src/check_config.py
```

The last line fails the build when the folder has a problem, and lists every one
([configuration.md](configuration.md#checking-the-folder)), so the running deployment stays as it is. A folder that is
mounted instead isn't checked by a build: run the command on it first.

Upgrading the code is raising `CORE_VERSION` (read the release's changes first; when it changes the database's schema:
[Upgrading the schema](#upgrading-the-schema)); the instance's own checks can run
inside that image in its CI. Pin a version rather than `:latest`, so a deploy never changes the code by surprise.
Instead of an image of its own, an instance can also mount its folder at `/app/config` or point `GEO_CONFIG_DIR` at
it. An image that points `GEO_CONFIG_DIR` outside `/app` and runs on SQLite also sets `GEO_DATA_DIR` to a writable
folder: the data folder otherwise follows the configuration folder
([configuration.md](configuration.md#several-instances-on-one-checkout)).

## Releasing

**When.** A release is cut for a production deploy, not for each finished change: work waits on `develop`, where an
instance's branch can already be tested against it ([testing.md](testing.md#an-instances-own-tests)). One release
takes everything that is ready. The exception is a fix for something broken in production, released alone as a patch;
when `develop` holds unreleased work, that fix starts from `main` and is merged back into `develop`.

**In this order** (the script: [testing.md](testing.md#before-and-after-a-release)):

1. `scripts/release_check.py <instance folder>...` on `develop`, with every instance that will take the release. To
   release an earlier commit than its tip, add `--commit REF`.
2. Merge `develop`, or that commit, into `main` and tag it. The tag's message says what is new and what an instance must change, starting
   from the draft the script prints.
3. Once the image is published, raise `CORE_VERSION` in each instance and run
   `scripts/release_check.py --image vX.Y.Z <instance folder>...`.
4. Deploy one instance, the one where a problem matters least, and check its next tick
   ([Deploy checks](#deploy-checks)); then deploy the others.

### Upgrading the schema

The first process of a new release to connect applies its schema, if it is newer than the database's
([development.md](development.md#database-code)); that includes a script run from a checkout. It needs each table to
itself for a moment, so on Postgres:

1. Pause the pipeline on the Pipeline page and let the running tick end.
2. Deploy every service, the ticker included, so none keeps running the older code.
3. Start the pipeline again. After a parser change its first tick reads every stored answer again, which can take several
   minutes; until then the dashboard shows the figures as they were extracted before.

- **`SchemaBusy`:** a process that finds a table held by another session waits up to 3 s for that lock, then lets go of
  all it has, pauses and tries again, 10 times in all (about a minute, or more), then stops with this error and nothing
  changed. The 3 s are for each lock, and it keeps the ones it has while it waits for the next: a query on one of those
  tables can wait several times 3 s in one try (about 12 s at worst). Usually a tick is still running, or another
  process is applying the schema: when it has ended, start the process again (reload the dashboard; the cron tries
  again by itself). To see who holds a table:
  `SELECT pid, state, xact_start, left(query, 80) FROM pg_stat_activity WHERE xact_start IS NOT NULL ORDER BY xact_start;`
- **Going back to an earlier release:** its code leaves a database with a newer schema as it is and says so in its
  output. Whether it can work with that schema depends on the change: the release's notes say. **No release up to
  `v0.7.0` can read schema version 3** (`sources.role`). So take a backup before raising the pin over it ([Logs and
  backups](#logs-and-backups)): going back is restoring that backup with the old release. What an old release does when
  it is started on version 3 without that:
  - `v0.7.0` starts and its queries fail; the database isn't changed.
  - An earlier one, on Postgres, stops at start; the database isn't changed.
  - An earlier one, on SQLite, starts, puts its own `source_details` view back and leaves the version at 3; its queries
    fail, and so do the new release's afterwards (`no such column: s.source_type`). No data is lost: apply the schema
    again (next point) with the new release.
  Schema version 4 only adds to 3 (the table `domain_types`, which `source_details` reads), so a release that works on 3
  works on it.
- **Applying it again:** a database with the current version isn't checked, so a view or an index dropped or replaced
  by other code stays so. `DELETE FROM schema_version;` makes the next process that starts apply the whole schema, on
  SQLite and on Postgres; tables that are already in the current shape keep their rows.

## Services

| Service | Runs | Settings (Railway) |
|---|---|---|
| dashboard | the image's default command (`src/start.sh`: Streamlit on :8501), on a public domain | Serverless (sleeps after ~10 min without outbound traffic); Custom Start Command left empty so `start.sh` runs |
| ticker | `python src/tick.py` | cron every 15 minutes |
| MCP server (optional) | `python src/mcp_server.py --http` ([mcp.md](mcp.md)) | Serverless; health check `/health` |
| Postgres | the database | always on |

- **Build and deploy.** The three app services build the same image (from the instance's repository, or the released
  image directly). On Railway, deploys can be started by hand, service by service (the service › Deployments: deploy
  the latest commit, or redeploy); a changed variable needs a redeploy of its service.
- **Why Postgres and a separate cron.** A Serverless service stops when it sleeps, so nothing that must run on time
  can live in the dashboard; a volume usually attaches to one service only, so a SQLite file couldn't be shared by the
  dashboard and the tick; and Postgres lets the queue claim jobs safely (`FOR UPDATE SKIP LOCKED`). With
  `DATABASE_URL` set, the database, the tick lock (a Postgres advisory lock) and the logs (table `logs`) are all in
  Postgres: no service needs a volume.
- **The dashboard rebuilds nothing** on start (it wakes often, and a rebuild would race a running tick): it only seeds
  empty configuration tables. Re-deriving past data after a code change is the tick's ([The tick](#the-tick)).
- **Waking up.** The first request to a sleeping service takes a few seconds and may get a 502: load the page or
  repeat the call.
- **Database URLs.** The services use the private URL (the platform's internal network) in `DATABASE_URL`. From a
  laptop, the database's public URL (on Railway, its TCP proxy) goes in the instance folder's `.env` (the checkout's
  `.env` for a single instance) as `RAILWAY_DB`, never in the checkout's `.env` shared by several instances: it has
  full admin access, so use it for read-only queries, `export.py` and the setup steps below, and never put it in
  `DATABASE_URL` of a local run that collects or works the queue. It lives in that `.env`, not in the shell: load it
  first with `export RAILWAY_DB=$(grep '^RAILWAY_DB=' <instance folder>/.env | cut -d= -f2-)` and write
  `DATABASE_URL="${RAILWAY_DB:?}"`, which stops if it is unset. A plain `DATABASE_URL=$RAILWAY_DB` with the variable
  unset is empty, which forces SQLite: the command then runs on the local database without a word.
- **Size.** Almost all of the database is compressed raw replies: about 0.12 GB per 3,900 answers.

**First-time setup**, in order:

1. The Postgres service.
2. The dashboard and the ticker from the instance's image, with the settings above and their variables
   ([Variables](#variables)); their `DATABASE_URL` is that Postgres's private URL.
3. Deploy them. The first start creates the schema and seeds the empty configuration tables from the configuration
   folder; the ticker's first run records a heartbeat, loads the analyses' definitions and exits (the pipeline is off).
4. Optionally, the MCP server: create its read-only roles on the database (they grant tables that must exist:
   [mcp.md](mcp.md#the-database-roles)), set its variables, then deploy it.
5. On the dashboard's Pipeline page, check the checks pass and start the pipeline ([The tick](#the-tick)).

**Locally**, `docker compose up -d --build` runs the image as two containers: the dashboard and a tick every 15
minutes (`docker-compose.yml`), on Postgres if `.env` sets `DATABASE_URL`, otherwise on SQLite in `./data`, shared by
both. It is the single-instance setup: the checkout's `.env`, `./config` and `./data`. It is for trying the image (the build, `start.sh`, the dashboard) before a deploy. On SQLite the tick stays
paused: Start needs Postgres ([The tick](#the-tick)), so run a tick with `--force` (it spends money) or point
`DATABASE_URL` at a local Postgres. Create `./data` before the first start (`mkdir -p data`): the image runs as uid
1000, and a folder Docker creates for the mount is root-owned. `docker compose logs -f tick` follows the ticks.

## Variables

Every variable the code reads is in [`.env.example`](../.env.example), which says what each one is for, except
`PORT` (set on the MCP service), `GEO_CORE_VERSION` (set by the image) and the names the platform sets itself (on
Railway, `RAILWAY_*`). Locally they go in the instance folder's `.env`, then the checkout's for what the instance
doesn't set (never committed;
[configuration.md](configuration.md#secrets)); deployed, in each service's variables.

| Service | Needs | Optional |
|---|---|---|
| dashboard | `DATABASE_URL` | `app_password`, `admin_password`, `GEO_CONFIG_DIR` |
| ticker | `DATABASE_URL`; the key of at least one collecting provider: `oxylab_key`, `brightdata_key`; with an LLM analysis switched on, `AZURE_OPENAI_ENDPOINT` and `AZURE_API_KEY` | `GEO_CONFIG_DIR` |
| MCP server | `mcp_database_url` (a read-only role), `mcp_tokens`, `mcp_public_host`, `PORT` ([mcp.md](mcp.md#running-the-service-admin)) | |

- **Passwords.** Without `app_password` the dashboard is open to anyone with its address. Without `admin_password`
  anyone with the app password can edit the configuration and start or pause the pipeline.
- **Keys live only on the ticker.** The dashboard never calls a provider: the Pipeline page learns which keys the tick
  sees from its heartbeat.
- **Collecting providers.** A ticker collects with every provider whose key it has, every run: with both keys each prompt
  is asked, and paid for, twice. The Pipeline page says which ("Collects with: …"). Oxylabs' key also serves the page
  fetches and lookups that a direct request can't make.
- **The MCP service** gets no provider, Azure or admin keys, and reads the database through a read-only role, never
  the admin URL ([mcp.md](mcp.md)).
- **One ticker per set of keys.** Only one tick service (or `docker compose` tick) may run against a given set of
  provider keys, or the spend doubles: two ticks on two databases don't see each other's jobs.

## The tick

`src/tick.py` makes one pass, then exits. The platform starts it every 15 minutes; Railway skips a scheduled run while
the last one is still going, so a long tick delays the next instead of overlapping it.

**Start and pause.** The pipeline is off until started on the dashboard's **Pipeline** page (setting `scheduler`).
Start is allowed once the required checks pass (`dashboard/queries/ops.py`, `checks()`): the dashboard reaches the
database, it is Postgres, there are brands and active prompts, a tick heartbeat came in the last 2 hours from a service
on the same database, and that service has the key of at least one collecting provider and, if an LLM analysis is
switched on for an active prompt, the Azure settings. The other checks only warn: no domain is labelled (no site counts
as ours or a competitor's), no LLM analysis is loaded and switched on for a prompt (an instance may run without one:
collection and the text-search figures only), Azure has no monthly
limit or a model in use has no price ([Spending](#spending)), a provider rejected its key or used up its quota, an
engine's latest run lost its sources (source health, below). So the pipeline can't be started on SQLite (a local database): a local
tick runs only with `tick.py --force`.

**Every tick** first records a heartbeat (`scheduler_state` row `tick_heartbeat`: time, core version, commit, service,
database, which keys it sees as yes/no, never their values, and whether the pipeline is on). While paused it then loads
the analyses' definitions (step 5 below), queues nothing and exits, unless a deploy changed a parser or rule, or rows
lack a cost: then it re-derives past data (below) and fills the costs
([Spending](#spending)), which calls no API. `tick.py --force` runs a full tick while paused (and spends money);
`tick.py --dry-run` shows what is due and what would be queued: like any start it creates the schema and seeds empty
configuration tables, but it calls no API and writes nothing else.

**A running tick**, in order:

1. **Collection.** Starts one when its slot is due (below), for every provider with a key. Otherwise
   re-submits the failed jobs of each provider's latest run that have attempts left (`config.MAX_ATTEMPTS`).
2. **Polls** the pending collection jobs for up to `TICK["collect_poll_s"]` and stores the answers that are ready;
   later ticks fetch the rest. Every run the tick started, retried or polled is then finished (`runs.finish_run()`):
   `partial` while any of its jobs is failed, pending or queued, else `done`, with its count of failed jobs; later
   ticks update it as they poll the rest. The summary then names each engine whose latest finished run lost its
   sources (source health, under Alerts).
3. **Re-derives** past data when a deploy changed the code that derives it (`collection/derived.py`: a hash of every
   extractor version and declared coverage, `light.VERSION` and `mentions.VERSION`, in `scheduler_state` row `rebuild`): re-extracts the
   answers an older parser read, rebuilds brand matches and the light analyses, checks new quotes. Otherwise, when the
   configuration changed in the app (brands, domain labels, active prompts), rebuilds mentions and the light analyses.
   Stored pages that older extraction rules read (`page_versions.extractor_version`) are read again from what is stored
   of them, paused too, for up to `TICK["pages_reextract_s"]` (180 s), committed every 50 pages; later ticks carry on
   ([development.md](development.md#page-scraper)).
4. **Looks up Google's source redirects** for up to `TICK["redirects_s"]` (180 s) and extracts those answers again with
   the pages they lead to ([development.md](development.md#extraction)); later ticks do the rest. Off by default: `redirects.obey_robots`
   ([configuration.md](configuration.md#proxy-and-robotstxt)).
5. **Loads the analysis definitions** from the configuration folder's `analyses/` (a changed one is a new version;
   a line names an analysis in use whose folder is gone or holds an earlier version, and nothing changes for it)
   and queues the backfills asked for in the app or with `--backfill --request`.
6. **Works the job queue** (`jobqueue.py`): each task queues its new items, then queued jobs are run or sent as
   batches until `TICK["time_budget_s"]`. The LLM tasks come first; their sync analyses (a pool of parallel requests)
   get at most `TICK["llm_sync_s"]` (180 s) each, so a sync backlog leaves `fetch_page` its share of the time. Each
   task runs in its own `try`: a crash is rolled back and printed, the next task still runs, and the tick ends as an
   error naming it.
7. **Drains the LLM queue.** While Azure batches are out or sync LLM jobs are queued, it stays (`drain_llm()`), up to
   `TICK["llm_drain_s"]`, in rounds: a round runs the sync jobs until the next batch check is due
   (`TICK["llm_poll_s"]`), then collects the finished batches and sends the next jobs that fit; with only batches
   out, it waits `TICK["llm_poll_s"]` first. A round that moved no job on (none finished, failed, was queued again or
   sent: a wait before the next try, a rate limit, the monthly limit, a configuration stop, Azure out of reach) is
   followed by a wait too, or ends the drain when no batch is out. The drain is longer than the cron interval
   on purpose: Azure's enqueued-token limit lets only about one batch out at a time
   ([llm_analysis.md](llm_analysis.md#on-the-queue)), so without the drain a run's batches would go out one per tick;
   and a week of sync analysis at ~500 prompts takes one or two drains. The cron's runs are skipped meanwhile.

**The collection slot.** The interval is set in the app (Configuration › Schedule, setting `schedule`; default
`config.SCHEDULE`, weekly). The current slot is `scheduler_state` row `collect`.

- A collection is due at slot + interval − 10 minutes (`is_due()`); with no slot yet, at once, and that start becomes
  the slot.
- When one starts, the slot moves forward by whole intervals (`next_slot()`): to the latest slot + k × interval not
  after now + 10 minutes. It never moves to the actual start time, so the weekday and hour hold, a late tick only
  shortens the next interval, and slots missed while paused are skipped, not caught up.
- The slot is used only once a run exists for the day: started now, or run by hand earlier that day (a run by hand on
  the slot day makes the tick start nothing, and leaving the slot due would buy a second run the next day). A
  collection that couldn't start (no key, key rejected, quota used up) leaves the slot due, and the next tick tries
  again.
- A failure stays with the item that caused it; an unreachable provider, a rejected key or a used-up quota leaves the work for a
  later tick ([development.md](development.md#collection), [development.md](development.md#job-queue)).

**One tick at a time.** The tick holds `storage/lock.py` `tick_lock()` (a Postgres advisory lock; a file lock next to
the SQLite file locally); a second tick, or `collect.py` (which takes the same lock), exits at once.

**Records.** Each tick is a row in `ticks` (start, end, a summary line) and its whole output a row in `logs` ([Logs and
backups](#logs-and-backups)). The Pipeline page shows the core's version, the checks, the next collection, runs, source
health per engine, costs, the queue, the thin pages, the failed work (with a retry for each, behind the admin password
like start and pause), Azure batches and the logs.

**Alerts.** Above them, the Pipeline page shows an alert per provider whose calls don't work. Red when it refuses the
account (`storage/alerts.py`): "<provider> rejected its key" (HTTP 401/403: fix the key) or "<provider>: quota used up"
(Oxylabs' HTTP 429 `QUOTA_EXCEEDED`, Bright Data's HTTP 402: the plan must renew or be raised;
[providers.md](providers.md#retries)). The provider's work waits untouched, each tick sends one request to try
again, and the first call that works clears the alert. Amber for Azure: "azure can't be reached", since when and when it
was last met: a run of an LLM task met lost connections, timeouts or HTTP 5xx and not one call that worked. It clears at
the next call that works. Queued work is tried again by itself ([llm_analysis.md](llm_analysis.md#on-the-queue)); work
whose tries ran out must be queued again under Failed work, and with nothing else queued the alert stays until then. The
tick's summary line and the page's checks name them all.

**Source health.** An engine can keep answering while its answers stop carrying their sources (a provider changes the
shape of its reply, a parser no longer finds them): every run looks healthy, and only that engine's citation figures
fall. `storage/health.py` judges each finished run (no job pending or queued) per engine, over its answered prompts: the
share of answers citing a source and cited sources per answer, against the median of the same provider and engine's
previous runs (up to 4, each with at least 10 answers, leaving out runs flagged themselves, so a loss that lasts stays
flagged). An answer whose reply doesn't tell which pages it cites is in no citation figure and isn't counted here
either. It flags **no sources** (none at all, red), **sources fell** (either figure under 0.65 × its median, once 2
earlier runs exist; amber) or, when neither applies, **roles unknown** (at least one such answer: it never happens while
the provider keeps the shape of its reply; amber). Every flagged line says how many of those answers there are; the
answer itself, on the Prompts page, shows its sources under a label of their own. A run with fewer than 10 answers isn't
judged, and an engine that cites in under 20% of its answers isn't either. A run whose engine still has Google redirects
`pending` waits 48 hours from its finish (`runs.finished_at`, else its run date) as **sources pending**: its sources
arrive as the tick looks them up, after the answers, and it stays out of the baselines. After that it is judged with
them missing, since redirects no route resolves stay pending for good (`obey_robots`, Google refusing, no Oxylabs);
failed redirects count as lost sources at once. The thresholds are `config.SOURCE_HEALTH`. Nothing is stored: a run
repaired by re-extraction stops being flagged by itself. Where it shows: a banner per flagged engine on the Pipeline
page (naming its Google redirects never looked up or failed, a usual cause:
[configuration.md](configuration.md#proxy-and-robotstxt)), a warning check, the **Source health** table of the last 8
runs per engine (with redirects pending and failed), the tick's summary, a note on the Overview and Sources pages when a
flagged run falls in the window, and the MCP server's `get_overview` ([mcp.md](mcp.md#using-it-each-person-once)). When
it fires: open a few of the run's answers for that engine (Explorer), compare with the provider's raw reply, and check
the redirects and the parser ([development.md](development.md#extraction)).

## Spending

Costs are recorded, not managed: nothing stops collection for what it costs. A used-up scraping account makes its work
wait until a new key is set (Alerts, above). Azure alone can have a limit.

**What is recorded**, as each reply arrives, and shown on the Pipeline page per month and per collection
(`storage/spend.py`):

| What | Where | How |
|---|---|---|
| Answers (Oxylabs, Bright Data) | `responses.cost`, `cost_unit` | the engine's price in `provider_prices`, per delivered reply: one that must be collected again counts, a failed job doesn't |
| Page fetches and redirect lookups (Oxylabs) | `jobs.cost` of `fetch_page`, `source_redirects.cost` | the page prices in `provider_prices` |
| LLM analyses (Azure) | `jobs.cost` | Azure's token counts × `llm_prices` |

The providers' replies carry no cost, so these are estimates, as good as the prices
([providers.md](providers.md#prices)); the providers' own dashboards are the real bill. Prices are the defaults of
`src/config.py`, overridden in `settings.yaml`. A changed price counts from then on: what has a cost keeps it. Rows
that have none (stored before costs were recorded, or by a deployment that had no price) get today's price at the
next tick, paused or not.

**The Azure limit:** `llm_monthly_limit_usd` in `settings.yaml`, for all LLM analyses together, per calendar month
(UTC). The default is none, and the Pipeline page warns about it. Once it is reached, LLM work waits for the next month
and collection carries on; the work of a batch already sent still counts, so the total can end slightly above. A
deployment without a price in `llm_prices` has no known cost and escapes the limit: the Pipeline page names it.
Cached input tokens are counted in full, so the figure is slightly above the bill.

`SCRAPER["max_oxylabs_per_run"]` caps the page requests of one tick: a guard against a runaway bug, not a budget.

**Cost of a weekly run**, for example 50 prompts × 4 engines, one sample, one analysis:

| | Per run | Per month |
|---|---|---|
| Oxylabs, answers (200 jobs) | ~$0.29 | ~$1.30 |
| Oxylabs, page fetches (blocked or JavaScript pages only; the direct route is free) | up to ~$0.23 when every page is new, less after | ≤ $1 |
| Azure, answer analyses (gpt-4.1-mini batch) | ~370K tokens, ~$0.10 | |
| Azure, page analyses | up to ~1.7M tokens, ~$0.45, when every page is new | |

Roughly $3–4 a month in all, plus the hosting. Bright Data, when used: 200 credits a run.

## Deploy checks

After a deploy, check the tick log on the Pipeline page (or the platform's logs): the first tick after a parser or
rule change shows `rebuilt (…)` in its summary with no `failed`. Then, read-only, on `RAILWAY_DB`:

```sql
-- collection: status and error prefix (parse:, unanswered:, submit:)
SELECT status, split_part(error, ':', 1) AS kind, COUNT(*) FROM responses GROUP BY 1, 2 ORDER BY 1, 2;
-- queue: failed jobs by stage (fetch:, store:, request:, or a refused reply)
SELECT task, split_part(last_error, ':', 1) AS kind, COUNT(*) FROM jobs WHERE status = 'failed' GROUP BY 1, 2;
-- Azure batches gone (their jobs were released)
SELECT batch_id, task, n_jobs, submitted_at FROM llm_batches WHERE status = 'gone';
-- the slot, rejected keys, the heartbeat, the rebuild version
SELECT task, last_started, version FROM scheduler_state;
```

The Pipeline page should show "Next collection" one interval after the slot, no rejected key or used-up quota and,
after a parser change, no engine flagged in Source health.

The failure paths for a provider outage, a rejected key, a used-up quota, a page that crashes the fetch and a batch that crashes or
disappears are covered by tests only ([testing.md](testing.md)): check them on a deploy that changes them, and if one
fires in production, read its tick log first.

## Logs and backups

**Logs.** The tick and the CLI scripts copy everything they print into a `logs` row
([development.md](development.md#logs)); deployed, it also goes to the service's log stream. Every Azure batch is an
`llm_batches` row with its request and result lines. The Pipeline page's **Download the logs** is a zip of both
(`logs/runs/`, `batches/`), not the database. It carries no keys (the heartbeat records only which keys a service
sees), so the app password is enough to download it. A few months of weekly runs make about 10 MB zipped. To read it
locally, unzip it anywhere outside `data/`.

**Back up the database.** If it is lost, what can't be rebuilt is lost with it: the raw replies, the fetched page
versions, the LLM results, the configuration and its change log.

- **The platform's backups**, where the plan offers them (on Railway, the Postgres service › Backups, on its Pro
  plan): restoring stages a new volume from the backup, then Postgres redeploys.
- **A CLI export** is a copy off the platform: with `RAILWAY_DB` loaded ([Database URLs](#services)),
  `DATABASE_URL="${RAILWAY_DB:?}" .venv/bin/python src/export.py export <zip>` copies the database table by table
  into a SQLite snapshot plus the logs. It is best effort, not a backup: a tick writing during the copy can fail it (a
  foreign-key error: try again).

**Restore from an export** (database lost):

1. A new, empty Postgres.
2. Take `geo.db` out of the zip, then from a checkout:
   `DATABASE_URL=<new url> python src/export.py to-postgres --from <path>/geo.db` (it refuses a non-empty database).
3. Point `DATABASE_URL` of the dashboard and the ticker at it (the private URL if it is on the same platform),
   recreate the MCP roles ([mcp.md](mcp.md#the-database-roles)), redeploy, and check the Pipeline page.

`export.py restore <zip>` overwrites a local SQLite database instead (the current one archived to `data/archive/`) and
needs an export with today's schema. `export.py replay` loads an export of any age into an empty database, for testing
new code on old data ([development.md](development.md#replaying-old-data)).

## Known limits

- **One sample a week** by default. Each prompt is asked once per engine per run, so one answer changing flips that
  prompt; read trends over a window of weeks, with their intervals (the dashboard's Methodology page).
- **One country** per instance (default the United States): no figure, filter or trend tells countries apart, so
  `locations` takes one ([configuration.md](configuration.md)).
- **Scale.** Fine at tens of prompts × 4 engines weekly. Growing by orders of magnitude would need:
  - **Cost:** Oxylabs charges about $0.0015 per answer at list price, so cost grows linearly with prompts × engines
    × samples.
  - **Storage:** raw replies average about 36 KB on json output (ChatGPT ~78 KB, Gemini ~24 KB, AI Overview ~5 KB);
    the markdown the Google engines also request adds to theirs. At thousands of prompts, raw replies belong in
    object storage or are kept for a set time only.
  - **Polling:** one GET per pending job every 15 s (`collection/runs.py`) doesn't scale to thousands of jobs: use
    Oxylabs' callback or delivery to storage.
  - **Bright Data** needs a paid plan beyond its free tier, and its Google dataset (about one search at a time,
    ~3.5 min each) is far too slow for volume.
  - **Azure:** the enqueued-token limit caps how many tokens are analysed an hour
    ([llm_analysis.md](llm_analysis.md#on-the-queue)).
