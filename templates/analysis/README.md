# Writing an analysis

An analysis is an LLM request run on the answers (and the web pages they cite) that its trigger selects, for the
prompts that have it switched on. Each one is a folder of the configuration's `analyses/`
([configuration.md](../../docs/configuration.md)): copy this folder there, rename the copy (lowercase letters, digits
and `_`; the folder name is the analysis name), and edit its files. Folders starting with `_` are not loaded.
How the pipeline runs them: [docs/llm_analysis.md](../../docs/llm_analysis.md).

| File | What it is |
|---|---|
| `analysis.yaml` | when it runs, on what, with which models, and the message sent per item |
| `prompt.md` | the system prompt: the role, then what to return field by field, then the rules for quotes |
| `schema.json` | the JSON schema the reply must match (strict structured output) |
| `views.sql` (optional) | SQL views over its results, created on load, e.g. one row per result with a column per field |
| `explain.yaml` (optional) | what each field and value means, for the dashboard's explanations; seeds the setting `explain.<name>` |
| `report.yaml` (optional) | which fields and values the dashboard's pages and action rules read; seeds the setting `report.<name>` |
| `eval/` (optional) | eval cases: `cases.yaml` (its header lists the kinds of expectation), the texts in `cases/`, prompt drafts in `variants/` ([eval/README.md](eval/README.md), [llm_analysis.md](../../docs/llm_analysis.md#evaluation)) |

Only `analysis.yaml`, `prompt.md`, `schema.json` and `views.sql` are loaded as the analysis; `explain.yaml` and
`report.yaml` seed their settings only in a database that lacks them (then they are edited in the app and downloaded
back), and `eval/` is never loaded.

**One subject per analysis.** Ask about one brand (or one question) per request: asking about every tracked brand in
one request made the model drop brands from its reply. Another brand is another analysis.

## `analysis.yaml`

| Key | Required | What |
|---|---|---|
| `description` | no | one line, for `--list` and the app |
| `applies_to` | yes | `[answer]`, `[page]` or `[answer, page]` |
| `trigger` | yes | `always`, or conditions that must all hold (below) |
| `stopper` | no | conditions of which any one stops it (same kinds as `trigger`) |
| `models` | no | `batch:` and `sync:` lists of Azure deployment names, one per attempt (a retry uses the next, the last is reused); default `config.TASKS["analyse_answer" / "analyse_page"]`. Each must match a `config.LLM_MODELS` prefix. With only `sync:` (a model with no batch deployment, e.g. `gpt-6-luna-global-standard`) the analysis runs sync, through a pool of parallel requests ([llm_analysis.md](../../docs/llm_analysis.md#on-the-queue)) |
| `quote_fields` | no | paths of fields that quote the content, e.g. `[risks.quote, values.*.quote]` (dots between levels; a list is gone through item by item; `*` = every key of an object). Each quote is checked against the content (below); a reply that fails is sent back with the reason |
| `false_match_field` | no | a top-level list of strings in the schema where the model lists the found brands the content uses for something else; only an alert, confirmed by hand on Data quality ([llm_analysis.md](../../docs/llm_analysis.md#results)) |
| `message` | yes | the user message, one template per item type in `applies_to` |

Condition kinds (`trigger` and `stopper`):

- `brands: [<names>]`: any of these brands is found by the text search (names of the `brands` table, edited in the
  app's Configuration › Brands, each with its patterns; `brands.json` only seeds an empty table; the lookup writes
  `mentions` for answers and `page_mentions` for pages).

**The quote check** (`src/llm/checks.py`): every quote must be the content's own words, matched in order; the rule is in
[llm_analysis.md](../../docs/llm_analysis.md#on-the-queue).

New kinds (prompt groups, engines, page types, domain types, a regex on the text) are one function each in
`src/llm/triggers.py`.

## `report.yaml`

The core knows none of your fields by name: `report.yaml` says which it reads, and what isn't there is off, which the page
says ([llm_analysis.md](../../docs/llm_analysis.md#what-the-core-reads-in-an-analysis)). Every section is optional:

| Section | Keys | What |
|---|---|---|
| `headline` | `field`, `value`; optional `label`, `weak` | a top-level field with fixed values and the value whose rate leads (also shown per prompt); `weak`: the values that make a third-party page worth lifting (Actions) |
| `tone` | `field` | another top-level field with fixed values |
| `risks`, `strengths` | `field`, `enum`; optional `quote` | a list of objects, the key with fixed values and the one with the quote: the share of items with each value, with its quotes; a page with `risks` is one to answer (Actions) |
| `stances` | `field`; optional `weak` | an object of objects with fixed values, one per value of yours; `weak`: those that a page of yours should not have (Actions) |
| `missed_brands_field` | (a text, beside the sections) | a top-level list of texts (items of type `string` only, not null): the brands the content names that the text search missed (Configuration › Brands, "Brand candidates") |

`weak` is always a list; `weak: []` means that none is, on purpose. YAML reads a bare `no`, `yes`, `on` or `off` as true
or false: put such a value in quotes (`weak: ["no"]`). `src/check_config.py` and the app compare the report with the
schema.

## Template variables

`{{name}}` in `prompt.md`, the `message` templates and `schema.json` is replaced per item. Every one must exist for
each item type in `applies_to`, or the analysis doesn't load.

| Variable | Answer | Page |
|---|---|---|
| `content` | the answer (Markdown) | the page's main text, cut at 40,000 characters on a paragraph, "[cut]" |
| `question`, `engine`, `provider`, `run_date` | the prompt, the engine, the provider, the collection's date | — |
| `url`, `title`, `published`, `domain`, `domain_type` | — | the page's URL, title, publication date ("no date"), domain and its type |
| `brands_found` | tracked brands found, in order, joined with ", " ("none") | same, in the page |
| `brands_found_list` | the same as a list: in the schema, an `enum` | same |

## Schema rules

- Strict mode: every object has `"additionalProperties": false` and lists every property in `required`.
- Shape: top-level fields are scalars, lists of scalars, objects or lists of objects; an object holds scalars, lists of
  scalars or objects of scalars. No deeper: it keeps storage (`analysis_fields`) and queries simple, and small models
  reliable.
- A placeholder in the schema is a whole string, e.g. `"enum": "{{brands_found_list}}"`, replaced by the value (a
  list). When an item has no brands found, the empty enum is dropped and its list gets `maxItems: 0`.
- Prefer scoring every option (each value `positive` / `negative` / `none`) over "list the ones that apply", and an
  enum built per request over a prompt rule: both made fields more reliable in our tests.

## Test it

`--item` loads the folders into the database it runs against (a draft becomes the current version there), so run it
on a scratch database, never production: a restored export
([deployment.md](../../docs/deployment.md#logs-and-backups)).

```bash
python src/llm_analysis.py --list                                   # loads the folder; a bad file fails with its reason
python src/llm_analysis.py --analysis my_analysis --item 3087        # one sync request on answer 3087, printed, not stored
python src/llm_analysis.py --analysis my_analysis --item p1120       # ... on page text 1120
```

To score a prompt on a fixed set of hard cases, replace the two example cases in `eval/`
([eval/README.md](eval/README.md)) and run
`python src/llm_analysis.py --eval my_analysis [--variant <draft folder> ...]` (no database: every case is sent as
production would, 3 times; the report compares the variants). How cases are written, how the eval runs and gates a
change: [llm_analysis.md](../../docs/llm_analysis.md#evaluation).

## Switch it on

```bash
python src/llm_analysis.py --analysis my_analysis --switch on --prompts all      # or 1-25,48; from today on
python src/llm_analysis.py --analysis my_analysis --backfill --from 2026-11-01   # earlier items, and failed or older-version ones
```

Or in the app: Configuration › Analyses (switches and backfill requests; the tick queues a requested backfill). Switches
are forward only: a prompt switched on is analysed from that day's collections on; earlier answers need a backfill. New
prompts get the analyses in their `analyses` column of `prompts.csv` when they are first added; after that the switches
live in the database (`prompt_analyses`).

## Changing it

Any change to the YAML (other than comments), the prompt or the schema is a new version, loaded on the next `rebuild.py
analyses`, tick or `llm_analysis.py` run (or saved from the app's Configuration › Analyses). With `reanalyse` on, every
change costs a full re-analysis ([llm_analysis.md](../../docs/llm_analysis.md#on-the-queue)). A view change
(`views.sql`) is not a new version.

The dashboard labels each figure of a new version "not yet evaluated" until an eval run of that version is published
(`llm_analysis.py --eval <name> --publish <run folder>`): run the eval before a change goes live
([llm_analysis.md](../../docs/llm_analysis.md#evaluation)).
