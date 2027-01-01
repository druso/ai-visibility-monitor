# AI Visibility Monitor

Tracks how AI assistants (ChatGPT, Gemini, Google AI Overviews, Google AI Mode) talk about your brand and its
competitors.

On a schedule (weekly by default) it asks each engine a fixed set of prompts through a scraping service, stores every
answer with its sources and Google's organic results, and measures whether your brand is named, how early, next to which
competitors, and which websites are cited. It fetches the cited pages and runs LLM analyses, which you define, on the
answers and pages to see what they say about you. A web app shows the results on dashboards and ranks what to do next; an MCP
server lets Claude and other assistants answer questions on the same figures; a settings app holds the configuration and
runs the pipeline. How it works: [overview.md](docs/overview.md).

## Engines and providers

| | |
|---|---|
| Engines | ChatGPT (with web search), Gemini, Google AI Overviews, Google AI Mode |
| Answers | collected through a scraping service, so they are what a real user sees, with citations: **Oxylabs** (the main route) or **Bright Data** ([providers.md](docs/providers.md)) |
| Cited pages | fetched directly, or through the Oxylabs Web Scraper API when a site blocks a plain request; YouTube videos (transcripts) and, if turned on, Reddit threads through Oxylabs |
| LLM analyses | **Azure OpenAI** (Batch API and a sync pool) |
| Storage | Postgres, or SQLite for local development |

## Layout

```
src/               the code: entry scripts at the top, one package per layer (development.md, "Code layout")
tests/             pytest, on SQLite and Postgres (testing.md)
tools/             writes the design pages of the web app (design.md)
scripts/           the maintainer's checks: releases, brand neutrality (testing.md)
templates/         the starting point of a new LLM analysis (templates/analysis/README.md)
config/            not shipped: the default place of your configuration folder (GEO_CONFIG_DIR; configuration.md)
data/              local only (git-ignored): the SQLite database, the tick lock, the local MCP call log, eval runs
                   (an instance folder's own data/ when GEO_CONFIG_DIR names one; configuration.md)
docs/              how the project works, one doc per topic
```

## Quick start

**With Docker.** `docker-compose.yml` runs the web app, the settings app and a tick every 15 minutes:

```bash
cp .env.example .env          # then fill in the keys
mkdir -p data config          # the image runs as uid 1000: create the mounted folders yourself
docker compose up -d --build  # web app on http://127.0.0.1:8000, settings app on http://localhost:8501
docker compose exec settings python src/people.py add-admin USERNAME   # the first admin of the web app: prints a password
```

**In a local venv:**

```bash
python3.12 -m venv .venv                                            # the container's Python
.venv/bin/pip install -r requirements-dev.txt -c constraints.txt    # the tested versions, plus pytest
cp .env.example .env                                                # then fill in the keys, and mcp_public_host=127.0.0.1:8000
.venv/bin/streamlit run src/app.py                                  # settings app on http://localhost:8501
.venv/bin/python src/people.py add-admin USERNAME                   # the first admin of the web app: prints a password
.venv/bin/python src/mcp_server.py --http                           # web app on http://127.0.0.1:8000
```

