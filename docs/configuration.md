# Configuration

What an instance tracks and how is kept in one **configuration folder**, apart from the code: the code is the same
for every instance, the folder is the instance's own. The folder is `GEO_CONFIG_DIR` (an environment variable;
default `config/` next to `src/`; in the Docker image `/app/config`).

## The folder

| Path | What it holds | Without it |
|---|---|---|
| `brands.json` | seed of the `brands` table: `{name: {kind, patterns}}` ([database.md](database.md#tables)) | no brands until added in Configuration |
| `prompts.csv` | seed of the `prompts` table and the analyses switched on per prompt; one row per prompt, no number or text twice | no prompts until added in Configuration |
| `domain_types.csv` | seed of `domain_labels`: a domain's type and owner brand | domains are typed by the built-in rules only |
| `analyses/<name>/` | the LLM analyses, one folder each ([llm_analysis.md](llm_analysis.md)); a new one starts from [`templates/analysis/`](../templates/analysis/README.md) | no LLM analysis |
| `settings.yaml` | overrides of the settings in `src/config.py`, and the instance's [site types](#site-types) and [page-type words](#page-type-words) (below) | the code's defaults |

The seed files fill **empty** tables only, at the first start: after that the database is the source of truth, edited
in the dashboard's Configuration page, and the files are its download format (Configuration › Downloads). A changed
`domain_types.csv` can be [applied to a running database](#applying-the-labels-file). Analysis
folders are loaded at every start: a changed folder becomes a new version of its analysis.

Every file is optional: an instance can start from an empty folder and be set up entirely in the dashboard.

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

- **What it checks:** the brands and their patterns; every row of the two CSV files; every setting, nested names and
  kinds of value included; each analysis's definition, that its `report.yaml` names fields and values of its schema, and
  that its eval cases load, fit the schema and build a request.
- **Warnings** are what the core ignores: a file or a report section it doesn't know (maybe misspelt), an eval
  expectation for a value the schema lacks. Without a `brands.json` (an instance set up in the app) one says that the
  brands other files name aren't checked.
- **Its limits:** of an analysis's definition it shows the first problem only; the SQL of a `views.sql` isn't run (the
  tick names one that the database refuses, and keeps the versions in use); what depends on a file that can't be read
  isn't checked; and it reads the folder, not what was edited in the app since.

### A folder with a problem

The seed applies the same rules, and checks every file it needs before it writes anything:

| Database | Bad file | What happens |
|---|---|---|
| Fresh (no brands and no prompts) | a seed file, `report.yaml`, `explain.yaml` | nothing is written: the tick lists every problem and exits with 1, the dashboard shows them |
| In use | one whose table has rows, or whose setting is stored | it isn't read |
| In use | one whose table is empty, or whose setting isn't stored | it isn't loaded, a printed line names it, and the service goes on |
| Any | an analysis's definition or its `views.sql` | the tick names it and keeps the version in use |
| Any | `settings.yaml` | every service stops at its start, listing every problem: running without it could ignore a spending limit or robots.txt |

**Who "we" are comes from the configuration only.** Our brands are those of kind `own` or `own_property`; our sites
are the domains labelled `official` with one of our brands as owner (their subdomains too, but for one with a label of
its own): they give "links to us"
on a cited page and every "Our brands" figure. Read from one brand's perspective, "we" are that brand and its sites,
and the sites of our other brands are shown as "our other brands": label each official site with the brand it belongs
to. The code names no brand, site or place of any instance; an instance
can check that against its own names (testing.md, [Test data](testing.md#test-data)).

**The default perspective.** The dashboard and the MCP server read "us" as our brands as one, unless `settings.yaml`
sets `perspective` to one of our brands (kind `own` or `own_property`): then they open on that brand's perspective
([overview.md](overview.md), "perspective"). Readers can still switch, to our brands as one too (in the MCP server,
`perspective: "Our brands"`). Set it when one of your tracked brands must not count as "us" by default, e.g. a sister
brand tracked to be told apart. The name is checked when figures are read: a name that is no brand, or a competitor,
shows its error on the dashboard's data pages and as the MCP tools' error, rather than figures under an unintended
"us". A rename in Configuration is followed; deleting the
brand, or making it a competitor, is refused while `settings.yaml` names it. **After a rename,** commit together the new
name in `settings.yaml` and the `brands.json` and `domain_types.csv` downloaded from Configuration › Downloads (and the
analyses whose trigger names the brand): the files must agree, or [the check](#checking-the-folder) fails the build.

## `settings.yaml`

Each top-level key names a setting of `src/config.py` in lower case and overrides it:

- a mapping merges key by key (a nested mapping too), so only what differs needs writing;
- anything else (a list, a number, a text) replaces the default;
- an unknown name, at any depth, or a value of another kind than the setting takes stops the start, and
  [the check](#checking-the-folder), with a line for each. In `llm_models`, `llm_prices`, `llm_batch.enqueued_tokens`,
  `llm_sync.workers`, `scraper.domain_routes`, `scraper.refetch_domains` and `domain_types` the names are yours.

The settings that can be overridden: `locations`, `samples_per_prompt`, `max_attempts`, `engines`, `perspective`,
`provider_prices`, `schedule`, `tick`, `tasks`, `scraper`, `redirects`, `llm_models`, `llm_batch`, `llm_sync`, `llm_prices`,
`llm_monthly_limit_usd` ([Spending](deployment.md#spending)), `domain_types`, `page_words`. What each
means is in the comments of `src/config.py`.

- **`locations`** takes one country, as a list: `[GB]`. The engines answer as users there. More than one is refused: no
  figure tells countries apart, so they would be added up. Changing it later mixes both countries in one trend.
- **`schedule`** is when collections open ([Schedule](#schedule)).
- **`tasks.<task>.backoff_s`**: the seconds a job waits after its first failed try, doubled after each further one (1800
  for the LLM tasks: [llm_analysis.md](llm_analysis.md#on-the-queue)); **`max_attempts`**: its tries, the first included.

```yaml
locations: [GB]                   # the engines answer as users in the United Kingdom
llm_monthly_limit_usd: 10         # what the LLM analyses may spend on Azure a month (default: no limit)
perspective: My Brand             # the dashboard and the MCP server open on this brand of ours (default: all ours as one)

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
- **The app wins.** Configuration › Schedule sets both, and what is saved there (the stored start included) is used
  instead of this file: afterwards change it there. Before saving, the page says when the next collection would open.
  What was stored meanwhile by a tick or another editor isn't overwritten: the page shows it and asks to look again.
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
- **A type that isn't declared** is refused in `domain_types.csv` and in Configuration › Domain labels. One that the
  database already has is kept: its sites are third parties in the group `other`, without a role, and every start, the
  tick's summary and Configuration › Domain labels name it with its number of labels.
- **A changed declaration** applies at the next start of each service: a type's group to every figure, its role to new
  answers. `python src/redo.py light` applies it to the past ones ([database.md](database.md#light-analysis)).

**To rename or replace a type,** change it in `settings.yaml` and in `domain_types.csv`, deploy, then apply the file:

#### Applying the labels file

`src/labels.py` brings a database that already has labels up to `domain_types.csv`, through the same checks and change
log as the Configuration page:

```bash
python src/labels.py --dry-run --changed                # what it would add and change
python src/labels.py --editor "Data team"               # adds the domains without a label
python src/labels.py --editor "Data team" --changed     # and gives the others the file's type, brand and note
```

`--changed` overwrites what was edited in the app since the file was downloaded: read the dry run first. Labels that are
only in the database are never touched.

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
word YAML reads as something else (`on`, `no`) needs quotes. A change applies as one of the types does.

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
  they were read with. One figure reads a page's current text for past weeks too: the organic side of the pages naming us
  ([overview.md](overview.md), SEO vs AI).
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
- **Instance-only variables** name a database or a deployment, or are the dashboard's passwords, so with an instance
  folder they never come from the checkout's `.env`: `DATABASE_URL`, `RAILWAY_DB`, `mcp_database_url`,
  `mcp_service_database_url`, `mcp_tokens`, `mcp_public_host`, `accounts_database_url`, `google_client_id`,
  `google_client_secret`, `app_password`, `admin_password`
  (`config.INSTANCE_ONLY`). Unset in the instance, they are unset: the local SQLite database in its data folder, a
  dashboard with no password. An instance's own scripts read settings through `config.secret()` too, never a `.env`
  by path.
- **A shared key an instance doesn't use:** `<key>=off` in the instance's `.env` ([Secrets](#secrets)).
- **What a run uses:** `python src/config.py --where` prints the configuration, instance and data folders, the
  database (no password), the `.env` files read and, for each setting, where its value comes from (`environment`,
  `instance .env`, `core .env`, `off (<where>)` or `unset`), never the value itself.

Deployed, nothing of this applies: each service has its own variables and its own database
([deployment.md](deployment.md#variables)).
