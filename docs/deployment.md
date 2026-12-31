# Deployment

A deployment is three services built from one image plus a Postgres database. Nothing has to stay on: the settings app
and the MCP server can sleep when idle, and the work is done by a cron service that starts, works and exits (the
**tick**). This doc covers the image and how an instance builds on it, releasing, the services and their variables, the
tick, spending, what to check after a deploy, logs and backups, and the known limits, with Railway as the worked example
(any platform that runs a container, a cron container and Postgres will do). How the code is organised:
[development.md](development.md); the providers' APIs: [providers.md](providers.md).

## The image

The repository's `Dockerfile` builds the code and its pinned dependencies, with an **empty** configuration folder
(`/app/config`, [configuration.md](configuration.md)): started as it is, an instance has empty tables, set up in the
settings app's Configuration page. The image runs as uid 1000; its default command is the settings app (`src/start.sh`:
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
settings app's, and the tick service's from its heartbeat, with a warning when the two services run different versions), in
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

**When the MCP server or its web app reads more tables** (`mcpserver.GRANTED` changed since the instance's release), its service comes
last: first the services that apply the schema, then the SQL of the read-only role again, and of the editors' where there is one
([mcp.md](mcp.md#the-database-roles)), then the MCP service, which doesn't start while a grant is missing.

### Upgrading the schema

The first process of a new release to connect applies its schema, if it is newer than the database's
([development.md](development.md#database-code)); that includes a script run from a checkout. It needs each table to
itself for a moment, so on Postgres:

1. Pause the pipeline on the Pipeline page and let the running tick end.
2. Deploy every service, the ticker included, so none keeps running the older code.
3. Start the pipeline again. A changed parser or light analysis moves no past figure: what is stored is read
   again only by hand ([development.md](development.md#extraction), [Light analysis](development.md#light-analysis)).

- **`SchemaBusy`:** a process that finds a table held by another session waits up to 3 s for that lock, then lets go of
  all it has, pauses and tries again, 10 times in all (about a minute, or more), then stops with this error and nothing
  changed. The 3 s are for each lock, and it keeps the ones it has while it waits for the next: a query on one of those
  tables can wait several times 3 s in one try (about 12 s at worst). Usually a tick is still running, or another
  process is applying the schema: when it has ended, start the process again (reload the settings app; the cron tries
  again by itself). To see who holds a table:
  `SELECT pid, state, xact_start, left(query, 80) FROM pg_stat_activity WHERE xact_start IS NOT NULL ORDER BY xact_start;`
- **A release that changes a table starts from an empty database:** nothing migrates one. A process that finds a
  database an earlier release made stops before it writes anything and says the way out: export it with the release that
  made it, then load that into an empty database. The release's notes say so and how. An export of release 0.11 is
  loaded by release v0.12.0 (`scripts/load_export.py`; the steps are in that release's `docs/deployment.md`), whose
  tables this one uses.
- **Going back to an earlier release:** its code leaves a database with a newer schema as it is and says so in its
  output; whether it can work with that schema, the release's notes say. When it can't, going back is starting the old
  release on the database it had: so keep that one, or a backup of it ([Logs and backups](#logs-and-backups)), until the
  new release has proved itself.
- **Applying it again:** a database with the current version isn't checked, so a view or an index dropped or replaced
  by other code stays so. `DELETE FROM schema_version;` makes the next process that starts apply the whole schema, on
  SQLite and on Postgres; tables that are already in the current shape keep their rows.

## Services

| Service | Runs | Settings (Railway) |
|---|---|---|
| settings app | the image's default command (`src/start.sh`: Streamlit on :8501), on a public domain | Serverless (sleeps after ~10 min without outbound traffic); Custom Start Command left empty so `start.sh` runs |
| ticker | `python src/tick.py` | cron every 15 minutes |
| MCP server (optional), with the web app ([accounts.md](accounts.md)) once it has accounts | `python src/mcp_server.py --http` ([mcp.md](mcp.md)) | Serverless; health check `/health` |
| Postgres | the database | always on |

- **Build and deploy.** The three app services build the same image (from the instance's repository, or the released
  image directly). On Railway, deploys can be started by hand, service by service (the service › Deployments: deploy
  the latest commit, or redeploy); a changed variable needs a redeploy of its service.
- **Why Postgres and a separate cron.** A Serverless service stops when it sleeps, so nothing that must run on time
  can live in the settings app; a volume usually attaches to one service only, so a SQLite file couldn't be shared by the
  settings app and the tick; and Postgres lets the queue claim jobs safely (`FOR UPDATE SKIP LOCKED`). With
  `DATABASE_URL` set, the database, the tick lock (a Postgres advisory lock) and the logs (table `logs`) are all in
  Postgres: no service needs a volume.
- **The settings app derives nothing** on start (it wakes often, and would race a running tick): it only reads in
  the configuration that the database lacks ([configuration.md](configuration.md#files-and-database)). What is asked again of the past is the tick's work ([The tick](#the-tick)).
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
2. The settings app and the ticker from the instance's image, with the settings above and their variables
   ([Variables](#variables)); their `DATABASE_URL` is that Postgres's private URL.
3. Deploy them. The first start creates the schema and reads the configuration folder's files into the empty
   database; the ticker's first run records a heartbeat and exits (the pipeline is off).
4. Optionally, the MCP server: create its read-only roles on the database (they grant tables that must exist:
   [mcp.md](mcp.md#the-database-roles)), set its variables, then deploy it.
5. Optionally, accounts and the web app ([accounts.md](accounts.md)): run the SQL of
   `python src/mcp_server.py --role-sql accounts` with the admin URL, set `accounts_database_url` on the MCP service and
   redeploy it, then make the first admin with `src/people.py`, from a checkout of the deployed version. For the button
   "Sign in with Google", create the instance's Google client and set its two variables
   ([accounts.md](accounts.md#google)). Assistants sign in at the same address and need no setting
   ([mcp.md](mcp.md#signing-in)): `mcp_public_host` must be the one people use.
6. Optionally, changing the dashboards from an assistant: run the SQL of `python src/mcp_server.py --role-sql editor`, set
   `editor_database_url` on the MCP service and redeploy it.
7. On the settings app's Pipeline page, check the checks pass and start the pipeline ([The tick](#the-tick)).

**Locally**, `docker compose up -d --build` runs the image as three containers: the web app (`http://127.0.0.1:8000`, the
address of `mcp_public_host` and no other), the settings app (`http://localhost:8501`) and a tick every 15
minutes (`docker-compose.yml`), on Postgres if `.env` sets `DATABASE_URL`, otherwise on SQLite in `./data`, shared by
all. The first person who may sign in to the web app: `docker compose exec settings python src/people.py add-admin USERNAME`.
On Postgres the web app needs its database roles ([mcp.md](mcp.md#the-database-roles)). It is the single-instance setup: the checkout's `.env`, `./config` and `./data`. It is for trying the image (the build, `start.sh`, the apps) before a deploy. On SQLite the tick stays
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
| settings app | `DATABASE_URL` | `app_password`, `admin_password`, `GEO_CONFIG_DIR` |
| ticker | `DATABASE_URL`; the key of at least one collecting provider: `oxylab_key`, `brightdata_key`; with an LLM analysis switched on, `AZURE_OPENAI_ENDPOINT` and `AZURE_API_KEY` | `GEO_CONFIG_DIR` |
| MCP server | `mcp_database_url` (a read-only role), `mcp_public_host`, `PORT`; `mcp_tokens`, `accounts_database_url` or both ([mcp.md](mcp.md#running-the-service-admin)) | `google_client_id` and `google_client_secret`, both or neither ([accounts.md](accounts.md#google)); `dashboard_url`: the settings app's address, with `https://`, for the web app's links to it; `editor_database_url`: changes from an assistant ([mcp.md](mcp.md#the-database-roles)) |

- **Passwords.** Without `app_password` the settings app is open to anyone with its address. Without `admin_password`
  anyone with the app password can edit the configuration and start or pause the pipeline.
- **Keys live only on the ticker.** The settings app never calls a provider: the Pipeline page learns which keys the tick
  sees from its heartbeat.
- **Collecting providers.** A ticker collects with every provider whose key it has, every run: with both keys each prompt
  is asked, and paid for, twice. The Pipeline page says which ("Collects with: …"). Oxylabs' key also serves the page
  fetches and lookups that a direct request can't make.
- **The MCP service** gets no provider, Azure or admin keys, and reads the database through a read-only role, never the
  admin URL ([mcp.md](mcp.md)). With `accounts_database_url` it has a second one, which writes the accounts and adds to
  the change log; with `editor_database_url` a third, for what editors change from an assistant. It never applies the schema: after a release that changes the account tables, it starts once the
  settings app or the ticker has and, when a table is new, once the SQL of `--role-sql accounts` was run again
  ([mcp.md](mcp.md#the-database-roles)). It must be reachable from the internet for assistants that run elsewhere, such
  as Claude on the web.
- **One ticker per set of keys.** Only one tick service (or `docker compose` tick) may run against a given set of
  provider keys, or the spend doubles: two ticks on two databases don't see each other's jobs.

## The tick

`src/tick.py` makes one pass, then exits. The platform starts it every 15 minutes; Railway skips a scheduled run while
the last one is still going, so a long tick delays the next instead of overlapping it.

**Start and pause.** The pipeline is off until started on the settings app's **Pipeline** page (setting `scheduler`).
Start is allowed once the required checks pass (`operations/status.py`, `checks()`): the settings app reaches the
database, it is Postgres, there are brands and active prompts, a tick heartbeat came in the last 2 hours from a service
on the same database, and that service has the key of at least one collecting provider and, if an LLM analysis is
switched on for an active prompt, the Azure settings. The other checks only warn: no domain is labelled (no site counts
as ours or a competitor's), no LLM analysis is loaded and switched on for a prompt (an instance may run without one:
collection and the text-search figures only), Azure has no monthly
limit or a model in use has no price ([Spending](#spending)), a provider rejected its key or used up its quota, an
engine's latest collection lost its sources or can't be read (source health, below). So the pipeline can't be started on
SQLite (a local database): a local tick runs only with `tick.py --force`.

**Every tick** first records a heartbeat (`scheduler_state` row `tick_heartbeat`: time, core version, commit, service,
database, which keys it sees as yes/no, never their values, and whether the pipeline is on). While paused it then does
step 1 below, queues nothing and exits, unless there is work that calls no API and spends
nothing: the pages' keys after a deploy changed their rules (step 6), rows without a cost ([Spending](#spending)), and
the `extraction` and `light` requests about the past (step 7). `tick.py --force` runs a full tick while paused (and
spends money); `tick.py --dry-run` shows what is due and what would be queued: like any start it creates the schema and
reads in the configuration that the database lacks, but it calls no API and writes nothing else.

**A running tick**, in order:

1. **Reads in the configuration that the database lacks** from the configuration folder, a new analysis for example
   ([configuration.md](configuration.md#files-and-database)). It comes first, since an answer is marked for the versions
   current when it is read.
2. **Reads** the replies that are stored and not read yet, because the last tick was killed or met an error. While such
   an error lasts (a deadlock, not a reply the parser can't read), each tick ends as an error naming "reading replies"
   ([development.md](development.md#collection)).
3. **Opens a collection** for every provider with a key whose slot is due (below). From then on the provider's
   earlier one sends nothing more ([database.md](database.md#reply)).
4. **Sends** what is queued, for the first time or again, **polls** every reply under way for up to
   `TICK["collect_poll_s"]`, and stores and reads those that are ready; later ticks get the rest.
5. **Looks up Google's source redirects** for up to `TICK["redirects_s"]` (180 s), and reads each reply once its own are
   done ([development.md](development.md#extraction)); later ticks do the rest. Off by default: `redirects.obey_robots`
   ([configuration.md](configuration.md#proxy-and-robotstxt)). When no route can be used they wait: those of a
   collection until the next one opens, those of a request about the past for 7 days
   ([requests](database.md#requests)). Then every collection with nothing left to wait for ends,
   and only then is it in the figures. The summary names each engine whose latest ended collection lost its sources or
   can't be read (source health, under Alerts).
6. **Makes the pages' keys again** when a deploy changed their rules (`urls.VERSION`, in `scheduler_state` row `urls`;
   [database.md](database.md#tables)). Nothing else of the past is touched without a request.
7. **Works on what was asked again of the past** ([requests](llm_analysis.md#asking-for-the-past-again)) for up to
   `TICK["requests_s"]` (180 s), and never into the 10 minutes before the next slot; the next tick goes on where it
   stopped. One request at a time, oldest first; one that raises, or a record of it, holds up no other, and the tick ends
   as an error.
8. **Works the job queue** (`jobqueue.py`): each task queues its new items, then queued jobs are run or sent as batches
   until `TICK["time_budget_s"]`. The LLM tasks come first; their sync analyses (a pool of parallel requests) get at
   most `TICK["llm_sync_s"]` (180 s) each, so a sync backlog leaves `fetch_page` its share of the time. Each task runs
   in its own `try`: a crash is rolled back and printed, the next task still runs, and the tick ends as an error naming
   it.
9. **Drains the LLM queue.** While Azure batches are out or sync LLM jobs are queued, it stays (`drain_llm()`), up to
   `TICK["llm_drain_s"]`, in rounds: a round runs the sync jobs until the next batch check is due
   (`TICK["llm_poll_s"]`), then collects the finished batches and sends the next jobs that fit; with only batches out,
   it waits `TICK["llm_poll_s"]` first. A round that moved no job on (none finished, failed, was queued again or sent: a
   wait before the next try, a rate limit, the monthly limit, a configuration stop, Azure out of reach) is followed by a
   wait too, or ends the drain when no batch is out. The drain is longer than the cron interval on purpose: Azure's
   enqueued-token limit lets only about one batch out at a time ([llm_analysis.md](llm_analysis.md#on-the-queue)), so
   without the drain a collection's batches would go out one per tick; and a week of sync analysis at ~500 prompts takes
   one or two drains. The cron's runs are skipped meanwhile, so the drain ends 10 minutes before the next slot.

**The collection slot** (`storage/schedule.py`). The rhythm, `every` and `start`, is a setting of the database
([configuration.md](configuration.md#schedule); weekly by default). Each provider's slot follows from its own
collections, and nothing else is stored:

- It counts from the later of `start` and the time of its last scheduled collection (`due_at`). The slot is the latest
  whole interval after that, not later than now + 10 minutes, and it is due while the provider has no scheduled
  collection for it.
- The collection is dated with the slot, not with the tick that opened it. So the hour holds, a late tick only shortens
  the next interval, and slots missed while paused are skipped, not caught up: one collection opens.
- A provider without a key opens none and keeps its slot due, without holding up the others; given a key, it joins the
  current slot at the next tick. With a rejected key or a used-up quota the collection opens, and its questions wait
  until the key works or the next collection starts.
- With no `start`, a collection is due at once, and the tick that opens it stores its time as `start`, in the same
  transaction.
- A collection by hand (`collect.py`) uses no slot: on a scheduled day both are made, and both count. It holds the ticks'
  lock, so while the pipeline runs it stops polling and looking up redirects 10 minutes before the next slot, and the ticks
  go on with the rest.
- **Several under way.** When replies take longer than the interval, older collections go on receiving what was sent
  while the new one opens; what they hadn't sent is given up ([database.md](database.md#reply)). Each ends by itself.
- A tick still fetching or analysing when a slot comes delays its collection, by about 10 minutes plus the task under
  way.
- A failure stays with the item that caused it; an unreachable provider, a rejected key or a used-up quota leaves the work for a
  later tick ([development.md](development.md#collection), [development.md](development.md#job-queue)).

**One tick at a time.** The tick holds `storage/lock.py` `tick_lock()` (a Postgres advisory lock; a file lock next to
the SQLite file locally); a second tick, or `collect.py` (which takes the same lock), exits at once.

**Records.** Each tick is a row in `logs`: start, end, status, a summary line and its whole output ([Logs and
backups](#logs-and-backups)). The Pipeline page shows the core's version, the checks, the next collection, the
collections, source health per engine, costs, the queue, the thin pages, the requests about the past (each with yes and
no), the failed work (with a button to try it again; all behind the admin password like start and pause), Azure batches
and the logs.

**Alerts.** Above them, the Pipeline page shows an alert per provider whose calls don't work. Red when it refuses the
account (`storage/alerts.py`): "<provider> rejected its key" (HTTP 401/403: fix the key) or "<provider>: quota used up"
(Oxylabs' HTTP 429 `QUOTA_EXCEEDED`, Bright Data's HTTP 402: the plan must renew or be raised;
[providers.md](providers.md#retries)). The provider's work waits untouched, each tick sends one request to try again,
and the first call that works clears the alert; a page that has waited 7 days is given up once Oxylabs has refused us
for as long ([development.md](development.md#page-scraper)). Amber for Azure: "azure can't be reached", since when and
when it was last met: one pass of an LLM task met lost connections, timeouts or HTTP 5xx and not one call that worked.
It clears at the next call that works. Queued work is tried again by itself
([llm_analysis.md](llm_analysis.md#on-the-queue)); work whose tries ran out must be queued again under Failed work, and
with nothing else queued the alert stays until then. Amber too: "azure takes no work", when it refuses a single request
for the deployment's quota while no batch of ours is open. Whatever the reason, LLM work that has waited 7 days is given
up once Azure has refused us for as long, and is then under Failed work
([llm_analysis.md](llm_analysis.md#on-the-queue), "Giving up"). The tick's summary line and the page's checks name them
all.

**Source health.** An engine can keep answering while its answers stop carrying their sources, or can't be read any more
(a provider changes the shape of its reply, a parser no longer finds them): every collection looks healthy, and only
that engine's figures fall. `storage/health.py` judges each ended collection per engine, over the answers whose reply
tells which pages it cites (the others are in no citation figure): the share citing a source and cited sources per
answer, against the median of the same provider and engine's previous collections (up to 4, each with at least 10 such
answers, leaving out those flagged themselves, so a loss that lasts stays flagged, and those not looked up). The state
is the first that holds:

| State | When | Flagged |
|---|---|---|
| unreadable | of at least 10 replies, more than a third can't be read | red |
| not looked up | the settings forbid looking up its Google redirects (`obey_robots`) | no |
| no sources | none of the answers cites a source | red |
| sources fell | either figure is under 0.65 × its median, once 2 earlier collections exist | amber |
| roles unknown | at least one answer doesn't tell which pages it cites: it never happens while the provider keeps the shape of its reply and the redirects are resolved | amber |

Every flagged line says how many answers don't tell; the answer itself, in the web app, says so beside each of its
sources. Fewer than 10 answers aren't judged, nor is an engine that cites in under 20% of its answers.
Redirects that failed count as lost sources. The thresholds are `config.SOURCE_HEALTH`. Nothing is stored: a collection
whose replies are read again by a repaired parser stops being flagged by itself.

**Unusually low.** A loss that is there from the first collection can't show against an engine's own past. So a collection
where under half of an engine's answers cite a source (`low_share`; at least 10 answers) is also marked "unusually low",
from the first one on. It isn't a state, flags nothing and moves no median: the MCP server's `get_overview` and
`get_health` say it, as something to check. It finds a parser that misses the sources, not a partial loss.

Where it shows: a banner per flagged engine on the Pipeline page (naming its Google redirects never looked up or failed,
a usual cause: [configuration.md](configuration.md#proxy-and-robotstxt)), a warning check, the **Source health** table
of the last 8 collections per engine, the tick's summary, the line at the foot of the web app's pages, and the MCP server's `get_overview` and `get_health` ([mcp.md](mcp.md#reading-a-reply)). When
it fires: open a few of the collection's answers for that engine (in the web app), compare with the provider's raw reply, and
check the redirects and the parser ([development.md](development.md#extraction)). After fixing the parser, `python
src/redo.py extraction` reads the stored replies again.

## Spending

Costs are recorded, not managed: nothing stops collection for what it costs. A used-up scraping account makes its work
wait until a new key is set (Alerts, above). Azure alone can have a limit.

**What is recorded**, as each reply arrives, and shown on the Pipeline page per month and per collection
(`storage/spend.py`; page fetches, lookups and LLM work count under the latest collection started by then):

| What | Where | How |
|---|---|---|
| Answers (Oxylabs, Bright Data) | `replies.cost`, `cost_unit` | the engine's price in `provider_prices`, per delivered reply: one that must be collected again counts, a failed job doesn't |
| Page fetches and redirect lookups (Oxylabs) | `jobs.cost` of `fetch_page`, `reply_redirects.cost` | the page prices in `provider_prices` |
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
[Fetching again](configuration.md#fetching-again) (off by default) adds, per collection, up to one page fetch for each
cited page whose text is old enough, and a page analysis for each of these whose text has changed.

**Cost of a weekly collection**, for example 50 prompts × 4 engines, one sample, one analysis:

| | Per collection | Per month |
|---|---|---|
| Oxylabs, answers (200 jobs) | ~$0.29 | ~$1.30 |
| Oxylabs, page fetches (blocked or JavaScript pages only; the direct route is free) | up to ~$0.23 when every page is new or fetched again, less otherwise | ≤ $1 |
| Azure, answer analyses (gpt-4.1-mini batch) | ~370K tokens, ~$0.10 | |
| Azure, page analyses | up to ~1.7M tokens, ~$0.45, when every page is new or has changed | |

Roughly $3–4 a month in all, plus the hosting. Bright Data, when used: 200 credits a collection.

## Deploy checks

After a deploy, check the tick log on the Pipeline page (or the platform's logs): the first tick after a rule
change shows `rebuilt (…)` in its summary. Then, read-only, on `RAILWAY_DB`:

```sql
-- replies: status and error prefix (parse:, unanswered:, submit:)
SELECT status, split_part(error, ':', 1) AS kind, COUNT(*) FROM replies GROUP BY 1, 2 ORDER BY 1, 2;
-- queue: failed jobs by stage (fetch:, store:, request:, or a refused reply)
SELECT task, split_part(last_error, ':', 1) AS kind, COUNT(*) FROM jobs WHERE status = 'failed' GROUP BY 1, 2;
-- Azure batches gone (their jobs were released)
SELECT batch_id, task, n_jobs, submitted_at FROM llm_batches WHERE status = 'gone';
-- the last slot of each provider
SELECT provider, MAX(due_at) FROM collections WHERE kind = 'scheduled' GROUP BY provider;
-- rejected keys, the heartbeat, the version of the pages' keys
SELECT task, last_started, version FROM scheduler_state;
```

The Pipeline page should show "Next collection" one interval after the slot, no rejected key or used-up quota and,
after the first collection with a changed parser, no engine flagged in Source health.

The failure paths for a provider outage, a rejected key, a used-up quota, a page that crashes the fetch and a batch that crashes or
disappears are covered by tests only ([testing.md](testing.md)): check them on a deploy that changes them, and if one
fires in production, read its tick log first.

## Logs and backups

**Logs.** The tick and the CLI scripts copy everything they print into a `logs` row
([development.md](development.md#logs)), shown in the web app's Configuration › Run logs and on the Pipeline page;
deployed, it also goes to the service's log stream. Every Azure batch is an
`llm_batches` row with its request and result lines. The Pipeline page's **Download the logs** is a zip of both
(`logs/runs/`, `batches/`), not the database. It carries no keys (the heartbeat records only which keys a service sees),
so the app password is enough to download it. A few months of weekly collections make about 10 MB zipped. To read it
locally, unzip it anywhere outside `data/`.

**Back up the database.** If it is lost, what can't be rebuilt is lost with it: the raw replies, the fetched page
texts, the LLM results, the configuration and its change log.

- **The platform's backups**, where the plan offers them (on Railway, the Postgres service › Backups, on its Pro
  plan): restoring stages a new volume from the backup, then Postgres redeploys.
- **A CLI export** is a copy off the platform: with `RAILWAY_DB` loaded ([Database URLs](#services)),
  `DATABASE_URL="${RAILWAY_DB:?}" .venv/bin/python src/export.py export <zip>` copies the database table by table into a
  SQLite snapshot plus the logs, without the accounts ([accounts.md](accounts.md#what-is-stored)). It is best effort,
  not a backup: a tick writing during the copy can fail it (a foreign-key error: try again).

**Restore from an export** (database lost):

1. A new, empty Postgres.
2. Take `geo.db` out of the zip, then from a checkout:
   `DATABASE_URL=<new url> python src/export.py to-postgres --from <path>/geo.db` (it refuses a non-empty database).
3. Point `DATABASE_URL` of the settings app and the ticker at it (the private URL if it is on the same platform), recreate
   the MCP and accounts roles ([mcp.md](mcp.md#the-database-roles)), redeploy, and check the Pipeline page. With
   accounts, make the first admin again ([accounts.md](accounts.md#the-first-admin)) and add the people, who connect
   their assistants again.

`export.py restore <zip>` overwrites a local SQLite database instead (the current one archived to `data/archive/`) and
needs an export with today's schema; an older one: [Upgrading the schema](#upgrading-the-schema).

## Known limits

- **One sample a week** by default. Each prompt is asked once per engine per collection, so one answer changing flips
  that prompt; read trends over a window of weeks, with their intervals (what each figure means is under it, in the web app).
- **One country** per instance (default the United States): no figure, filter or trend tells countries apart, so
  `locations` takes one ([configuration.md](configuration.md)).
- **Scale.** Fine at tens of prompts × 4 engines weekly. Growing by orders of magnitude would need:
  - **Cost:** Oxylabs charges about $0.0015 per answer at list price, so cost grows linearly with prompts × engines ×
    samples.
  - **Storage:** raw replies average about 36 KB on json output (ChatGPT ~78 KB, Gemini ~24 KB, AI Overview ~5 KB); the
    markdown the Google engines also request adds to theirs. At thousands of prompts, raw replies belong in object
    storage or are kept for a set time only.
  - **Polling:** one GET per pending job every 15 s (`collection/replies.py`) doesn't scale to thousands of jobs: use
    Oxylabs' callback or delivery to storage.
  - **Bright Data** needs a paid plan beyond its free tier, and its Google dataset (about one search at a time, ~3.5 min
    each) is far too slow for volume.
  - **Azure:** the enqueued-token limit caps how many tokens are analysed an hour
    ([llm_analysis.md](llm_analysis.md#on-the-queue)).
