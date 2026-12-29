# Asking an assistant about the data (MCP server)

`geo` is a read-only MCP server that gives an AI assistant, such as Claude Code or Claude on the web, the tracking data:
12 tools on the dashboard's own figures (`src/mcpserver/`, entry `src/mcp_server.py`), so its figures and definitions
are the dashboard's. The assistant can answer "how visible is our brand on Gemini this month, and is that a change?" and
show the answers behind it. It can't change anything: no configuration, no collection, no free SQL.

It runs in two ways: **hosted**, as its own service next to the dashboard (`python src/mcp_server.py --http`), reading
the production database through a read-only database role, where each person signs in with their own account, so nobody
gets code or a database password; and **locally**, over stdio from a checkout, for development.

## Using it (each person, once)

You need an account on the instance: an admin adds you ([accounts.md](accounts.md#people)). `<server>` is the service's
address; its home page shows these steps with the address filled in.

**Claude Code.** In a terminal:

```sh
claude mcp add --transport http --scope user geo https://<server>/mcp
```

Then `claude mcp login geo`, or in Claude Code `/mcp` › `geo` › **Authenticate**. The browser opens: sign in, then
**Allow**. `/mcp` then shows `geo` connected with 12 tools.

**Claude on the web, desktop and phone.** On claude.ai, in the settings, add a custom connector with the address
`https://<server>/mcp`, then **Connect**: sign in, then **Allow**. On a plan for a team, an owner may have to add the
connector first; each person then connects it with their own account.

**ChatGPT** is on the list of assistants that may ask, as a trial: a custom connector with the same address.

If the server sleeps when idle it may need a few seconds to wake up: if the first try fails, try again.

- **Allow only what you started yourself.** An assistant gives itself its name, and anyone can register one as "Claude".
  If the question appears without your having asked for it, choose **Refuse**.
- The assistant can do what your role allows, at any moment: a changed role counts at its next call.
- **To end it:** **Disconnect** on your account page (`/account`). Removing the server in the assistant only makes that
  assistant forget it.
- How long it lasts, and what else ends it: [accounts.md](accounts.md#assistants).

**With a named token**, the older way, still there for a program that can't open a browser and for an instance without
accounts. The admin sends you the token (a password: keep it out of chats and commits):

```sh
claude mcp add --transport http --scope user geo https://<server>/mcp --header "Authorization: Bearer <your token>"
```

To move from a token to your account: `claude mcp remove --scope user geo`, then the steps above. The admin takes the
token away.

**What to ask.** Start broad, then go down to the answers:

- "What does the geo server track, and what is the latest data?"
- "Our visibility and share of voice over the last 4 weeks, by engine, compared with the 4 weeks before."
- "Which competitors are named most, and where do they beat us?"
- "Which sites do the engines cite most? Which of them don't mention us?"
- "What do the LLM analyses say about how we are presented: prominence, sentiment, risks?"
- "How do answers to the prompts that name us judge us, prompt by prompt?"
- "Show me answers that don't name us" / "Show me answer 1234 in full."
- "What actions does the dashboard recommend?"

**How to read the figures** (Claude is told the same): figures cover a window of ISO weeks (4 by default, ending with
the latest collection) and come with `k` of `n` and a 95% interval (none on share of voice and citation share); a change
is shown only when it is statistically significant; "us" is your brands as one, or the instance's default perspective
when it sets one (`get_overview` and `list_brands` say `default_perspective`; every window tool's `filters.us`, and `us`
in `get_page`, `get_answer` and `list_prompts`, say whose figures they are; `perspective` picks another brand of yours,
or `"Our brands"` for all of them as one; under one brand, `get_metric` and `get_examples` refuse `"Our brands"` as a
brand and name that `perspective`); under one brand, the sites of your other brands are `our_other_brands` in
`get_sources`, neither `ours` nor `third_party`; the share of answers citing a site is out of the answers that cite any
source; headline figures leave out the prompts that name us and the searches where Google showed no AI answer;
`get_analysis` and `get_examples` read the prompts that name us with `prompts: "branded"` (default `"non-branded"`; the
reply's `filters.prompts` says which; answers only, not cited pages or citations), and the two are never pooled or
compared; `get_analysis` with an enum field and `by: "prompt_id"` gives, per prompt, how many of its `n` analysed
answers have each value; an LLM field "not yet evaluated" has unknown accuracy; an LLM analysis's figures are refused
under a perspective it isn't about (an analysis of your main brand, read from a second brand's perspective: ask with
`perspective: "Our brands"` or that brand); the analysis tools read the main analysis unless asked for another by name
(`get_overview` names it). Ask Claude for the window and the `n` of any figure you plan to repeat.

**When our own set-up changed.** `get_metric` in mode `compare` gives `setup_changes`, null or:

- `collections`: how many ended collections the two windows have together for that metric;
- `prompts` (`number`, `collections`) and `engines` (`engine`, `collections`): those in only some of these, with how
  many. Prompts are those of the metric: all for `ai_answer_rate`, those the analysis was on for with `headline_rate`,
  else the non-branded ones;
- `text`: the sentence the dashboard's Overview shows, which Claude is told to say with the change.

Null means that every prompt and engine was in every collection, or that one window has no ended collection to compare.
It says that the set-up changed, not how much of a change comes from it. What counts:
[development.md](development.md#dashboard).

**Rules that are off.** `get_actions` gives `rules_off`, a list of `{rule, reason}` (empty when every rule is on): the
action rules that list nothing, or only in part, because of a setting (the main analysis's report settings name no weak
value, it isn't about the perspective's brand, a lever of 0), so that Claude doesn't take an empty list for "nothing to
do". The reason is read after the rule's name: "Lift us on a page is" "off: …"
([llm_analysis.md](llm_analysis.md#what-the-core-reads-in-an-analysis)).

**The version.** `get_overview` gives `core_version`, the version of the core this server runs
([deployment.md](deployment.md#the-image)).

**A collection under way** is in no figure until it ends. `get_overview` says so in `under_way` (how many replies are
in), null when there is none; `collections_by_provider` and the default window count only ended ones.

**The rhythm.** `get_overview` gives `collect_every` ("7 days", "6 hours"), `last_collection` and `next_collection`, both
UTC: a time, or `at once` when a collection is due and opens as soon as the pipeline runs
([deployment.md](deployment.md#the-tick)). The answers a tool lists have the date of their collection
(`collected_on`), with the time when the rhythm is under a day.

**An answer read again.** A reply can be read again by a newer parser, which gives a new answer with another id; only
that one is in the figures. `get_answer` still gives the earlier one, with `replaced_by`: the id of the answer that
counts.

**Brands and sites are those of the day.** Which brands an answer or a page names, whose a site was and what type it had
are kept as they were when it was read: after a brand or a label changes, a window over the change holds both readings
([database.md](database.md#light-analysis)). The links a page has to our sites, and
which prompts `list_prompts` calls branded, go by today's settings.

**Engines that lost their sources.** `get_overview` gives `source_health`
([deployment.md](deployment.md#the-tick), "Source health"), so that Claude says it before giving that engine's
citation figures:

- `latest`: the state of the latest ended collection of each provider and engine. Only `ok` means that this collection
  (`collection_id`, `due_at`) was checked and normal; `not looked up`, `not enough history` and `too few answers` mean
  not judged.
- `flagged`: the collections with `unreadable`, `no sources`, `sources fell` or `roles unknown` since the start of each
  provider's default window, which ends with that provider's latest collection (each lowers that window's citation
  figures, an unreadable one all of them), and a flagged latest collection however old, with its figures in `detail`.
- `{"error": "not readable: …"}` instead: the database role lacks a grant
  ([The database roles](#the-database-roles)); the rest of the reply is normal.

**Sizes.** Results are compact JSON. A tool's `limit` defaults to 50 rows, at most 500; a capped result says
`truncated: true`, and `total` is how many rows there were before the cut. In `get_sources`' `gap_matrix` both count
pages, and a page keeps its row for every brand. Long texts come only from `get_answer` (cut at 6,000 characters by default) and
`get_page` (4,000), with their full length; `max_chars` moves the cut, up to 50,000. Rates are rounded to 4 decimals.
Large results fill Claude's context fast: ask for fewer rows rather than more.

**Errors.** A bad parameter (an unknown metric, brand, engine, analysis, field, page or answer id; a malformed date or
search query; a default perspective in `settings.yaml` that isn't one of your brands) returns a tool error with a
one-line reason, and the allowed values where there is a list; never a traceback. On an instance with no analysis, the
analysis tools and figures say that no analysis is configured. On a database with no answers yet, every tool answers
with empty results in its usual shape. Anything else returns "internal error (<type>); the call was logged".

## Signing in

The server signs people in itself, as the MCP specification asks (OAuth 2.1 with PKCE). An assistant needs no setting
but the address:

1. Its first call gets a 401 that says where to sign in (`/.well-known/oauth-protected-resource/mcp`, then
   `/.well-known/oauth-authorization-server`).
2. It registers itself at `/register`, with a name and the address where the answer must go.
3. It opens the browser at `/authorize`, which keeps the request for 10 minutes and leads to `/connect`: the login page
   first, for someone without a session, then the question. It is asked each time, also of someone who allowed the same
   assistant before.
4. **Allow** sends the browser back to the assistant with a one-time code, **Refuse** with a refusal. The page in
   between goes on by itself, and shows the link too.
5. The assistant swaps the code at `/token` for an access token and a refresh token, and calls `/mcp`.

The MCP SDK serves these addresses and checks the form of each request, the assistant's secret, PKCE and that the token
is for this server. What it asks for is in `mcpserver/oauth.py`, the records in `accounts/grants.py`, the question in
`web/connect.py`. There is one scope, `geo`: what a person may do is their role's.

### Which assistants

Anyone may register an assistant, but the answer goes only to an address of the list in the code
(`config.RETURN_ADDRESSES`), the same for every instance:

| Address | Whose |
|---|---|
| `http://localhost` and `http://127.0.0.1`, any port and path | a program on the person's own computer: Claude Code |
| `https://claude.ai/api/mcp/auth_callback`, and the same on `claude.com` | Claude on the web, desktop and phone |
| `https://chatgpt.com/connector_platform_oauth_redirect`, `https://chatgpt.com/connector/oauth/<id>` | ChatGPT (trial) |

- Everything else is refused at `/register`, and logged with the assistant's name and the address
  ([accounts.md](accounts.md#logs)): that line tells which address a new assistant needs. A registration with several
  addresses needs all of them on the list.
- Addresses are compared part by part, never as the start of a text, and none may have a user, a query or a fragment.
  Only for `localhost` and `127.0.0.1` may the port differ from the registered one, since such a program takes any free
  one. The IPv6 `[::1]` isn't on the list.
- **To add an assistant:** its maker's own documented address, in `config.RETURN_ADDRESSES` and here, in a release. An
  address where anyone can put a page would hand them people's access.

### Limits

- **`/revoke`** works only for an assistant that registered with a secret: the SDK refuses the others, Claude Code among
  them. The person's **Disconnect** always works.
- **The address in `/token`:** an assistant may name the server its token is for (`resource`). The one in `/authorize`
  is checked, and one for another server refused; the SDK doesn't pass on the one in `/token`. A token is for this
  server's `/mcp` in any case, and stops working when the service's address (`mcp_public_host`) changes: people then
  connect again.
- **A flood** of made-up requests slows or stops people's assistants while it lasts, but not the pages or the named
  tokens. There is no limit per visitor's address, only waiting lines, and 503 when one is full:
  - `/register` and `/authorize`: one at a time, 20 waiting. When it is full nobody can connect an assistant; those
    connected go on.
  - `/token` and `/revoke`: one at a time, 30 waiting. A stranger can fill it too, with made-up assistants. Then a
    connected one can't renew its access, and some drop theirs at such a refusal: their person must connect them again.
  - the token of a call: two at a time, 50 waiting.
- **What is kept:** a request to these four addresses is 16 KB at most. At most 10,000 registrations without a connection
  and 10,000 open requests are kept: above that the oldest is dropped, and that assistant starts again.

## Running the service (admin)

- **Variables** of the MCP service: `mcp_database_url` (the URL of the read-only login `geo_mcp_service`,
  [The database roles](#the-database-roles), on the database's private host; never the admin URL), `mcp_tokens`
  (`name:token,…`), `mcp_public_host` (the service's public domain) and `PORT` (the port its domain targets; default
  8000). No provider, Azure or admin keys. On Railway, `mcp_database_url` can be built from references to the
  Postgres service's private host, port and database plus two variables holding the login and its password:
  `postgresql://${{mcp_db_user}}:${{mcp_db_password}}@${{<Postgres service>.PGHOST}}:${{<Postgres service>.PGPORT}}/${{<Postgres service>.PGDATABASE}}`
  (never its `PGUSER` or `DATABASE_URL`, the admin).
- **With accounts** ([accounts.md](accounts.md)) the service also serves the web app, at `/`. It needs one more
  variable, `accounts_database_url` (the URL of the login `geo_accounts_service`, below, on the private host), and
  `mcp_tokens` becomes optional. Without that variable, it has named tokens only: no pages and no signing in from an
  assistant. For sign-in with Google, two more: `google_client_id` and `google_client_secret`
  ([accounts.md](accounts.md#google)).
- It refuses to start without the host, with only one of the two Google settings, with a malformed token, with neither
  tokens nor accounts, on a database role that can write, or on an accounts' role that can write more than the accounts
  or lacks a grant. Start command
  `python src/mcp_server.py --http` (without it the image starts the dashboard); health check path `/health`. It opens a
  fresh connection per call and keeps no pool, so a platform can put it to sleep when idle (Railway: Serverless).
- At most 3 calls run at once per server process (`server.MAX_OPEN`, local servers too); the others wait their turn,
  and the duration in the log includes the wait.
- **Named tokens:** names lowercase (`[a-z][a-z0-9_]*`, up to 32 characters), tokens at least 32 characters, no name or
  token twice. `/mcp` needs `Authorization: Bearer <token>`: a named token, compared in constant time with each and
  without the database, or one that an assistant got by signing in. Otherwise 401. A named token counts as a reader.
  `/health` answers `ok` without a token and touches no database (for the platform's health check).
- **Why `mcp_public_host`:** the MCP SDK's DNS-rebinding guard answers 421 to any `Host` it doesn't know, so the server
  must be told its public name. The web app and the signing in take their own address from it: https, or http on this
  computer (`127.0.0.1`, `localhost`), where it needs the port. It is a domain alone, or with a port that isn't the
  usual one: the service refuses to start on `http://`, a path, a user or `:443`.
- **Logs:** one JSON line per call on stdout (the service's log stream): time, `who` (the person's username, or the
  named token's name), `via` (the assistant's name as it gave it, or `token`), tool, parameters, duration, size, outcome
  (`refused` when the role doesn't allow it). Never a token or a database URL. An assistant that calls itself `token` or
  `local` is logged with "(assistant)" after its name. The web app and the signing in add lines of their own
  ([accounts.md](accounts.md#logs)). The start-up lines and the SDK's own go to stderr, which some platforms show as
  errors: `Terminating session: None` after each request is the SDK's stateless mode, not an error.
- **Add a person:** on the People page ([accounts.md](accounts.md#people)). They connect their own assistants.
- **A named token:** make one (`python -c "import secrets; print(secrets.token_urlsafe(32))"`), add `name:token` to
  `mcp_tokens`, redeploy, send the address and the token (the part after `name:`) privately.
  **Remove or rotate:** edit the entry, redeploy; after a rotation the server is added again with the new token.

## Locally (development)

Register the server over stdio from a checkout, in that checkout's folder:

```sh
claude mcp add --scope project geo -- .venv/bin/python src/mcp_server.py
```

(or the same as a `geo` entry of `.mcp.json`: command `.venv/bin/python`, args `src/mcp_server.py`; add `-e
GEO_CONFIG_DIR=<folder>` when your configuration folder isn't `config/`; with several instances, one entry per instance,
e.g. `geo-<name>`). It reads `mcp_database_url` from the instance's `.env` (the checkout's `.env` when there is no
instance folder: [configuration.md](configuration.md#several-instances-on-one-checkout)) (the developer's own role
`geo_mcp_<name>`, through the database's public proxy) or, without it, the local database. `mcp_database_url=` (set but
empty in the environment) forces the local database, as `DATABASE_URL=` does for the app. Calls are logged to stderr
(stdout is the protocol) and to `mcp_calls.jsonl` in the data folder, with `who` = `local` and `via` = `local`; it
counts as a reader. The first stderr line says which database it reads (`db.location()`, never a password), the core's
version and, when hosted, the instance repository's commit; a warning follows when the checkout is behind `origin/main`
(`git pull`, then restart Claude Code's server). `python src/mcp_server.py --check` runs these start-up checks and
exits. To try the hosted version locally: `mcp_public_host=127.0.0.1:8000 python src/mcp_server.py --http`, with the
port in the host: the web app refuses the forms of any other address. On a local SQLite database it has accounts, the
web app and signing in; on Postgres, with `accounts_database_url`.

To use the hosted and the local server side by side, keep the stdio `geo` and add the hosted one at user scope under
another name (`claude mcp add --transport http --scope user geo-hosted https://<server>/mcp …`).

## The database roles

**The tools' role, which only reads.** Group `geo_mcp` (no login) has `SELECT` on the tables in `mcpserver.GRANTED` only
(not `logs`, `llm_batches`, `jobs`, `redo_requests`: the view `mark_states` says how far each LLM analysis is without
them, and when one was declined). Logins in it: `geo_mcp_service` (the hosted service) and one `geo_mcp_<name>` per
developer for local use. Each login is read-only by default, with a 15 s statement timeout, a 60 s idle-in-transaction
timeout and at most 10 connections: enough for three servers sharing it (e.g. three Claude Code sessions), each with at
most 3 open. A login created with a lower limit is raised with the admin URL: `ALTER ROLE geo_mcp_<name> CONNECTION
LIMIT 10;`. The SQL revokes `CREATE` on the schema from `PUBLIC` and sets no default privileges, so a new table stays
closed until it is granted. On top of the role, every tool call opens `db.connect_readonly()`: a read-only transaction
with a 15 s statement timeout on Postgres, `mode=ro` on SQLite. A Postgres connection the network lost without closing
it (a laptop's sleep, a NAT drop) fails its call within about 30 s instead of holding one of the 3 places. The server
refuses to start on a role that can write (an admin URL put in `mcp_database_url` by mistake).

`python src/mcp_server.py --role-sql [NAME] > role.sql` writes the SQL: without a name the group and its grants
(re-run it with the admin URL when a tool starts reading a new table, before deploying the core that needs it: the
running one isn't affected; `tests/test_mcp.py` fails until the table is in `GRANTED`), with a name also the login
`geo_mcp_<NAME>` with a generated password (its URL in a comment at the end, `<database>` to fill in).
The hosted service's login is `--role-sql service` (`geo_mcp_service`); a developer's is `--role-sql <name>`. The SQL
grants `CONNECT` on the database it is run on, whatever its name. Run it with the admin URL, loaded from the
instance's `.env` first
([deployment.md](deployment.md#services), "Database URLs"): `psql "${RAILWAY_DB:?}" -f role.sql`, or without `psql`:
`.venv/bin/python -c "import psycopg,sys; psycopg.connect(sys.argv[1], autocommit=True).execute(open('role.sql').read())" "${RAILWAY_DB:?}"`.
The file holds a password: delete it once run. Remove a login with `DROP ROLE geo_mcp_<name>;`. The view
`source_details` is dropped and recreated whenever the schema is applied, which a new schema version does
([development.md](development.md#database-code)); `schema_pg.sql` grants it to `geo_mcp` again each time. What
only the view reads (`domain_types`) needs no grant.

**The accounts' role, which writes them.** Group `geo_accounts` reads and writes the account tables (`db.PRIVATE`), adds
lines to `config_changes` (every column but the id, and without reading them), reads `schema_version`, and can do
nothing else. Its one login, `geo_accounts_service`, is the hosted service's (`accounts_database_url`): 15 s statement
timeout, 60 s idle-in-transaction timeout, at most 10 connections; a process opens at most 3 at once, apart from the
tools' 3. The tools' role can't read the account tables: they are never added to `GRANTED`.

`python src/mcp_server.py --role-sql accounts > role.sql` writes its SQL, to run the same way, once the database has the
account tables: apply the release's schema first. Run it again after a release that adds an account table: until then
the service doesn't start, and says which grants are missing. `accounts` is therefore no name for a developer's login.
Run again, it leaves an existing login and its password as they are. Remove the login with `DROP ROLE
geo_accounts_service;`; to change its password, run the SQL again after that.

**If this login leaks,** whoever has it and reaches the database can make themselves an admin of the instance, or change
and remove anyone, or make an assistant's token for them. They can also add false lines to the change log, under any
name. Some figures read that log: a brand's former names, and since when an analysis is on for a prompt. They can't read
or change the collected data, the configuration itself, or the log's existing lines. Drop the login, create it again,
and check the People page and the change log.
