# Configuration

What an instance tracks and how is kept in one **configuration folder**, apart from the code: the code is the same
for every instance, the folder is the instance's own. The folder is `GEO_CONFIG_DIR` (an environment variable;
default `config/` next to `src/`; in the Docker image `/app/config`).

## The folder

| Path | What it holds | Without it |
|---|---|---|
| `brands.json` | seed of the `brands` table: `{name: {kind, patterns}}` ([database.md](database.md#tables)) | no brands until added in Configuration |
| `prompts.csv` | seed of the `prompts` table and the analyses switched on per prompt | no prompts until added in Configuration |
| `domain_types.csv` | seed of `domain_labels`: a domain's type and owner brand | domains are typed by the built-in rules only |
| `analyses/<name>/` | the LLM analyses, one folder each ([llm_analysis.md](llm_analysis.md)); a new one starts from [`templates/analysis/`](../templates/analysis/README.md) | no LLM analysis |
| `settings.yaml` | overrides of the settings in `src/config.py` (below) | the code's defaults |

The seed files fill **empty** tables only, at the first start: after that the database is the source of truth, edited
in the dashboard's Configuration page, and the files are its download format (Configuration › Downloads). Analysis
folders are loaded at every start: a changed folder becomes a new version of its analysis.

Every file is optional: an instance can start from an empty folder and be set up entirely in the dashboard.

**Who "we" are comes from the configuration only.** Our brands are those of kind `own` or `own_property`; our sites
are the domains labelled `official` with one of our brands as owner (subdomains included): they give "links to us"
on a cited page and every "Our brands" figure. The code names no brand, site or place of any instance; an instance
can check that against its own names (testing.md, [Test data](testing.md#test-data)).

## `settings.yaml`

Each top-level key names a setting of `src/config.py` in lower case and overrides it:

- a mapping merges key by key (a nested mapping too), so only what differs needs writing;
- anything else (a list, a number, a text) replaces the default;
- an unknown setting, or a provider or task the code doesn't have, stops the start with an error naming it.

The settings that can be overridden: `locations`, `samples_per_prompt`, `max_attempts`, `engines`, `providers`,
`schedule`, `tick`, `tasks`, `scraper`, `llm_models`, `llm_batch`, `llm_prices`, `llm_sync`. What each means is in
the comments of `src/config.py`.

```yaml
locations: [GB]                   # the engines answer as users in the United Kingdom

tasks:
  analyse_answer:
    batch_models: [gpt-4.1-mini-batch-eu]    # your Azure deployment names; each must start with
    sync_models: [gpt-4.1-mini-eu]           # a key of llm_models (gpt-5, gpt-6, gpt-4.1), or add one there
  analyse_page:
    batch_models: [gpt-4.1-mini-batch-eu]
    sync_models: [gpt-4.1-mini-eu]

scraper:
  since: "2026-01-15"             # only pages cited by answers from runs on or after this date
```

## Secrets

API keys and the database URL are not configuration: they are environment variables (or the `.env` file next to
`src/`), listed in `.env.example`.
