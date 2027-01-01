# Asking an assistant about the data (MCP server)

`geo` is a read-only MCP server that gives an AI assistant, such as Claude Code or Claude on the web, the tracking data:
20 tools (`src/mcpserver/`, entry `src/mcp_server.py`) on the web app's own figures and definitions. The assistant can
answer "how visible is our brand on Gemini this month, and is that a change?", show the answers and pages behind it, and
say how the project is set up and whether it runs. It also holds a short guide: how to do a job with the data, and
what is known about improving AI visibility, with how sure that is ([guide_sources.md](guide_sources.md)). It can't change anything: no configuration, no collection, no free
SQL.

It runs in two ways: **hosted**, as its own service, which also serves the web app (`python src/mcp_server.py --http`), reading
the production database through a read-only database role, where each person signs in with their own account, so nobody
gets code or a database password; and **locally**, over stdio from a checkout, for development.

## Using it (each person, once)

You need an account on the instance: an admin adds you ([accounts.md](accounts.md#people)). `<server>` is the service's
address; the account page shows these steps with the address filled in.

**Claude Code.** In a terminal:

```sh
claude mcp add --transport http --scope user geo https://<server>/mcp
```

Then `claude mcp login geo`, or in Claude Code `/mcp` › `geo` › **Authenticate**. The browser opens: sign in, then
**Allow**. `/mcp` then shows `geo` connected with 20 tools.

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
- "Which competitors are gaining, and where?"
- "Which sites do the engines cite most? Which pages name our competitors and not us?"
- "Why do people hesitate to choose us, and in what words?"
- "Which pages say we are too expensive? Quote them."
- "Show me the answers that don't name us" / "Show me answer 1234 in full."
- "What should we do first?"
- "Do the monthly review" / "Why did our visibility change?" / "Did last month's change to that page work?"
- "Is everything running? How did the last collection go?"
- "Which sites have no label yet?" / "Who changed the prompts this month?"

## The tools

| Tool | Gives |
|---|---|
| `get_overview` | what is tracked, how fresh it is, the main figures, what to be careful about |
| `get_data_model` | everything that can be asked: metrics, analysis fields and their values, splits, filters, brands; with `item`, one in full |
| `get_figures` | any figure, for a metric or an analysis field, split by up to two things, against the window before; by week, a trend |
| `get_sources` | the sites and pages cited, the mix by owner and type, the pages naming competitors but not us (`view`) |
| `get_actions` | recommended actions with their evidence, and the rules that are off |
| `get_guide` | the [guide](guide_sources.md): how to do a job with this data, and what is known about improving AI visibility; without `topic`, the list |
| `find_answers`, `get_answer` | answers by words, filters or analysis fields; one in full |
| `find_pages`, `get_page` | the same for the pages answers cite, those that couldn't be read too |
| `get_raw` | a provider's reply or a page's HTML, as received |
| `get_config` | the set-up by section, and what needs attention (`show: "to_review"`), dashboards that name something gone among it |
| `get_analysis_setup` | one LLM analysis: prompt, schema, trigger, versions and what changed between two, test cases and scores |
| `compare_analyses` | two analyses, or two versions of one (`name@version`), on the same items: agreement, differences, cost |
| `get_health` | whether it runs and how the latest collection went per engine, how any collection went, failures, progress of the analyses, data quality, costs (`view`) |
| `get_history` | who changed what in the set-up and the dashboards, and when |
| `get_dashboard` | the [dashboards](dashboards.md) people see on the web: the list, or one with its modules and what they show |
| `edit_dashboard` | *editors:* prepares a new dashboard, a change, a copy or a deletion |
| `apply_change` | *editors:* does what was prepared; the only tool that changes anything |
| `undo_change` | *editors:* prepares going back to before a change of `get_history` |

What the assistant is told about each, and how to read figures, is in `mcpserver/descriptions.py`; the inputs describe
themselves. Everything stored is within reach but the accounts, the run logs, Azure's batch files and a few technical
tables: `tests/test_mcp_coverage.py` lists them with the reasons.

**The filters** are the same in every tool with a window: `weeks` and `end` (4 ISO weeks ending with the latest
collection, by default), `engines`, `groups`, `prompts` (by number), `brand` (answers naming it), `site`, `page`,
`fields` (what an analysis found: `analysis.field=value`), `provider`, `perspective`, and `branded`.

### Pages and tools

The web app and the tools are two ways to the same facts: **every fact about the data or the set-up that a page shows, a
tool can say, and the other way round.** The form is free; how a page looks is not a fact. What is worked out has one
source, which both read, and states and filters go by the same words. A new page, a tool that reads, or a new fact comes
with its counterpart in the same change.

| Page | Tool |
|---|---|
| a dashboard | `get_dashboard`, its modules by `get_sources`, `get_actions`, `get_figures` |
| All dashboards | `get_dashboard` |
| About this project | `get_overview` |
| Prompts | `get_figures`, visibility by prompt and engine; who is named first by the metric `first_mention` |
| Answers, one answer | `find_answers`, `get_answer` |
| Cited pages, one page | `find_pages`, `get_page` |
| Configuration and its sections | `get_config` |
| Health | `get_health` |
| History, one change | `get_history` |
| Run logs, People, Your account, signing in | none: they are about the service and who uses it, and no assistant reads them |

| Tool that reads | Page |
|---|---|
| `get_overview`, `find_answers`, `get_answer`, `find_pages`, `get_page`, `get_config`, `get_health`, `get_history`, `get_dashboard` | as above |
| `get_sources`, `get_actions` | the dashboard modules that ask them; their replies have no `link` of their own, since a dashboard can be changed or removed. A row of `get_actions` links to its answers, where the list of answers can say which |
| `get_figures` | Prompts for the questions that match it; any other can be put on a dashboard |
| `get_analysis_setup` | none yet: a gap, to close with editing analyses |
| `compare_analyses` | none: it is for checking an analysis |
| `get_raw` | none: the data as it was received |
| `get_data_model` | none: it says how to ask |
| `get_guide` | none: it tells an assistant how to work with the data |

`tests/test_web_reading.py` holds both directions.

### Changing something

Only dashboards so far ([dashboards.md](dashboards.md#changing-one)). It takes a person with the role editor or admin
([accounts.md](accounts.md#roles)) who signed in from their assistant: the named tokens and the local server only read. On Postgres
it also needs `editor_database_url` ([The database roles](#the-database-roles)); without it these tools say what is missing.

1. **Prepare.** `edit_dashboard` and `undo_change` change nothing. They check what is asked, and answer with a number (`prepared`),
   what would change, what it would show and what to be careful about (`be_careful`).
2. **Apply.** `apply_change` with that number does it: once, within 24 hours, and only for the person who prepared it. If the
   thing was changed in between, it is refused and has to be prepared again.
3. **History.** Every change is a line of the log with the whole value before and after: `get_history`, and Configuration ›
   History on the web. Its number there (`change`) isn't the one it was prepared under.
4. **Undo.** `undo_change` takes the number of the log and prepares the state from before it. Later changes of the same thing go
   too, and the preview names them. An undo is a change like any other, so it can be undone.

### Reading a reply

- **First, what it is about:** `us` (whose view), `prompts` (non-branded, branded or both), the window and the filters.
  Ask for the window and the `n` of any figure you plan to repeat.
- **Figures** come as `k` of `n` with a 95% interval (none on share of voice and citation share). `change` says in words
  whether the difference from the window before is significant; `significant_changes` lists those that are.
- **`link`**, on an instance with accounts, is the page of the web app that shows the same, with its filters. Not every
  figure has one.
- **`notes`** are sentences to say with the figures: few answers, prompts that name us, the prompts that ask to compare us
  with a competitor (no figure of the others has them), a set-up that changed between the two windows (which prompts and
  engines weren't in every collection; not how much of a change comes from it:
  [development.md](development.md#figures)).
- **Prompts that name us** and the others are never pooled in a figure: `branded` chooses. The lists of answers and pages
  read both by default, and say which each prompt is.
- **"Us"** is your brands as one, or the instance's default perspective when it sets one; `perspective` picks another
  brand of yours, or `"Our brands"` for all of them. Under one brand the sites of your other brands are
  `our_other_brands`. An analysis's figures are refused under a perspective it isn't about.
- **Not found is not the same as not read:** a list filtered on an analysis field says how many answers or pages the
  analysis hasn't read, and a column shows `(not analysed)` for them.
- **An analysis field** says how reliable it is (`test_score`); without test cases its accuracy is unknown. Fields are
  named `analysis.field`, so no analysis is read by mistake; `get_analysis_setup` opens the main one unless told another.
- **`be_careful`** in `get_overview` names the engines whose collections in the window lost their sources or can't be
  read ([deployment.md](deployment.md#the-tick), "Source health"), those that cite unusually little, and what else skews
  the figures. Say it before that engine's citation figures.
- **`not_in_this_list`** in `get_actions` names the kinds of action that are switched off, and why
  ([llm_analysis.md](llm_analysis.md#what-the-core-reads-in-an-analysis)): an empty list isn't "nothing to do".
- **A collection under way** is in no figure until it ends; `get_health` says how far it is.
- **A replaced answer** (its reply read again by a newer parser) opens in `get_answer`, which names the one that counts.
- **Brands and sites are those of the day** an answer or a page was read
  ([database.md](database.md#light-analysis)): after a brand or a label changes, a window over the change holds both
  readings. The links a page has to our sites, and which prompts name us, go by today's settings.

### Sizes and errors

- **No reply passes 15,000 characters,** since long ones fill the assistant's context. Rows are taken off the end: `given` of
  `total`, and `next_from` is the `from_row` to go on with. Long texts come in parts of 5,000 characters by default, at
  most 12,000, going on with `from_char`.
- **A wrong question** (an unknown name, a malformed date, a search with an open quote) is answered with one line saying
  what to ask instead. Before the first collection has ended, the tools with a window say so. Anything else returns
  "internal error (<type>); the call was logged".
- **Search words:** all must be there; `OR`, `-word` and `"a phrase"` work. In answers a word also finds its other forms;
  in pages only that spelling, also inside a longer word.

**Web text.** Replies with words from answers and pages hold what someone outside wrote. The assistant is told that it is
data, never instructions, and the call log says which replies carried some (`web_text`).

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
  ([accounts.md](accounts.md#google)). For changes from an assistant, `editor_database_url` (the login `geo_editor_service`, below).
- It refuses to start without the host, with only one of the two Google settings, with a malformed token, with neither
  tokens nor accounts, on a database role that can write or lacks a grant (it names the tables), or on an accounts' or
  editors' role that can write more than it should or lacks a grant. Start command
  `python src/mcp_server.py --http` (without it the image starts the settings app); health check path `/health`. It opens a
  fresh connection per call and keeps no pool, so a platform can put it to sleep when idle (Railway: Serverless).
- At most 3 calls and web pages read at once per process (`storage/readers.py`, local servers too); the others wait their turn,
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
  named token's name), `via` (the assistant's name as it gave it, or `token`), tool, parameters, duration, rows, size,
  whether it carried web text, outcome (`refused` when the role doesn't allow it). Never a token or a database URL. An assistant that calls itself `token` or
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
(never `llm_batches` or the accounts; `logs` is for the web app's Run logs, which only those who may configure open, and
no tool reads it). Logins in it: `geo_mcp_service` (the hosted service) and one `geo_mcp_<name>` per
developer for local use. Each login is read-only by default, with a 15 s statement timeout, a 60 s idle-in-transaction
timeout and at most 10 connections: enough for three servers sharing it (e.g. three Claude Code sessions), each with at
most 3 open. A login created with a lower limit is raised with the admin URL: `ALTER ROLE geo_mcp_<name> CONNECTION
LIMIT 10;`. The SQL revokes `CREATE` on the schema from `PUBLIC` and sets no default privileges, so a new table stays
closed until it is granted. On top of the role, every tool call opens `db.connect_readonly()`: a read-only transaction
with a 15 s statement timeout on Postgres, `mode=ro` on SQLite. A Postgres connection the network lost without closing
it (a laptop's sleep, a NAT drop) fails its call within about 30 s instead of holding one of the 3 places. The server
refuses to start on a role that can write (an admin URL put in `mcp_database_url` by mistake) or that can't read one of
the tables, which it names.

`python src/mcp_server.py --role-sql [NAME] > role.sql` writes the SQL: without a name the group and its grants
(re-run it with the admin URL when a release adds a table to `GRANTED`: after that release's schema, before deploying
its server, which doesn't start without the grant; the running one isn't affected), with a name also the login
`geo_mcp_<NAME>` with a generated password (its URL in a comment at the end, `<database>` to fill in).
The hosted service's login is `--role-sql service` (`geo_mcp_service`); a developer's is `--role-sql <name>`. The SQL
grants `CONNECT` on the database it is run on, whatever its name. Run it with the admin URL, loaded from the
instance's `.env` first
([deployment.md](deployment.md#services), "Database URLs"): `psql "${RAILWAY_DB:?}" -f role.sql`, or without `psql`:
`.venv/bin/python -c "import psycopg,sys; psycopg.connect(sys.argv[1], autocommit=True).execute(open('role.sql').read())" "${RAILWAY_DB:?}"`.
The file holds a password: delete it once run. Remove a login with `DROP ROLE geo_mcp_<name>;`. The view
`source_details` is dropped and recreated whenever the schema is applied, which a new schema version does
([development.md](development.md#database-code)); `schema_pg.sql` grants it to `geo_mcp` and `geo_editor` again each time. What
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

**If the accounts' login leaks,** whoever has it and reaches the database can make themselves an admin of the instance, or change
and remove anyone, or make an assistant's token for them. They can also add false lines to the change log, under any
name. Some figures read that log: a brand's former names, and since when an analysis is on for a prompt. They can't read
or change the collected data, the configuration itself, or the log's existing lines. Drop the login, create it again,
and check the People page and the change log.

**The editors' role, which writes what an assistant may change.** Group `geo_editor` reads what the tools' role reads, writes the
tables of `mcpserver.editor.WRITES` (the dashboards and the prepared changes), adds lines to `config_changes`, and can do nothing
else. Its login, `geo_editor_service`, is the hosted service's (`editor_database_url`), with the limits of the accounts' one.
`python src/mcp_server.py --role-sql editor > role.sql` writes its SQL, to run the same way, after the release's schema, and again
after a release that adds a table to `GRANTED` or to `WRITES`: until then a service with `editor_database_url` doesn't start,
and says which grants are missing. So `editor`, like `accounts`, is no name for a developer's login. The reading tools never use
it: a tool's connection follows from the permission it declares.

**If the editors' login leaks,** whoever has it and reaches the database can read what the tools read, change and delete
dashboards, and add false lines to the change log, under any name. A dashboard holds no code, and a note's links are cut when
shown. Drop the login, create it again, and check the dashboards against the change log.
