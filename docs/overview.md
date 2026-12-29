# Project overview

## Purpose

AI Visibility Monitor sends a fixed set of prompts to the main AI engines, stores every answer, and measures:

- whether your brand is named (**visibility**) and how early (**position**);
- which competitors are named alongside it;
- which websites the answers cite, and how often your own sites are among them;
- what the answers and the pages they cite say about your brand (LLM analyses that you define, one folder each in
  the configuration folder's `analyses/`; the page scraper fetches the pages).

Who "your brand" is, which prompts are asked and which analyses run all come from the instance's configuration
([configuration.md](configuration.md)): the code names no brand. Out of scope: AI prompt volumes, AI crawler and
referral data, and engines no scraping service offers ([providers.md](providers.md#which-provider)).

## Pipeline

```
 prompts ──────► 1. Collect ──► 2. Parse ──► 3. LLM analysis of answers
  (Configuration)   Oxylabs        brands,
                    (Bright Data)  sources,       4. Scrape cited pages ──► 5. LLM analysis of pages
                                   organic
                         │             │                  │                        │
                         └─────────── Postgres (DATABASE_URL) or SQLite (data/geo.db) ──┘
                                                          │
                                               6. Streamlit dashboard
```

| Step | Code |
|---|---|
| 1. Collect | `collection/` through `connectors/`, started by `src/tick.py` (by hand: `src/collect.py`) |
| 2. Parse | `extraction/` (raw reply -> answer, sources, organic, products, ads, places), `analysis/` (light analysis: brands, sites, page types, counts) |
| 3. LLM analysis of answers | `tasks/analyse.py` (`analyse_answer`) on the job queue (`src/jobqueue.py`, `tasks/llm.py`, `llm/`), definitions in the configuration folder's `analyses/` |
| 4. Scrape cited pages | `tasks/fetch_page.py` on the job queue, `scraping/` |
| 5. LLM analysis of pages | `tasks/analyse.py` (`analyse_page`), the same analyses |
| 6. Dashboard | `src/app.py`, `dashboard/` (views, queries) |

Paths without `src/` are packages in `src/` ([development.md](development.md#code-layout)).

### 1. Collect

Once a week by default, each active prompt is asked once, from the United States by default (`locations` in
`settings.yaml`), on ChatGPT (with web search), Gemini, Google AI Overviews and Google AI Mode. The answers come through
a scraping service rather than the engines' APIs, so they are what a real user sees, with web search and citations.
**Oxylabs** is the main route; **Bright Data** is the alternative ([providers.md](providers.md#which-provider)). Each
provider has its own **collection**; a provider without a key is skipped. A question is asked again when the provider
fails, up to a few times, and given up after a day without a reply; the collection ends when every question has, and
only then does it count in the figures ([database.md](database.md#reply)).

### 2. Parse

`extraction/` **extracts** each provider's raw reply, which is stored whole and never changes, into an **answer**: the
text (with full-text search), the **sources** of each answer, for Google searches the **organic results**, and the
**products** with their offers, **ads**, **places** and search queries the reply gives. Every source and quote is a row
with its own id, so analyses can point at them, and never changes. After a parser fix the stored replies can be read
again, on request: each gives a new answer, which counts from then on, and the earlier one stays. Then `analysis/` runs
the **light analysis** (`analysis/light.py`, no LLM): the **brand mentions** in order of appearance (your own brands and
your competitors, as name patterns in the `brands` table, which `brands.json` only seeds), each source's domain type and
owner (yours, a competitor's, a third party's; from the `domain_labels` table, seeded from `domain_types.csv`, plus
rules), each page's type (home, product, listing, article, …), and a few counts per answer and page (words, question
headings, pages cited, page age). A page that is fetched gets its own then. Each record keeps the light analysis it got:
after adding a brand or labelling a domain, new answers are read with the change and past ones stay as they are, unless
you ask for them to be read again ([llm_analysis.md](llm_analysis.md#asking-for-the-past-again)).

Sources are kept per page, not per URL: the variants of one URL share a `url_key` and are one page (`pages`, only ever
added to; [database.md](database.md#tables)). Each answer × page row (`sources`) says how the answer used the page,
its role: `cited` (a source mark or a link in the text points at it) or `listed` (the engine only showed or found it),
or unknown when the reply doesn't tell ([database.md](database.md#concepts)). It keeps what the engine said it used:
the passages quoted from the page (Gemini) and the answer text the page backs (Gemini, AI Overviews, AI Mode, and
ChatGPT where a source mark's place in the text is certain). Google organic results are SEO, so they are stored apart,
in `organic_results`. Products, ads and places are stored apart too, with the tracked brands they name: they are never a
source or a mention.

### 3. LLM analysis of answers

Each **analysis** is a folder of the configuration folder's `analyses/` (a YAML with its trigger and models, a prompt, a
JSON schema), switched on per prompt in the database. The queue task `analyse_answer` sends each new answer its trigger
selects (for example, answers naming your brand; told once, with the light analysis, and kept as a mark) to Azure
OpenAI, in a batch or through the sync pool, and stores the checked reply in `outputs` and, flattened,
`analysis_fields`. What an analysis
asks is up to its prompt and schema: typically prominence, sentiment, risks and how the answer presents your brand's
values, with quotes, plus flags on the text search's false matches. Two analyses can run side by side on the same
prompts (e.g. a new model next to the current one), and one of them is the **main analysis** the dashboard reads by
default. Details: [llm_analysis.md](llm_analysis.md).

### 4. Cited pages

The queue task `fetch_page` (`tasks/fetch_page.py`, fetching in `scraping/`) fetches every page that answers cite
(one `pages` row each), once, or again after a set number of days while new collections cite it
([configuration.md](configuration.md#fetching-again)). By hand, `scraper.py --refetch-page` fetches a page again and
`--versions` compares its texts. It tries a plain request first and the Oxylabs Web Scraper API only when a site blocks
it or needs JavaScript; it obeys robots.txt (both are settings,
[configuration.md](configuration.md#proxy-and-robotstxt)), skips social networks and files, and refuses any URL that
points at a private or internal address. Two sites have a method of their own through Oxylabs
([configuration.md](configuration.md#site-methods)): a YouTube video gives its title, description and transcript, a
Reddit thread its post and comments (off by default, since Reddit's robots.txt disallows it). From each page it keeps
the main text as Markdown (trafilatura), its title, dates, outbound links and the tracked brands it names, as a new
version when the text changes. Every version can be traced back to the answers, prompts and quotes that cited it
(`page_context()` in `dashboard/queries/sources.py`).
Details: [development.md](development.md#page-scraper).

### 5. LLM analysis of pages

The queue task `analyse_page` runs the same analyses on the current text of each page that a switched-on prompt's
answers cite (analysed again when its text changes). [llm_analysis.md](llm_analysis.md).

### 6. Database and dashboard

Postgres when `DATABASE_URL` is set (the deployed setup), otherwise SQLite in `data/geo.db`, created on first use
(local development). The tables, their columns and example queries are in [database.md](database.md).

The dashboard (`src/app.py`, `dashboard/`) reads every figure over a window of ISO weeks: a week is the Monday–Sunday
week of the collection's date, the window is 4 weeks by default, and the previous window, the one changes are
measured against, has the same length just before it. Figures come with 95% intervals and a change arrow only when a
change is significant (neither on the two share metrics; their caveats on the Methodology page). When a prompt or an
engine was in only some of the two windows' collections, a line on the Overview page says so, with how many: part of
a change can come from our own set-up. It hides and corrects nothing. The sidebar picks the
provider (one at a time: providers are never mixed in a figure), engines, prompt groups and window, and sets the
**perspective**: your own brands as one, or one of them; it opens on the instance's default perspective
(`settings.yaml`, `perspective`; our brands as one when unset: [configuration.md](configuration.md), "The default perspective"), and
the MCP server uses the same default. Under one brand's perspective "us" is that brand, in every figure and on every
page (Sources, SEO, Actions and the details of a page or an answer included): its own visibility and first mention;
share of voice against the competitors only (your other brands get none); its own branded prompts (those naming it, so
a prompt naming only your main brand is non-branded from a second brand's perspective); our sites are its official
sites, and those of your other brands are a group of their own, "our other brands", neither ours nor a third party's;
a page names us when it names that brand. An LLM analysis's figures show only under a perspective the analysis is
about.

The share of answers citing a site is out of the answers that cite any source. A site is the domain as cited, its
subdomains apart; a page counts once, under its main address, when several addresses lead to it.

On the SEO vs AI page, the share of pages naming us reads a cited page with the text it was cited with, and an organic
result with the text its page has now: no citation records which text it had then. So the organic side of a past week can
move when a page is [fetched again](configuration.md#fetching-again).

- **Start here:** a landing page ("About this project": the aim, how it works, live counts, a map of the pages).
- **Analysis:** **Overview** (KPI strip, what changed in our own set-up, visibility trend with bands, engine × prompt
  group), **Prompts** (prompt × engine grid and the answer inspector), **Perception** (an LLM analysis's report
  settings: headline, also per prompt, tone, risks, strengths, stances; answers and, when the analysis reads them, cited
  pages; the brand description on branded prompts), **Analysis explorer** (any analysis field by field, from its schema,
  on non-branded or branded prompts), **Sources** (owner and site-type mix, top domains and pages, gap matrix, page
  detail), **SEO vs AI**, **Examples** (the raw answers, pages and quotes behind a figure, the figure week by week, CSV;
  the other pages link to it preset) and **Search**. Each LLM field is explained from its analysis's `explain.yaml`.
- **Act:** **Actions** ranks what to do next by fixed rules (`dashboard/queries/actions.py`: pages to get onto, risks to
  counter, your pages to fix or strengthen, prompts where your site should be the source…), each with its evidence, a
  suggested step and the figure that would show it worked, and the rules that are off with the reason. Actions are
  deterministic: SQL rules plus a score, no LLM call. They are computed for the selected window each time, no status is
  stored, and an action's id (a hash of its rule and subject) stays the same across windows.
- **Operations:** **Pipeline** (the core's version, checks, start or pause, collections, source health per engine,
  costs, queue, batches, logs, a download of the logs), **Data quality** (what may skew the figures), **Compare
  analyses** (two LLM analyses of the same items: agreement per field, the disagreements with both quotes, cost per
  item) and **Configuration**: brands (new or changed patterns are tested on the latest 500 answers and 500 page texts
  before saving, showing every text that gains or loses a match), brand candidates (brands the main LLM analysis found
  that no tracked brand matches, with a button to add one), prompts, analyses (and which one is the main analysis),
  domain labels, action settings, the collection schedule (Configuration › Schedule), annotations, downloads of the seed
  files and the change log. Editing needs a name and `admin_password`.
- **About:** **Methodology**, every definition (the same texts as the tooltips). The metric definitions live in one
  place, `src/dashboard/definitions.py`, which feeds both: read them on the Methodology page.

## Running it

The pipeline runs in **ticks**: `src/tick.py`, started every 15 minutes by a cron service from the same image as the
dashboard, does one pass and exits, so nothing has to stay on. A tick opens a collection when its slot comes round
(any number of hours or days, set in Configuration › Schedule, weekly by default); sends the questions waiting, for
the first time or again; stores and reads the replies that are ready; works the **job queue** (`src/jobqueue.py`,
table `jobs`: page fetches and LLM analyses, with retries; Azure can have a monthly limit); and, while LLM batches are
out at Azure or sync LLM jobs are queued, stays up to about 50 minutes to collect them and send the next ones. The
pipeline is started and paused on the dashboard's **Pipeline** page. Details: [deployment.md](deployment.md#the-tick);
costs and the Azure limit: [deployment.md](deployment.md#spending); setup and commands: the [README](../README.md).

**Failures** stay with the item that caused them and are visible on its row (`replies.error`, `jobs.last_error`) and in
the tick's log. A reply the parser can't read is kept, and read after the fix, never bought again. A reply, job or page
that used up its attempts is listed on the Pipeline page and tried again only by hand. An unreachable provider, a
rejected key or a used-up quota leaves the work for a later tick (the Pipeline page shows the last two as alerts, and
Azure out of reach). An engine whose answers keep arriving without their sources, or can't be read, is flagged by
**source health** against its own earlier collections, on the Pipeline, Overview and Sources pages and in the MCP
server's `get_overview` ([deployment.md](deployment.md#the-tick)). The rules:
[development.md](development.md#collection), [development.md](development.md#job-queue).

## Code layout

How `src/` is organised (entry scripts, one package per layer, the import rules that `tests/test_layout.py`
enforces) and how to add a provider or a queue task: [development.md](development.md#code-layout).

## Related documents

- [configuration.md](configuration.md): the configuration folder (brands, prompts, domain labels, analyses,
  settings).
- [database.md](database.md): the database schema.
- [llm_analysis.md](llm_analysis.md): the LLM analyses, their evaluation and the Azure batches.
- [development.md](development.md): code layout, conventions and the rules each package relies on.
- [providers.md](providers.md): Oxylabs, Bright Data and Azure OpenAI.
- [deployment.md](deployment.md): services, the tick, spending, logs and backups.
- [mcp.md](mcp.md): asking an assistant, such as Claude, about the data.
- [accounts.md](accounts.md): people, their roles, signing in, the web app and the assistants they connect.
- [testing.md](testing.md): tests (SQLite and Postgres), CI, pinned dependencies.
