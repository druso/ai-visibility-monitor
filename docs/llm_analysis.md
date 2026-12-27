# LLM analysis

Any number of **analyses** run on the collected answers and on the web pages they cite, through Azure OpenAI. Each
one is a folder of the configuration's `analyses/` ([configuration.md](configuration.md)): when it runs (its trigger), what it asks (a prompt and a message
template), what it must return (a JSON schema), with which models. A typical main analysis asks how the content presents your brand: whether it is the key thing or
one of many, the tone, soft risks, how the content carries your brand's values (each with a quote), and whether the
text search's brand matches are real, tuned on its [eval cases](#evaluation). Analyses are optional: with none (no `analyses/` folder, or none switched on),
the pipeline collects and the dashboard shows the text-search figures, and the Pipeline page only warns. How to write one:
[`templates/analysis/README.md`](../templates/analysis/README.md). How the code is organised:
[development.md](development.md#llm-analyses).

## What runs on what

- **Definitions.** `rebuild.py analyses` (also each tick and each `llm_analysis.py` run) loads
  every folder of `analyses/` (not `_…`) into the `analyses` table, after validating it (`llm/definitions.py`): known
  keys, trigger kinds and brands, placeholders, strict-mode schema, the shape rule, quote paths. A folder whose
  content is not yet a version becomes a new, current version (version = hash of the parsed YAML, prompt and schema,
  so YAML comments don't count). A prompt saved in the app (Configuration › Analyses) is hashed the same way: content
  already known as a version (even an old one) only becomes current again. A bad folder is reported and the previous
  versions stay in use.
- **Trigger and stopper** (`llm/triggers.py`): `trigger: always`, or conditions that must all hold; an optional
  `stopper`, of which any one condition vetoes it. One condition kind exists: `brands` (any of these tracked brand
  names, from the `brands` table, found by the text search, in `mentions` / `page_mentions`); a new kind is one
  function pair there.
- **Switches per prompt** (`prompt_analyses`): an analysis is asked only of what comes in for the prompts that have it
  on. A switch acts forward only: it adds and removes no mark. `prompts.csv`'s `analyses` column seeds the switches only
  of prompts inserted for the first time; after that the table is edited in the app (Configuration) or with
  `llm_analysis.py --switch`. The change log says when each was switched on.
- **Marks** (`storage/marks.py`, table `marks`: one per analysis × answer or page text). `mark()` is the only place that
  evaluates a trigger and a stopper. It runs right after the light analysis of the records it is given, in the same
  transaction, and writes on each mark whether the analysis is **needed** and which version is **wanted**. The queue,
  the figures, the captions, Data quality, the Pipeline page, the retries and the MCP server read what it wrote (the
  views `current_outputs` and `mark_states`), so they count the same records.

| What happens | What the mark becomes |
|---|---|
| a new answer (its reply read for the first time), its prompt switched on, the trigger selects it | needed, in the current version |
| a page text cited for the first time by an answer of such a prompt (at least `SCRAPER["min_words"]` words; a citation of an alias counts for its page's text) | the same |
| the text is cited again, by a later collection than any that asked for it (`marks.collection_id`) | wants the current version from then on, and waits for no request any more |
| the light analysis is made again, a false match is confirmed or withdrawn | only `needed` is worked out again, by the trigger of the version wanted; a record without a mark gets none |
| a reply read again by a newer parser | the earlier answer is no longer needed; the new one gets no mark, nor does the text of a page that only the new one cites |
| a new version, an earlier version made current again, a switch, a brand or label edit | nothing |

So nothing that was collected before is ever paid for by a change of the set-up: it is asked for by what comes in, or on
purpose. A new version takes effect with the next answers read and the texts cited again.

- **Which output counts.** A record keeps one output per version (`outputs`). The figures read, for each mark still
  needed, the output of the version set by hand (`--pin`), else that of the version made current last among those it has
  (`analyses.current_since`, a time that is never the same for two versions). Making an earlier version current again
  brings its outputs back at once and asks for nothing. A record whose output is of an earlier version than the one it
  wants is counted with it meanwhile, and the coverage line says how many are.
- **Out of step.** An output keeps the hash of what its request was filled from (`input_hash`: only the variables that
  its version's prompt, message or schema names). Once the record gives something else (its text read again, a brand
  added that the prompt lists), the output is marked `out_of_step`: it still counts, the captions and Data quality say
  how many there are, and nothing is asked again by itself. When the record gives again what was sent, it is in step
  again.

## On the queue

Two queue tasks (`tasks/analyse.py`, machinery in `tasks/llm.py`): `analyse_answer` and `analyse_page`, one job per mark
and version (job key: the mark's id; job version: the analysis's). Each run's sweep queues the marks that are **due**:
needed, with no output and no job of the version wanted, and not waiting for a request's OK. Those of new records are
worked before those of a request. Marks are worked while their collection is still under way; the figures read them once
it has ended. A queued job whose mark is no longer needed, or wants another version, is `skipped`, and queued again if
it becomes due again; one already sent is stored all the same, since it was paid for. Jobs of several versions run next
to each other, each in its version's mode. Each job keeps its tokens and their cost in USD (a job queued again by hand
adds to its row, dated by its last run); `llm_monthly_limit_usd` caps both tasks together per month, counted on the jobs
updated that month: once reached, they wait for the next month ([deployment.md](deployment.md#spending)).

An output is stored while its record is held (`false_matches.hold()`), with the light version and the `input_hash` of
the request as it was sent: if the record changed while a batch was out, the output is stored and is out of step. A
batch's reply is checked against the request it answers, so a brand edited meanwhile rejects no reply. A collected batch
is committed job by job: a run killed in the middle keeps what it stored, and the next one takes the rest.

Each request is the analysis's prompt as system message and its message template for the item type, both filled
from the item's **context** (`{{content}}`, `{{question}}`, `{{brands_found}}`, …; list in the template README), and
its schema with the per-item enum filled (`{{brands_found_list}}`), as strict structured output. A page is sent whole,
cut only past 40,000 characters (on a paragraph, marked "[cut]"): prominence is judged on the whole page, and sending
windows around the mentions would change the input the eval measured.

**Batch or sync, per analysis.** An analysis whose `models` has `sync` and no `batch` runs **sync** (a model deployed
only as Global Standard, such as `gpt-6-luna-global-standard`); every other analysis runs on the task's mode
(`config.TASKS[...]["mode"]`: batch). A sync-only analysis never falls back to the task's batch models. Each run of a
task works its batch analyses first, then its sync ones; the jobs of both share only the task name.

**Batch** (24 h window): each tick polls the open Azure batches of each task (and collects the finished ones: output
and error files matched to jobs by `custom_id` = `job-<id>-<attempt>`, files then deleted on Azure), then submits the
queued jobs as one batch file per model.

**Sync** runs through a pool of parallel requests (`jobqueue.work_pool()`, `tasks/llm.py`). The worker threads only
call Azure; the main thread claims, builds the requests, checks and stores the replies, on its one database
connection. It claims one job per free slot, so nothing sits claimed but not started, and stops claiming at the
deadline, the task's limit, the monthly limit, or an empty queue; then it finishes the requests in flight (each bounded by the
client's 180 s timeout). The pool's size is `config.LLM_SYNC["workers"]` for the analysis's first sync deployment
(`gpt-6-luna-global-standard`: 8; others 4). The pool works one task at a time (answers, then pages), so a deployment
never sees two pools. `llm_analysis.py --sync` sends every analysis's jobs through the pool, batch ones on their sync
models (tests); `--workers N` sets the size (1: one request at a time).

**Rate limits (HTTP 429).** A sync deployment allows so many tokens and requests a minute
(`gpt-6-luna-global-standard`: 250K tokens and 250 requests; the `x-ratelimit-*` headers say so). The client retries a
429 three times itself (honouring `retry-after`); one that still comes through waits in the worker
(`LLM_SYNC["rate_waits"]`: 15, 30, 60, 120 s) without using an attempt. Still refused, or with no time left before the
deadline for the next wait, the job goes back to the queue without using an attempt and the pool halves; after
`LLM_SYNC["grow_after"]` (20) successes in a row it grows by one again, up to its size. A refusal at a pool of 1, or
for lack of time, ends the claiming for that run. The tick's summary counts the waits (`rate waits`), the released
jobs and the smallest size reached (`pool lowest`). Measured on `gpt-6-luna-global-standard`: a request takes about
9 s (p90 13–18 s); 8 at a time ran about 80 answers a minute (~3.6k input and 0.5k output tokens each, reasoning
included) with no refusal. A week at ~500 prompts (~1,800 answers, 2,000–4,000 pages) is then one or two ticks'
drains ([deployment.md](deployment.md#the-tick)). Tokens are stored per job, as in batch; a sync request has no
`llm_batches` row.

**Azure's enqueued-token limit.** A global batch deployment holds at most so many input tokens in batches that have
not ended (`gpt-4.1-mini-global-batch`: 250K), whichever task sent them; a batch counts until it reaches a terminal
status (`completed`, `failed`, `expired`, `cancelled`), a submission over the limit is refused
(`token_limit_exceeded`), and Azure has no call to ask how much room is left. So each submission takes, in queue
order, only the jobs that fit in our ceiling for the deployment (`config.LLM_BATCH`: 200K, 20% under Azure's 250K)
minus the batches still open (estimated
from their request lines in `llm_batches`: length / `chars_per_token`, 3.0, above the 3.3–3.9 measured, so it errs
high). A single job larger than the whole ceiling goes alone when nothing is open (Azure then decides). The rest go
back to `queued` without using an attempt; the tick stays while batches are out and sends more as they end
([deployment.md](deployment.md#the-tick)). A batch takes about 7
minutes on Azure, so about six go through an hour: a week's ~250 pages (3.5k tokens on average, up to 12k) are about
eight batches, an hour and a half. A refusal anyway (the estimate low, another user of the deployment) halves the
batch and sends it again at once, down to one job, and deletes the refused file on Azure; what is still refused, and
a batch that ends `failed` with that code, waits the same way. When nothing else of ours was open there, such a batch
gets the status `no room` and the deployment's next one has half its jobs, down to one, until one goes through. Each
refusal is in the tick's log.
`llm_analysis.py --status` shows the tokens open per deployment. A single job refused with nothing open logs that
`config.LLM_BATCH` is above the quota set on Azure. More throughput means raising the quota on Azure first, then the
ceiling.

Before the checks, NUL characters in a reply are repaired (`llm.checks.clean_nul()`: a model sometimes writes
`é` with its zeros as a NUL; NUL + two hex digits becomes that character, any other NUL is dropped), since
Postgres text can't hold them. The same slip sometimes loses only the high byte (`18\u001320°C` for "18–20°C"): that
one is not repaired; the quote check tolerates it. A reply passes three gates: the API's strict mode, the JSON schema
again, and the **quote match** (every value at the
analysis's `quote_fields` must be the content's own words: words lowercased, digits apart from letters, punctuation and Markdown link targets
dropped; ≥ 80% of its words found in order, and at least half of them in runs of 3 or more consecutive words (a piece
shorter than 3 words found whole), each piece between ellipses ("..." or "…") checked on its own; empty quotes are
skipped; `llm/checks.py`). The 80% rule catches invented quotes; the run rule catches words picked out scattered. The
run rule counts only half the words, because faithful quotes with broken characters, split numbers or bracketed
additions break their runs. Text written without spaces between words (Japanese, Chinese) reads as one "word" per
clause, so a verbatim quote from such a page can still fail when the page's markup or line breaks split a clause.

A reply that fails, or a request that errors, is requeued, up to `max_attempts` (3), then `failed`; Azure's content
filter (a refused request, or a reply it cut off) fails the job at once, since the same request would be refused
again. Nothing tries a failed job again by itself ([retries by hand](#retries-and-versions-set-by-hand)).

**The wait between tries** is `backoff_s` of the task (`config.TASKS`: 1800 s), doubled for each further one: a job's
three tries fall at about 0, 30 and 90 minutes, each at the first tick after its time. It holds for every failed try: a
request that errored, a reply refused by a check, the jobs of an expired batch, those a tick that died left running. A
retry by hand starts at once. `llm_analysis.py` run by hand ends with such jobs still queued, and says how many wait and
until when.

**When Azure can't be reached** (a lost connection, a timeout, HTTP 5xx, after the client's own retries), a sync request
uses one of its job's tries; a batch submission or a poll uses none, and the next tick repeats it. A run of a task that
met such errors and not one call that worked records the alert *not reachable*; the end of the next run with a call that
worked clears it ([deployment.md](deployment.md#the-tick), "Alerts"). An outage longer than about 90 minutes fails the
sync jobs first tried at its start: queue them again from the Pipeline page, or give the tasks a fourth try
(`max_attempts: 4`: about 3.5 hours).

**Giving up.** Once Azure has refused us for 7 days (`storage/alerts.py`, `GIVE_UP_AFTER`), the queued jobs that are 7
days old themselves fail, with the reason, until someone queues them again; younger ones wait on. A refusal is a
rejected key, Azure out of reach, or *no room*: a single request refused for the deployment's quota while no batch of
ours is open. The days run from the first refusal since a call last worked, also when the reason changes; one call that
works starts them again. So does whatever holds the work on our side: the monthly limit, a missing key, a pause (when
the pipeline is started again). None of these fails a job, nor do our own batches in line, and a job already at Azure
isn't given up. A batch that is only taken in doesn't say that there is room: Azure may still refuse it.

Attempt *n* goes to
the *n*-th of the analysis's models (the last one for every attempt after), so with one model a
retry goes to the same model: a second model would give output no eval has measured. Only a
rejected reply's reason is fed back to the model (`last_error` starting "reply rejected: "); after a request error
the retry is the plain request. The rejected reply is kept in `jobs.rejected`. A refused request keeps Azure's status, body and
request id in `last_error`. Auth, permission and not-found errors stop the run without using an attempt; a rejected key
(401, 403) raises its alert on both paths. Tokens are summed on the job.

Models: the analysis's `models`, else `config.TASKS[...]` `batch_models` /
`sync_models` (default gpt-4.1-mini); request parameters per model family in
`config.LLM_MODELS`. A model is added only after its own eval run. A request is about 2k input tokens for an answer
(1.3–3.5k) and 120–320 output tokens; a page 2–12k input and 250–400 output.

**The outputs stay as evaluated.** Anything that changes what the model receives on a first attempt (the prompt, the
content sent, the model, the checks) needs an eval run that holds the current pass rates first
([Evaluation](#evaluation)).

## Retries and versions set by hand

**Retry** (`llm_analysis.py --retry`, or the Pipeline page). Queues again the failed jobs of the marks still needed, in
the version each wants; `--analysis` keeps to one. With job keys (`--retry <mark id> ...`; they are on the Pipeline page
and in `--retry --dry-run`) it also runs DONE items again, and the new reply replaces that version's output. A retry
keeps the job's row: its attempts and its age start over and its `last_error` stays, so if the last reply was rejected,
the next request says what was refused, as every retry of a rejected reply does. A request never tried before is the
plain one. A done item's request is the plain one too, so a model at temperature 0 may well reply the same; if it fails,
the item is `failed` and listed as such, and the output it had still counts. Each job
retried is logged in the change log.

**A version set by hand** (`llm_analysis.py --analysis <name> --pin <item> --version <v>`, `--unpin <item>`): the output
of that version counts for the item, through newer versions and new light analyses, until it is unset. The item must
have an output of that version. Logged in the change log.

The Pipeline page also lists page fetches that crashed out of their attempts, and the failed or blocked pages whose
automatic retries are used up ([development.md](development.md#page-scraper)): a retry there fetches each once more; and
the failed replies of each provider's latest collection, which it sends again ([database.md](database.md#reply)).

## Results

- `outputs`: one row per mark and version, the validated JSON in `output`, the model, and what it was made from. Read
  them through `current_outputs`, which has the one that counts per record. `mark_states` says how far each mark is:
  `not needed`, `waiting for OK` or `declined` (a request for past records), `due`, `under way`, `failed` (with the
  reason; also a done one made again by hand that failed) or `done`, always of the version wanted, and whether the
  output that counts is of another version or out of step.
- **False matches.** The analysis's `false_match_field` is only an alert (the model also flags passing mentions, such
  as "a quieter alternative to the famous <your brand>"): the [main analysis](#analyses-side-by-side)'s flags are
  listed on Data quality, where a person confirms the real ones or withdraws a confirmation
  (`false_matches.confirm()`, table `false_matches`, logged in `config_changes`). A confirmation takes the brand out of
  that answer's or page text's mentions, so out of every figure; an item whose trigger no longer holds without it stops
  needing the analysis (every analysis that triggers on the brand), and its output is kept, out of the figures. It holds
  through a new light analysis ([database.md](database.md#false-matches)).
- **Missed brands:** an analysis can have a list of the brands the content names that the text search didn't find; its
  report settings say which field (`missed_brands_field`). It is stored as the model gives it, and may repeat a tracked
  brand under another spelling (without its accents, or with a longer name). Readers filter it: the Brand candidates
  (Configuration › Brands; Data quality shows only their count per week) read the main analysis's lists and drop the
  names a tracked brand's patterns match. Without the setting both pages say that the analysis lists none.
- `analysis_fields`: the output flattened, one row per value: `record` (top-level list or object; `''` for a scalar),
  `position` (1… in a list of objects), `field` (path inside), `n` (1… in a list of scalars), `value`.
  Read figures from here, joined to `current_outputs` and filtered on analysis and field; JSON is not queried in SQL. An
  analysis folder may ship `views.sql` (created on load) for a wide view. Example in [database.md](database.md).
- **In the dashboard and the MCP server**, an analysis's rates are out of the items it read (those naming its trigger
  brands: a Key rate is out of the answers naming the brand it is about), and the coverage line says how many need it
  and how far they are ("181 answers need this analysis: 178 done, 2 under way, 1 failed. 12 were made with an earlier
  version."). The Analysis explorer can read one version's outputs instead of those that count. Figures are shown only
  under a perspective the analysis is about (`metrics.analysis_applies()`: our brands as one, or one of its trigger
  brands): under another brand, the non-branded prompts include those naming the analysis's brand, where it is the main
  recommendation by construction. With a default perspective (configuration.md), an analysis must trigger on that brand
  (or `always`) to show by default.
- **Branded prompts** (those naming your brand) are read apart, never pooled with the others: Perception has a block for
  them, the Analysis explorer and Examples a "Prompts" choice, the MCP server's `get_analysis` and `get_examples` a
  `prompts` parameter. The default is non-branded everywhere.
- **Per prompt:** a pooled rate mostly reflects which prompts were asked, so Perception also shows the report's headline
  field per prompt (an enum; answers with each value, of the prompt's analysed answers), and `get_analysis` gives any
  enum field so (`by: "prompt_id"`). Counts, not percentages: a prompt has few answers.
- **Perception's layout** follows `applies_to`: an analysis that reads only answers has no "Cited pages" column.

## What the core reads in an analysis

The core knows no field or value of an analysis by name. The report settings (`report.<analysis>`, seeded from the
folder's `report.yaml`, edited in Configuration › Analyses) name those it uses; what they don't name is off, and the
page says so:

| Key | What it is for | Without it |
|---|---|---|
| `headline` (`field`, `value`, `label`) | the headline rate: Overview, Sources, Perception | no headline rate |
| `headline.weak`, a list of values | Actions, *Lift us on a page*: a third-party page with one of these is worth lifting | the rule is off |
| `tone` (`field`) | Perception | not shown |
| `risks` (`field`, `enum`, `quote`) | Perception; Actions, *Counter a risk* | not shown, the rule is off |
| `strengths` (`field`, `enum`, `quote`) | Perception | not shown |
| `stances` (`field`) | Perception, a bar per key in the schema's order of values | not shown |
| `stances.weak`, a list of values | Actions, *Strengthen our page*: a value of ours that a page of ours doesn't convey | the rule goes by the page's date and question headings only |
| `missed_brands_field` | the Brand candidates, and their count per week on Data quality | no candidates |

- `weak: []` says that no value is weak: the rule is off on purpose, and the page says that instead.
- They are display settings, not part of the analysis's version: a change re-analyses nothing.
- The check of the folder and the app's Save compare them with the schema (`config_tables.report_problems()`): the
  fields exist and have the right shape, the values are among the field's, `headline.value` isn't also weak. A stored
  report is read by its form only, so a schema edited later can't blank a page.
- The action rules read the main analysis only, and only when it reads pages and is about the perspective's brand.

## Analyses side by side

Several analyses can read the same items: one folder each (e.g. `my_analysis` on gpt-4.1-mini and
`my_analysis_luna`, the same questions on gpt-6-luna), each with its own results, version, prompts switched on and mode.
A model change inside one folder is a new version, for what is collected from then on; a second folder reads the same
items with both.

- **The main analysis** (setting `main_analysis`, Configuration › Analyses; `config_tables.main_analysis()`) is the one
  Overview (its headline), Sources (the top pages' headline column), the Actions page's page rules and the MCP server
  (every `analysis` parameter's default; `get_overview` names it) report, and the one whose missed brands (Brand
  candidates) and false-match flags (Data quality, the answer's struck-through brands) are read, so a second analysis of
  the same items doubles none of them. Seeded with the first folder that has a `report.yaml`; a setting naming no
  current analysis falls back to the first by name with report settings (Configuration warns). The other analyses show
  only in the selectors (Perception, Analysis explorer, Examples; the main one first, marked "(main)"), by name in the
  MCP tools, and on Compare analyses. A confirmed false match applies to every analysis.
- **Compare analyses** (Operations; `dashboard/queries/compare.py`): two analyses on the items that have an
  output of the current version of both, in the window, all prompts; answers (one engine or all) or the current versions
  of the pages they cite. The fields both schemas share with the same shape are compared: an enum by agreement and a
  confusion table, a list of objects by its enum (items where both, only A or only B raised each value), an object of
  stances by key, a list of names by the same set (case, accents and apostrophes folded, as the eval does). Each field
  lists its disagreements with both quotes; a row opens the answer or page. **Cost per item:** the current version's
  done jobs per analysis (all, not only the window's): input and output tokens (reasoning included), the share retried,
  and $ per item from `config.LLM_PRICES` (per deployment; none shown for a deployment missing there). At today's
  prices, so analyses made months apart compare; the monthly limit is shared by all the analyses.
- **Running a second analysis** next to the main one: add its folder (it loads with no prompt switched on: nothing
  runs); switch it on for a sample of prompts (Configuration › Analyses, or `--switch on --prompts ...`): it reads the
  answers of the next collections and the pages they cite; check the monthly limit against its cost per item; read
  Compare analyses after each collection.
- **Switching** the main analysis: set `main_analysis`, switch the new one on for every prompt, then switch the
  old one off for every prompt. Its outputs, settings and jobs stay (the comparison stays
  readable); readers follow the setting at once, and the coverage line says how much of the window the new one has read.

## Evaluation

Each analysis can have **eval cases** in `analyses/<name>/eval/` (not part of its version: a change there
re-analyses nothing). [`templates/analysis/eval/`](../templates/analysis/eval/README.md) is the starting point: an
example case with its control, and the principles.

- `cases.yaml`: one entry per case: `id`, `problem` (the class of error it tests, e.g. `P1`; the report groups by
  it), `why`, `source` (where its text comes from), `control: true` when the label it tests *should* fire, and
  `expect`, what we expect. A case asserts only what it tests (e.g. `risks: {absent: [price]}`); unset fields are
  not checked.
- `cases/<id>.md`: the text, with YAML front matter: `item_type` (`answer`, `page`), `context` (the template
  variables: question and engine, or URL, title and date; neutral defaults for the ones left out) and
  `brands_found` (what the text search found in it).
- `variants/` (optional): prompt drafts, each a folder validated like an analysis (so its name is
  `[a-z][a-z0-9_]*`).

**Expectations go by the kind of the field**, read from each variant's schema (`llm/flatten.py`, `fields()`: the rule the
dashboard shows fields by), never by its name, so any analysis can be scored:

| The field in `schema.json` | `expect` | Row in the report |
|---|---|---|
| an enum (inside an object: `<object>.<field>`) | `<field>: <value>`, or a list of accepted values | `<field>` |
| a list of objects with an enum | `<field>: {present: [...], absent: [...]}`: the enum's values | `<field>.<value>` |
| an object of objects with an enum | `<field>: {<key>: <value>}`, or `not_<value>` | `<field>.<key>` |
| a list of strings | `<field>: [...]`: exactly these (`[]` = none) | `<field>` |
| | `<field>: {present: [...], absent: [...]}`: case and apostrophes folded, a listed name containing the name or contained in it counts; exact when the schema fixes the list's values | `<field>.<name>` |

Two more are about the quotes, whatever the fields: `quotes: first_attempt` (every quote passes the quote check on the
first reply) and `not_quoted: [...]` (no quote contains one of these phrases; row `attribution`).

- **n/a, not a failure:** a field, key or value a variant's schema lacks, or a field of another kind there. That is how
  an older prompt is scored on cases written for a newer one.
- **Refused before any request is sent**, naming the case and the field (`llm.evaluate.check()`): a field no scored
  variant has, a form that doesn't fit the field's kind, an expectation on free text, a number or a boolean (make it an
  enum to test it). A key or value no variant has is n/a in all of them: the run goes on and lists it, since it may be
  a typo.
- **Rates:** a list of objects, an object, or a list of strings with fixed values gets a rate for the whole field, the
  one the dashboard's "not yet evaluated" label looks up, and one per value or key. An open list of names tested with
  `present` / `absent` gets only a rate per name; tested as an exact list, the field's own.
- **Consistency** (the share of fields decided the same way in every run of a case) counts enums, the set of values a list
  of objects raises, each key of an object, and lists of strings with fixed values. Free text, open lists of names and
  quotes are left out.

**Building cases** is done by hand (the case's text written or pasted into `cases/<id>.md`) or with an instance's own
script that reads the texts from production read-only. The dashboard's Examples page lists the items behind any
figure or field value, with their ids: the place to find material. **Controls:** for each label a case says must not
fire, another case (`control: true`) says it must, so a prompt can't pass by never firing.

The cases are hard cases, picked because something went wrong, not a sample: typical content scores higher, and a
pass rate is only comparable with another run on the same cases. The bar for a prompt change is therefore the current
version's own pass rate, per problem. The eval runs sync; a batch gives the same verdicts on the same requests, so the
sync eval stands for production's batches.

`llm_analysis.py --eval <name>` sends every case as production would (same template, schema, checks and retry;
sync, 4 at a time; a rate-limit refusal waits without using an attempt) 3 times, and writes
`data/eval/<name>/<time>/`: `results.jsonl` (per variant × case × run: the accepted reply, attempts, errors, the last
rejected reply, tokens, the scored expectations), `variants.json`, and `report.md`: pass rate per problem, per field
and per case, the failed expectations with what the model gave, consistency, quote failures, tokens and cost (at
`config.LLM_PRICES`). It never touches the database. Flags: `--variant <folder>` (repeatable; default the analysis's
own folder) scores prompt folders side by side; `--runs N` (default 3); `--cases p2-,p7-` (only cases whose id starts
so); `--model <deployment>` (every attempt to that deployment, to score another model).

**A prompt change** (in the folder or in the app): run the eval with the current folder and the draft as variants;
the draft goes live only if no problem's pass rate falls below the current one's and it improves what it targets
(keep the report's table with the change). Then publish the run of the version that went live:
`llm_analysis.py --eval <name> --publish data/eval/<name>/<time>` (with `DATABASE_URL` set to the target database;
`--editor` names the change, as for `--switch`, `--pin` and `--retry`) writes the setting `eval.<name>` (logged): its
pass rate per field, for that version.

**Scoring one analysis on another's cases.** An analysis without cases of its own (e.g. the same questions on another
model, in a second folder) is run as a variant on another analysis's cases and published from that run with
`--analysis`: `--eval my_analysis --variant <config>/analyses/my_analysis_luna`, then
`--eval my_analysis --publish <run> --analysis my_analysis_luna`. The run must contain a variant at that analysis's
current version.

The dashboard labels an LLM figure "not yet evaluated" until its field has a pass rate for the analysis's *current*
version, so a new version needs a new published run. A prompt saved in the app is current at once and shows "not yet
evaluated" until then: download its folder (Configuration › Downloads) and score it as a variant.

**Never run `--item` against production:** every `llm_analysis.py` run loads the `analyses/` folder into the database
it runs against, so a draft in the folder would become the current version there. Try drafts with `--eval --variant`.

**A new error seen in production:** add a case for it (and a control, so a fix can't pass by never firing); fix the
prompt only for a class of errors, not for one item.

## Commands

```bash
python src/llm_analysis.py --list                       # analyses, versions, prompts switched on, how far
                                                        # their marks are
python src/llm_analysis.py --status                     # jobs, tokens, open batches, failures
python src/llm_analysis.py                              # queue new items, poll batches, submit, run the sync
                                                        # analyses' jobs (what a tick does)
python src/llm_analysis.py --sync --limit 10            # run 10 queued jobs now, through the sync models
python src/llm_analysis.py --sync --workers 1           # ... one request at a time (default: config.LLM_SYNC)
python src/llm_analysis.py --analysis my_analysis --item 3087       # one request on an answer, printed, not stored
python src/llm_analysis.py --analysis my_analysis --switch on --prompts 1-25
python src/llm_analysis.py --analysis my_analysis --pin 3087 --version <v>   # this version's output counts for it
python src/llm_analysis.py --analysis my_analysis --unpin 3087               # the one of the version current last again
python src/llm_analysis.py --retry [--analysis my_analysis] --dry-run    # the failed jobs, and their keys
python src/llm_analysis.py --retry [--analysis my_analysis]              # queue them again
python src/llm_analysis.py --retry <mark id> [<mark id> ...]             # these, failed or done
python src/llm_analysis.py --eval my_analysis [--variant <folder> ...]   # score prompts on the eval cases
python src/llm_analysis.py --eval my_analysis --publish data/eval/my_analysis/<time>   # its pass rates go live
```
