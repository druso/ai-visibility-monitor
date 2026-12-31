# Configuration

What an instance tracks and how is kept apart from the code, which is the same for every instance: **what it tracks in
its database**, how it is deployed in one file, `settings.yaml`, and its keys in environment variables
([Secrets](#secrets)). Files bring the tracked configuration into the database and take it out again; they live, with
`settings.yaml`, in the **configuration folder**: `GEO_CONFIG_DIR` (an environment variable; default `config/` next to
`src/`; in the Docker image `/app/config`).

## Files and database

| What | Its file in the folder | Edited in Configuration › | Without any |
|---|---|---|---|
| brands: name, kind, patterns, note | `brands.json`: `{name: {kind, patterns, note}}` ([database.md](database.md#tables)) | Brands | nothing is found in the answers |
| prompts, and the analyses switched on for each | `prompts.csv`, one row per prompt, no number or text twice | Prompts, Analyses | nothing to collect |
| domain labels: a site's type and brand | `domain_types.csv` | Domain labels | sites are typed by the built-in rules only |
| LLM analyses ([llm_analysis.md](llm_analysis.md)): definition, prompt, schema, report settings, explanations | `analyses/<name>/`; a new one starts from [`templates/analysis/`](../templates/analysis/README.md) | Analyses (not the explanations) | no LLM analysis |
| their test cases | `analyses/<name>/eval/` | files only | nothing to evaluate with |
| [schedule](#schedule), [default perspective](#default-perspective), main analysis, [site types](#site-types), [page-type words](#page-type-words), the action rules' settings, notes on charts | [`tracking.yaml`](#trackingyaml) | Schedule, Brands, Analyses, Site types, Actions, Annotations | the code's defaults |
| [dashboards](dashboards.md) of the web app | `dashboards/`, a file each: `<key>.yaml` | (an assistant, [dashboards.md](dashboards.md#changing-one)) | the core's three starters |
| the pipeline's on/off switch, the published evaluations | none: database only | (Pipeline page; `llm_analysis.py --publish`) | paused; no test score |
| how the instance is deployed: models, prices, limits, the scraper | [`settings.yaml`](#settingsyaml), read at every start | files only | the code's defaults |

- **The database holds the configuration.** Every reader uses it, and every change is in its change log, whether made in
  the app or by an import.
- **A file is read once.** At a start, what the database doesn't have yet is taken from its file: an empty table, a
  setting that isn't stored, an analysis it doesn't know; dashboards only at a new instance's first start, in place of the
  core's starters. From then on a changed file does nothing until it is
  [imported](#importing-and-exporting). `settings.yaml` alone is read at every start.
- **Every file is optional:** an instance can start from an empty folder and be set up entirely in the settings app.

### Importing and exporting

```bash
python src/configuration.py compare                                  # where the files and the database differ
python src/configuration.py import --editor "Data team"              # add what the database lacks
python src/configuration.py import --editor "Data team" --changed    # and take the files' version where they differ
python src/configuration.py export --to <folder>                     # the database's configuration as files
```

```
  new      prompt Which gardens are open in winter?: number 21, group_code A, group_name Gardens, weight 1.0, active 1
  differs  brand Orchard Hall: kind: own_property → own
  only in the database: domain label old-orchard.example
1 new, 1 differ, 1 only in the database (SQLite data/geo.db). Nothing written.
```

Each takes the kinds to work on (`brands`, `prompts`, `labels`, `analyses`, `tracking`, `dashboards`; all by default), and `compare`
and `import` another folder with `--from`. They work on the database the environment names (`DATABASE_URL`, else the
local one) and say which.

- **An import** checks every file first, then writes all or nothing, through the same rules and change log as the
  Configuration page, and ends by saying what it leads to: which figures change at once, how many past answers were read
  otherwise, which analysis has a new version. It re-reads and re-analyses nothing.
- **`--changed` overwrites what was edited in the app** since the files were written: read `compare` first.
- **Dashboards an import would break** are named by `compare`, before anything is written, and after an `import`: each module
  that would then name a field, value, brand, prompt or prompt group that isn't there
  ([dashboards.md](dashboards.md#when-the-configuration-changes)).
- **What only the database has stays,** so a row taken out of a file isn't deleted: do that in the app. A renamed brand
  in a file is a new brand: rename in the app, then export.
- **An export** gives the files an import reads, and brought in again it changes nothing. Comments, and files the core
  doesn't read (an `eval/README.md`), aren't in it.
- **In the app,** Configuration › Files downloads the same files and lists where the folder and the database differ.
- **To keep the files as a record** in the instance's repository, export after a change in the app and commit. Nothing
  depends on it.

### Checking the folder

One command says whether a folder is a valid instance. It applies the app's own rules to every file and setting and
lists every problem at once, without a database or the network:

```bash
python src/check_config.py [folder]        # default: GEO_CONFIG_DIR, else the checkout's config/
```

```
prompts.csv, line 22: the same text as line 2
settings.yaml: unknown engine 'gemni' (known: chatgpt, gemini, google_ai_overview, google_ai_mode)
warning: analyses/orchard_hall/report.yaml: unknown section 'future', ignored
/app/config: 2 problems, 1 warning
```

The exit code is 0 when it is valid (warnings allowed; an empty folder is valid), 1 with a problem, 2 when it could not
run. An instance's `Dockerfile` runs it, so a bad folder is never deployed ([deployment.md](deployment.md#the-image)).

- **What it checks:** the brands and their patterns; every row of the two CSV files; `tracking.yaml`; every setting,
  nested names and kinds of value included; each analysis's definition, that its `report.yaml` names fields and
  values of its schema, and that its test cases load, fit the schema and build a request; the form of each dashboard and
  its modules, not whether what they name exists.
- **Warnings** are what the core ignores: a file or a report section it doesn't know (maybe misspelt), an eval
  expectation for a value the schema lacks. Without a `brands.json` (an instance set up in the app) one says that the
  brands other files name aren't checked.
- **Its limits:** of an analysis's definition it shows the first problem only; what depends on a file that can't be read
  isn't checked; and it reads the folder, not the database
  ([comparing the two](#importing-and-exporting)).

### A folder with a problem

A start applies the same rules, and checks every file it needs before it writes anything:

| Database | Bad file | What happens |
|---|---|---|
| Fresh (no brands and no prompts) | any that it reads | nothing is written: the tick lists every problem and exits with 1, the settings app shows them |
| In use | one whose content the database has | it isn't read |
| In use | one whose content the database lacks | it isn't loaded, a printed line names it, and the service goes on |
| Any | `settings.yaml` | every service stops at its start, listing every problem: running without it could ignore a spending limit or robots.txt |

**Who "we" are comes from the configuration only.** Our brands are those of kind `own` or `own_property`; our sites
are the domains labelled `official` with one of our brands as owner (their subdomains too, but for one with a label of
its own): they give "links to us"
on a cited page and every "Our brands" figure. Read from one brand's perspective, "we" are that brand and its sites,
and the sites of our other brands are shown as "our other brands": label each official site with the brand it belongs
to. The code names no brand, site or place of any instance; an instance
can check that against its own names (testing.md, [Test data](testing.md#test-data)).

## tracking.yaml

What we track and how it is read, beside the brands, prompts, labels and analyses. Every section is optional:

```yaml
schedule: {every: 7 days, start: "2027-01-04T17:45:00+00:00"}
perspective: My Brand                 # default: our brands as one
main_analysis: my_analysis            # default: the first analysis that has a report.yaml
domain_types:                         # default: the roles' own types only
  magazine: {group: press}
page_words:
  product_paths: [bikes]
actions: {min_answers: 20}            # what differs from config_tables.ACTION_DEFAULTS
annotations:                          # notes on the trend charts
- {date: 2027-02-01, text: New website}
- {date: 2027-02-10, engine: gemini, text: A new model}
```

### Default perspective

The web app and the MCP server read "us" as our brands as one, unless `perspective` (in the settings app: Configuration ›
Brands) names one of our brands (kind `own` or `own_property`): then they open on that brand's perspective
([overview.md](overview.md), "perspective"). Readers can still switch, to our brands as one too (in the MCP server,
`perspective: "Our brands"`). Set it when one of your tracked brands must not count as "us" by default, e.g. a sister
brand tracked to be told apart. A rename is followed; deleting the brand, or making it a competitor, is refused until
another default is chosen.

### Schedule

```yaml
schedule:
  every: 7 days                       # <n> hours or <n> days, at least 1 hour; default: 7 days
  start: 2027-01-04T17:45:00+00:00    # the time the intervals count from; default: the first collection's
```

- **`every`** is a whole number with its unit. Minutes are refused (a tick can last most of an hour, so collections would
  be skipped), and so is a month, which isn't an interval: write 28 or 30 days.
- **`start`** is a date and time, UTC unless it says otherwise. Without it, the first tick of a running pipeline collects
  at once, and its time is stored as the start. In the future, nothing opens before it. In the past, it gives the hour
  (and, for whole weeks, the weekday) of the collections of a provider that has none scheduled yet.
- **A `start` at or before a provider's last scheduled collection changes nothing** for that provider: it goes on
  counting from that collection. To move the hour or the weekday, give a `start` later than it.
- **In the app,** Configuration › Schedule says, before saving, when the next collection would open. What was stored
  meanwhile by a tick or another editor isn't overwritten: the page shows it and asks to look again.
- **Changing `every`** counts on from each provider's last scheduled collection; **changing `start`** moves the
  rhythm only as above, and a collection by hand never does. The exact rule: [deployment.md](deployment.md#the-tick).
- **What it costs:** every collection asks every active prompt on every engine, and its answers go through the LLM
  analyses, so a shorter interval multiplies the spending ([Spending](deployment.md#spending)).
- **Under a day**, lists of answers show the time next to the date. Figures are read per ISO week whatever the rhythm.

### Site types

The core has no list of site categories: which kinds of site matter is the instance's to say. `domain_types` declares
them, each with the **group** the figures show it under and, where the core must do something with it, a **role**:

```yaml
domain_types:                                    # a maker of bicycles
  magazine: {group: press}
  dealer: {group: commerce}
  club_board: {group: community, role: forum}    # its pages are threads
  institution: {group: reference}                # a role's own type, in a group of our choice
```

| Role | What the core does with a site of such a type |
|---|---|
| `official` | the business's own site: its label may name a brand. With a brand of ours it is "ours", with a competitor's "competitor", in every figure |
| `reseller` | its label may name the brand it resells. Of ours: no page to get onto, and the action *Reseller cited*. The lookalike rule gives it |
| `forum` | its pages, but the home page, are of the page type `thread` |
| `social` | its pages are `video` or `social_post` |
| `institution` | no page a brand gets onto. The rule for government and education suffixes gives it |

- **A type without a role** only sorts sites: it is shown under its group, as a third party.
- **Each role is a type too,** of the same name, always there: with nothing declared these are the types, each in a group
  of its own name. Declare one to change its group; its role is fixed. `unclassified` (no label, no rule; group `other`)
  is the core's and can't be declared.
- **Names** are lower-case words (`club_board`). Several types can share a group or a role. The figures show the groups in
  the order they are declared, the first six with a colour of their own on the Sources chart. `ours`, `competitor`,
  `third_party`, `our_other_brands` (shown as `our other brands`, which can't be one either) and `untracked brand site`
  can't be groups: the figures use them for sites shown by owner.
- **A type that isn't declared** is refused in `domain_types.csv` and in Configuration › Domain labels. A label that
  has one all the same is kept: its sites are third parties in the group `other`, without a role, and every start, the
  tick's summary and Configuration › Domain labels name it with its number of labels.
- **Changing them** (Configuration › Site types, or an import): a type's group applies to every figure at once, the past
  ones too; its role to new answers. The page shows, before saving a role or the words, how many stored listings would be
  read otherwise. `python src/redo.py light`, or the button there, applies them to the past
  ([database.md](database.md#light-analysis)).
- **A type that labels use** can't be deleted. To replace one, declare the new type, give its labels the new type, then
  delete the old one.

### Page-type words

A page's type (`product`, `listing`, `article`…: [database.md](database.md#light-analysis)) is its format, and the same
in every industry; the words that give it away are not. The core knows those that hold anywhere (`/products/…`,
schema.org `Product` and `Offer`, "best", "vs"). `page_words` adds the industry's:

```yaml
page_words:
  product_paths: [bikes, frame-sets]        # /bikes/… and /bikes-for-children are product pages
  product_schemas: [Vehicle]                # schema.org types of what is sold
  listing_nouns: [bicycles, bike lights]    # "The most comfortable bicycles", "7 bike lights": rankings
  listing_verbs: [ride]                     # "12 hills to ride"
```

They are plain words, matched whole and in any case, not patterns: write the singular and the plural where both occur. A
word YAML reads as something else (`on`, `no`) needs quotes. A change is read by new
answers, as a type's role is.

## settings.yaml

How the instance is deployed. It is read at every start of every service, never stored.


Each top-level key names a setting of `src/config.py` in lower case and overrides it:

- a mapping merges key by key (a nested mapping too), so only what differs needs writing;
- anything else (a list, a number, a text) replaces the default;
- an unknown name, at any depth, or a value of another kind than the setting takes stops the start, and
  [the check](#checking-the-folder), with a line for each. In `llm_models`, `llm_prices`, `llm_batch.enqueued_tokens`,
  `llm_sync.workers`, `scraper.domain_routes` and `scraper.refetch_domains` the names are yours.

The settings that can be overridden: `locations`, `samples_per_prompt`, `max_attempts`, `engines`,
`provider_prices`, `tick`, `tasks`, `scraper`, `redirects`, `llm_models`, `llm_batch`, `llm_sync`, `llm_prices`,
`llm_monthly_limit_usd` ([Spending](deployment.md#spending)). What each means is in the comments of
`src/config.py`. What [`tracking.yaml`](#trackingyaml) holds is refused here.

- **`locations`** takes one country, as a list: `[GB]`. The engines answer as users there. More than one is refused: no
  figure tells countries apart, so they would be added up. Changing it later mixes both countries in one trend.
- **`tasks.<task>.backoff_s`**: the seconds a job waits after its first failed try, doubled after each further one (1800
  for the LLM tasks: [llm_analysis.md](llm_analysis.md#on-the-queue)); **`max_attempts`**: its tries, the first included.

```yaml
locations: [GB]                   # the engines answer as users in the United Kingdom
llm_monthly_limit_usd: 10         # what the LLM analyses may spend on Azure a month (default: no limit)

tasks:
  analyse_answer:
    batch_models: [gpt-4.1-mini-batch-eu]    # your Azure deployment names; each must start with
    sync_models: [gpt-4.1-mini-eu]           # a key of llm_models (gpt-5, gpt-6, gpt-4.1), or add one there
  analyse_page:
    batch_models: [gpt-4.1-mini-batch-eu]
    sync_models: [gpt-4.1-mini-eu]

scraper:
  since: "2026-01-15"             # only pages cited by answers of collections on or after this date
  domain_routes:                  # sites known to refuse a direct request: the route to start with
    hard-to-read.example: oxylabs_js    # direct, oxylabs or oxylabs_js (with JavaScript); direct without Oxylabs
  refetch_days: 30                # fetch a page that is cited again after 30 days (default: never)
```

### Proxy and robots.txt

The tool makes two kinds of web request besides collecting answers: it fetches the pages the
answers cite (`scraper`), and it looks up the Google redirects AI Mode gives as its sources (`redirects`,
[providers.md](providers.md#ai-mode)). Each has the same two settings, set apart:

| Setting | Values | Default |
|---|---|---|
| `proxy` | `never`: only direct requests. `fallback`: through Oxylabs (paid) when the direct request is refused or fails. `first`: through Oxylabs, the direct request as the fallback | `fallback` |
| `obey_robots` | `true`: what a site's robots.txt disallows is left alone, on either route. `false`: robots.txt is not read | `true` |

**With the defaults, AI Mode answers lack the sources Google gives as redirects**, since its robots.txt disallows
those links: the answers are read without them, and Source health says "not looked up". With `obey_robots` off for
`redirects` they are looked up, from the next collection on. Whether to do that is the instance's decision:

```yaml
redirects:
  proxy: first
  obey_robots: false
```

### Site methods

Some sites are read in a way of their own instead of through the general fetch: `scraper.site_methods` names, per site,
the provider that reads it, or `off`.

| Site | Values | Default | What it reads |
|---|---|---|---|
| `youtube` | `oxylabs`, `off` | `oxylabs` | a video: title, description and transcript, two requests |
| `reddit` | `oxylabs`, `off` | `off` | a thread: the post and its comments, one request |

```yaml
scraper:
  site_methods:
    reddit: oxylabs
```

- **Turning `reddit` on means not obeying Reddit's robots.txt**, which disallows automated reading of the whole site:
  the method doesn't read it, whatever `obey_robots` says. That is why it is off by default. It changes nothing for any
  other site. Whoever runs the instance is responsible for respecting the terms of the sites it reads.
- **They need Oxylabs:** without its key, or with `proxy: never`, or with a `max_oxylabs_per_run` smaller than what one
  read takes, a method counts as off. There is no other way in: a page a method reads is never fetched directly.
- **Off,** a site's pages are treated like any other: YouTube is skipped (`skip_hosts`), Reddit is left to its robots.txt.
  So are, on or off, the pages a method can't read: a channel, a playlist, a subreddit.
- **A skipped page stays skipped** when its method is turned on, or the key is set, later. To read those pages, by hand,
  since it spends:

  ```bash
  python src/scraper.py --retry-skipped --dry-run   # counts pages, distinct reads, requests and cost; writes nothing
  python src/scraper.py --retry-skipped             # makes them due and fetches, like any run, all that is due
  ```

How it works: [development.md](development.md#site-methods).

### Fetching again

A cited page is fetched once, and later answers that cite it are read with the text it had then. To have the text
followed, set after how many days a page that is still cited is fetched again:

```yaml
scraper:
  refetch_days: 30              # left out, empty or never: never (the default)
  refetch_domains:              # these overrule it, subdomains included; the most specific one wins
    news.example: 7
    archive.example: never
```

- **When:** a new collection cites the page, and its last fetch that gave a text is that many days old. Days are
  counted between UTC dates. A page that no answer cites any more isn't fetched, nor is one only listed. Cited through
  another address, the page it leads to counts. A page never read keeps its own retries.
- **A whole number of days** from 1, or `never`; anything else stops the start. With collections every 7 days, `7`
  fetches a page at every collection that cites it, unless the fetch before it slipped past midnight UTC: `6` has room.
- **The new citation waits for the fetch,** usually the same tick, and until then its page counts as not read yet. Then
  it takes the text there is, the new one or, when the fetch gave none, the one the page had. While a failed fetch by
  hand still has retries to come (by default after 1, 3 and 7 days), it waits for those. Earlier citations keep the text
  they were read with.
- **Every change is a new text,** a changed date on the page too, and the LLM analyses of pages read each new text once:
  a page that says the same costs its fetch only.
- **By hand,** whatever the setting: `python src/scraper.py --refetch-page <id or URL>`.

A setting changed takes effect at the next tick, for the citations that wait too. How it works:
[development.md](development.md#page-scraper); what it costs: [deployment.md](deployment.md#spending).

## Secrets

API keys and the database URL are not configuration: they are environment variables, or lines of a `.env` file,
listed in `.env.example`. `config.secret(name)` takes the first non-empty value from:

1. the environment (deployed, the service's variables);
2. the instance folder's `.env`, when there is an instance folder (below);
3. the core checkout's `.env` (next to `src/`), except for the instance-only variables when there is an instance
   folder.

An empty value counts as unset: the lookup goes on to the next place. The value `off` (any case) switches a setting
off where it is set: the lookup stops there and the setting is unset, whatever comes later. So an instance's `.env`
can turn off a key it would otherwise share from the checkout's `.env` (`brightdata_key=off`: that instance collects
without Bright Data). `DATABASE_URL=` and `mcp_database_url=` set but empty *in the environment* are the exception to
the empty rule: they force the local database whatever the files say. The `GEO_*` variables (`GEO_CONFIG_DIR`,
`GEO_DATA_DIR`, `GEO_DB`) are read from the environment only, never from a `.env`: they decide which `.env` is read.

## Several instances on one checkout

One core checkout can run several instances locally, each from its own folder laid out like this:

```
<instance>/
  config/     the configuration folder: GEO_CONFIG_DIR=<instance>/config
  .env        the instance's own settings (git-ignored)
  data/       its local data (git-ignored): SQLite database, tick lock, logs, eval runs, MCP call log
```

- **The instance folder** is the parent of `GEO_CONFIG_DIR`, unless that parent is the core checkout itself. With
  `GEO_CONFIG_DIR` unset or pointing at the checkout's own `config/`, and in the Docker image (`/app/config`), there is
  no instance folder: the data folder is the checkout's `data/` and the only `.env` is the checkout's.
- **The data folder** is `GEO_DATA_DIR`, else the instance folder's `data/`, else the checkout's `data/`; the SQLite
  file is `GEO_DB`, else `geo.db` in it. So two instances never open the same local database: the schema has no
  instance dimension, and each instance has its own database, locally as deployed.
- **The settings** come from the environment, then the instance's `.env`, then the checkout's `.env`
  ([Secrets](#secrets)).
  Keys shared by several instances can live in the checkout's `.env` only; an instance's `.env` holds what is its
  own and overrides the rest.
- **Instance-only variables** name a database or a deployment, or are the settings app's passwords, so with an instance
  folder they never come from the checkout's `.env`: `DATABASE_URL`, `RAILWAY_DB`, `mcp_database_url`,
  `mcp_service_database_url`, `mcp_tokens`, `mcp_public_host`, `dashboard_url`, `accounts_database_url`, `editor_database_url`, `google_client_id`,
  `google_client_secret`, `app_password`, `admin_password`
  (`config.INSTANCE_ONLY`). Unset in the instance, they are unset: the local SQLite database in its data folder, a
  settings app with no password. An instance's own scripts read settings through `config.secret()` too, never a `.env`
  by path.
- **A shared key an instance doesn't use:** `<key>=off` in the instance's `.env` ([Secrets](#secrets)).
- **What a run uses:** `python src/config.py --where` prints the configuration, instance and data folders, the
  database (no password), the `.env` files read and, for each setting, where its value comes from (`environment`,
  `instance .env`, `core .env`, `off (<where>)` or `unset`), never the value itself.

Deployed, nothing of this applies: each service has its own variables and its own database
([deployment.md](deployment.md#variables)).