`.env` is never committed; [.env.example](.env.example) says what each variable is for. Without `DATABASE_URL` the
code uses a local SQLite database, `data/geo.db`, created on first use. One checkout can run several instances, each
from a folder of its own with `config/`, `.env` and `data/`: `GEO_CONFIG_DIR=<instance>/config` selects one, and
`python src/config.py --where` shows what a run uses
([configuration.md](docs/configuration.md#several-instances-on-one-checkout)).

**Setting up an instance.** A fresh instance starts from an empty configuration folder and empty tables. On the
settings app's **Configuration** page, add your brands (your own as kind `own` or `own_property`, then your
competitors, each with its name patterns), your prompts, your domain labels (which sites are yours), and switch the
LLM analyses on for the prompts they should read; a new analysis is a folder written from
[templates/analysis/](templates/analysis/README.md), read in by the next tick, or at once with
`python src/llm_analysis.py --list` (no API calls). Then check the
**Pipeline** page: Start needs Postgres, the keys, brands and prompts
([deployment.md](docs/deployment.md#the-tick)). A complete configuration folder to read as an example is the
test suite's own, for a fictional estate with gardens: [tests/config/](tests/config).

## Configuration folder

What an instance tracks (brands, prompts, site types and labels, LLM analyses, the schedule) lives in its database,
edited on the Configuration page. Files bring it in and take it out: they are in one folder apart from the code,
`GEO_CONFIG_DIR`, with `settings.yaml`, the overrides of the deployment's settings; every file is optional. Keep it in its own repository and point `GEO_CONFIG_DIR` at it, or build an
image `FROM` this one that copies it to `/app/config`: [configuration.md](docs/configuration.md).

## Commands

```bash
.venv/bin/streamlit run src/app.py             # settings app on http://localhost:8501
.venv/bin/python src/tick.py --dry-run         # what the next tick would do; no API calls (deployment.md, "The tick")
.venv/bin/python src/collect.py --dry-run      # what a collection would do and cost; without it, collect now
.venv/bin/python src/redo.py light --dry-run   # the past read again with today's brands and labels (llm_analysis.md)
.venv/bin/python src/check_config.py           # is the configuration folder valid? every problem (configuration.md)
.venv/bin/python src/configuration.py compare  # where the files and the database differ; import, export (configuration.md)
.venv/bin/python src/llm_analysis.py --status  # LLM analyses: queue, tokens, batches (llm_analysis.md)
.venv/bin/python src/scraper.py --status       # cited pages: fetch progress (development.md, "Page scraper")
.venv/bin/python src/mcp_server.py --http      # the web app and the MCP server on http://127.0.0.1:8000 (mcp.md)
.venv/bin/python src/mcp_server.py --check     # the MCP server's start-up checks (mcp.md)
.venv/bin/python src/people.py list            # who may sign in to the web app; also the first admin (accounts.md)
.venv/bin/pytest                               # tests on SQLite; on Postgres too: testing.md
```

Each script's `--help` lists its options. A command that spends money (`collect.py`, `tick.py` while the pipeline is
on or with `--force`, the scraper's Oxylabs route, LLM batches) uses the keys in `.env`: never run one against a
database a deployed tick is working, or with the keys it uses. The pipeline can't be started on the local SQLite
database: Start needs Postgres ([deployment.md](docs/deployment.md#the-tick)).

## Deployment

Three services from the same image, plus Postgres: the settings app, a tick every 15 minutes that does all the work
(collection, page fetches, LLM analyses) and the MCP server, which also serves the web app. Nothing has to stay on: the
settings app and the MCP server can sleep when idle. The pipeline runs only once started on the settings app's Pipeline page. Services, variables, the
tick, spending, deploy checks, logs and backups, with Railway as a worked example:
[deployment.md](docs/deployment.md).

## Documentation

| | |
|---|---|
| [overview.md](docs/overview.md) | What it measures, the pipeline step by step, the ways to read the results |
| [configuration.md](docs/configuration.md) | What an instance tracks: files and database, importing and exporting, `settings.yaml` |
| [database.md](docs/database.md) | What every object is, tables and columns, light analysis, example queries |
| [llm_analysis.md](docs/llm_analysis.md) | LLM analyses: definitions, the queue, Azure batches and the sync pool, evaluation |
| [providers.md](docs/providers.md) | Oxylabs, Bright Data and Azure OpenAI: APIs, payloads, quirks |
| [deployment.md](docs/deployment.md) | Services, variables, the tick, spending, logs, backups, known limits |
| [development.md](docs/development.md) | Code layout, conventions and the rules each package relies on |
| [testing.md](docs/testing.md) | Tests on SQLite and Postgres, release checks, brand neutrality, CI, pinned dependencies |
| [mcp.md](docs/mcp.md) | The read-only MCP server: using it, running it, its database roles |
| [dashboards.md](docs/dashboards.md) | The dashboards of the web app and the modules they are made of |
| [design.md](docs/design.md) | How the web app's pages are built: components, kinds of page, the design pages |
| [accounts.md](docs/accounts.md) | People and their roles, signing in, connected assistants, the Google client, the first admin, what is stored |
| [templates/analysis/README.md](templates/analysis/README.md) | How to write an LLM analysis |

## Licence

AI Visibility Monitor is free software under the GNU Affero General Public License v3.0: see [LICENSE](LICENSE).
Contributions are accepted under the contributor licence agreement in CONTRIBUTING.md.
