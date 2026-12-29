# LLM analysis

Any number of **analyses** run on the collected answers and on the web pages they cite, through Azure OpenAI. Each
one is a folder of the configuration's `analyses/` ([configuration.md](configuration.md)): when it runs (its trigger), what it asks (a prompt and a message
template), what it must return (a JSON schema), with which models. A typical main analysis asks how the content presents your brand: whether it is the key thing or
one of many, the tone, soft risks, how the content carries your brand's values (each with a quote), and whether the
text search's brand matches are real, tuned on its [test cases](#test-cases). Analyses are optional: with none, or none switched on,
the pipeline collects and the dashboard shows the text-search figures, and the Pipeline page only warns. How to write one:
[`templates/analysis/README.md`](../templates/analysis/README.md). How the code is organised:
[development.md](development.md#llm-analyses).

## What runs on what

- **Definitions** live in the database (`analyses`, one row per version). A new `analyses/<name>/` folder (not `_…`) is
  read in at the next start, tick or `llm_analysis.py` run, after validating it (`llm/definitions.py`): known keys,
  trigger kinds and brands, placeholders, strict-mode schema, the shape rule, quote paths. A bad folder is reported. From
  then on the folder isn't read again: a change comes from the app (Configuration › Analyses) or an import
  (`configuration.py import analyses --changed`, [configuration.md](configuration.md#importing-and-exporting)). Either
  way, content that isn't yet a version becomes a new, current version (version = hash of the parsed YAML, prompt and
  schema, so YAML comments don't count); content already known as a version, even an old one, becomes current again.
- **Trigger and stopper** (`llm/triggers.py`): `trigger: always`, or conditions that must all hold; an optional
  `stopper`, of which any one condition vetoes it. One condition kind exists: `brands` (any of these tracked brand
  names, from the `brands` table, found by the text search, in `mentions` / `page_mentions`); a new kind is one
  function pair there.
- **Switches per prompt** (`prompt_analyses`): an analysis is asked only of what comes in for the prompts that have it
  on. A switch acts forward only: it adds and removes no mark. The switches are edited in
  the app (Configuration), with `llm_analysis.py --switch`, or by an import of `prompts.csv` (its `analyses` column). The change log says when each was switched on.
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
| a reply read again, the same text | the mark moves to the new answer as it is, with every output, the version wanted, the one set by hand and any job under way |
| a reply or a page read again as another text | the new record gets a mark that wants the same version and keeps the one set by hand; what it needs waits for the request's OK. The earlier one is no longer needed |
| a request makes past records again ([below](#asking-for-the-past-again)) and they need an analysis they didn't have: the light analysis selects them now, a reply can be read for the first time, a page only a later reading of a reply cites is fetched | needed, and waits for the request's OK (`marks.waits`) |
| a new version, an earlier version made current again, a switch, a brand or label edit | nothing |

So nothing that was collected before is ever paid for by a change of the set-up: it is asked for by what comes in, or on
purpose, by a [request](#asking-for-the-past-again). A new version takes effect with the next answers read and the texts
cited again.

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
again. Nothing tries a failed job again by itself ([what failed](#what-failed)).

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

## Asking for the past again

What was collected before changes only when a person asks, with one kind of request (`storage/redo_requests.py`, table
`redo_requests`, [database.md](database.md#requests)), from the app or with `src/redo.py`:

| Kind | What it does | In the app |
|---|---|---|
| `extraction` | reads the stored replies that another parser version read, or that couldn't be read, and the stored pages that other extraction rules read. A new answer or page text joins the old one and counts from then on. Free, but for the Google redirects that a newer parser finds (below) | |
| `light` | today's light analysis (rules, brands, labels) of the answers that another version read, their citations and the page texts these read. Free | Configuration › Brands, Domain labels: "Apply to the past" |
| `llm` | wants one version of one analysis for past records, and runs what is missing: never analysed, analysed by an earlier version, failed, out of step. Paid | Configuration › Analyses, "Past answers and pages" |

A request is about the answers of a range of days and of some prompts (default: every one; `llm`: those the analysis is
switched on for), and about the page texts these cite. What each reads again is in [database.md](database.md#requests).

- **The preview** (`--dry-run`, or the form in the app) says how many records it is about: for `light` also which
  settings changed since (it may also bring analyses never made for these answers, of an analysis switched on since),
  for `llm`, in the app once asked for (Preview), the number for each reason, the estimated cost and what is left of
  the month's limit.
  That of `extraction` reads everything and rolls back, so it takes as long as the request, and says what would differ
  and which LLM analyses would follow.
- **Free work starts without a confirmation:** by command at once, from the app at the next tick, also while the
  pipeline is paused.
- **Redirects are looked up without a yes,** though Oxylabs may charge for them: those that a newer parser finds in a
  stored reply (none while `redirects.obey_robots` is on). The `--dry-run` of `extraction`, its output and the Pipeline
  page name how many and the most they can cost.
- **Nothing is paid without a yes.** An `llm` request is confirmed with its number and cost, and runs that number: if it
  has grown by the time the tick takes it up, it asks again. The LLM analyses that a free request brings wait, with their
  number and cost, on the Pipeline page and in `redo.py list`, until someone approves or declines them; without an
  answer they wait for as long as it takes. Those that come later under the same request (a page fetched for an answer
  read again) wait for a yes of their own. Declined ones are not analysed; a later request can ask for them again.
- **A new collection never waits.** If one of its answers cites a text that waits for a request, the text is analysed
  for the collection. Its work comes first in the queue, and the monthly limit holds for both.
- **An answer read again gets today's settings:** its light analysis is made when it is written, with today's brands,
  labels and rules.
- **The cost** is the recorded average of that analysis, version and kind of record. A version that never ran uses the
  one before it, and the estimate says "about"; without a price for the model, or any earlier run, it is "unknown".
- **What was shown is what is agreed to.** In the app a click counts for the number and the estimated cost, or the lines
  of the failed work, that the page showed: if the number has changed since, the lines are others or the cost has gone
  up, nothing is approved or queued, and the page says so and shows the new one.
- **Errors.** A record that raises stays as it was and is counted ("met an error"); the others and the next requests go
  on, and the tick ends as an error. Asking again tries it again.
- **Stopped and repeated.** A request goes through its records in order of id and keeps the last one it did, with the
  work, so one that is killed goes on at the next tick. What is done carries the version that did it: asking twice does
  nothing twice. One request at a time, for at most `TICK["requests_s"]` per tick ([deployment.md](deployment.md#the-tick)).

The captions say what waits ("45 more wait for an OK on the Pipeline page.") and what was declined ("45 were not
analysed: declined on 12 January.").

## What failed

One list (`storage/retries.py`, `failed()`), on the Pipeline page under Failed work and in `redo.py failed --dry-run`,
each line with its reason, its date and what trying it again costs. Nothing on it is tried again by itself:

| What | Trying it again |
|---|---|
| `reply`: a failed reply of its provider's latest collection. An older collection buys nothing more: an answer bought now would be dated then | sends the question again; the answer is a new record |
| `links`: a reply of any collection read without some of Google's redirects, `failed` or `given_up` | looks them up again, then reads the reply again, also with the same parser; the LLM analyses this brings wait for an OK. Not listed while `redirects.obey_robots` is on: nothing can look them up |
| `page`: a failed or blocked page whose automatic retries are used up, or that Oxylabs refused for 7 days ([development.md](development.md#page-scraper)). Not a page fetched again in vain: it has a text | one more fetch |
| `fetch`: a page fetch that crashed out of its attempts | one more fetch |
| `analysis`: a failed LLM job of a mark still needed, in the version it wants | the attempts start over |

`again()` only queues, and logs each in the change log; the ticks do the work. A job keeps its row: its attempts and its
age start over and its `last_error` stays, so if the last reply was rejected, the next request says what was refused, as
every retry of a rejected reply does. One made again that fails is `failed`, and the output it had still counts.

## A version set by hand

`llm_analysis.py --analysis <name> --pin <item> --version <v>` (`--unpin <item>`): the output of that version counts for
the item, through newer versions, new light analyses and new readings, until it is unset. The item must have an output
of that version. Logged in the change log.

## Results

- `outputs`: one row per mark and version, the validated JSON in `output`, the model, and what it was made from. Read
  them through `current_outputs`, which has the one that counts per record. `mark_states` says how far each mark is:
  `not needed`, `waiting for OK` or `declined` (a [request](#asking-for-the-past-again) for past records), `due`, `under way`, `failed` (with the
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
  (Configuration › Brands) read the main analysis's lists and drop the names a tracked brand's patterns match. Without
  the setting the page says that the analysis lists none.
- `analysis_fields`: the output flattened, one row per value: `record` (top-level list or object; `''` for a scalar),
  `position` (1… in a list of objects), `field` (path inside), `n` (1… in a list of scalars), `value`.
  Read figures from here, joined to `current_outputs` and filtered on analysis and field; JSON is not queried in SQL. Example in [database.md](database.md).
- **In the dashboard and the MCP server**, an analysis's rates are out of the items it read (those naming its trigger
  brands: a Key rate is out of the answers naming the brand it is about), and the coverage line says how many need it
  and how far they are ("181 answers need this analysis: 178 done, 2 under way, 1 failed. 12 were made with an earlier
  version."). The Analysis explorer can read one version's outputs instead of those that count. Figures are shown only
  under a perspective the analysis is about (`metrics.analysis_applies()`: our brands as one, or one of its trigger
  brands): under another brand, the non-branded prompts include those naming the analysis's brand, where it is the main
  recommendation by construction. With a default perspective (configuration.md), an analysis must trigger on that brand
  (or `always`) to show by default.
- **Branded prompts** (those naming your brand) are read apart, never pooled with the others: Perception has a block for
  them, the Analysis explorer and Examples a "Prompts" choice, the MCP server's tools a
  `branded` input. The default is non-branded in every figure.
- **Per prompt:** a pooled rate mostly reflects which prompts were asked, so Perception also shows the report's headline
  field per prompt (an enum; answers with each value, of the prompt's analysed answers), and `get_figures` gives any
  field so (`by: ["prompt"]`). Counts, not percentages: a prompt has few answers.
- **Perception's layout** follows `applies_to`: an analysis that reads only answers has no "Cited pages" column.

## What the core reads in an analysis

The core knows no field or value of an analysis by name. The report settings (`report.<analysis>`, the folder's
`report.yaml`, edited in Configuration › Analyses) name those it uses; what they don't name is off, and the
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
| `missed_brands_field` | the Brand candidates | no candidates |

- `weak: []` says that no value is weak: the rule is off on purpose, and the page says that instead.
- They are display settings, not part of the analysis's version: a change re-analyses nothing.
- The check of the folder and the app's Save compare them with the schema (`config_tables.report_problems()`): the
  fields exist and have the right shape, the values are among the field's, `headline.value` isn't also weak. A stored
  report is read by its form only, so a schema edited later can't blank a page.
- The action rules read the main analysis only, and only when it reads pages and is about the perspective's brand.

## Asking for a field

Any field of any analysis can be counted, split other figures and filter them, with no code of its own:
`figures.ask.figures()` answers, `figures.ask.data_model()` lists what can be asked. Pages and MCP tools don't ask
through them yet.

**Names.** `<analysis>.<field>`, as the schema has it: `visits.verdict`, `visits.service.hours` inside an object,
`visits.flaws.quote` in a list of objects. Two are shorter: a list of objects with one field of fixed values goes by the
list's name (`visits.flaws` for `visits.flaws.flaw`), and an object inside an object by its own (`visits.care.roses` for
`visits.care.roses.stance`). `=<value>` asks for one value; a number also takes `>=`, `<=`, `>`, `<`.

| Kind, from the schema | Counted as | Splits a figure | Filters with |
|---|---|---|---|
| one of fixed values (`enum`) | the share of each value | yes | `=` |
| yes/no | the share of yes | yes | `=true`, `=false` |
| several of fixed values (a list) | the share of answers with each value | yes: an answer is in the group of each of its values, or in `(none)` | `=` |
| stances (an object of objects that each have fixed values) | the share of each value, per item | by one item | `=`, on an item |
| number | the average; with a threshold, the share past it | no | all five |
| text, or a list of texts | the most frequent values | no | `=` |

A field that may be null has the value `(not given)`; an average leaves those out.

**What a share is out of.** The answers read by a version of the analysis that could have given that value: the version
has the field, and the value is among its values. So a value or a field added later starts from the answers the new
version read, and two values of one field can have a different `n`. A value that no version declares any more is out of
all the answers read with the field. The pages of the dashboard count the same way.

**Versions.** An answer counts with the output that counts for it ([Results](#results)). When the two windows compared
were read by different versions, the answer says which and how many each read: part of a change can come from that. By
week, a field starts in the first week with an answer whose version has it.

**What can be asked together.**

- Measures: metrics and fields, any number. Splits, up to two: engine, group, prompt, week, brand, site, site type, or a field.
- Filters (`basis.Filters`): engines, groups, prompts, prompts that name us or don't, a brand named, sites or pages
  cited, fields. Different filters must all hold; of one filter's values, any. A figure per brand, site or page takes
  the filter of that name as whose figure it is.
- A rate over prompts that name us and prompts that don't is refused (but the AI answer rate). So is an analysis's figure
  under a perspective it isn't about, and a question about what an answer says for a figure that counts searches
  without an answer. The message says what to ask instead.
- `about="pages"`: the fields of the cited page texts, by engine, site, site type or a field. Filters on fields are then
  about the page, the others about the answers citing it. No change is tested: the same page is often cited in both windows.

**What comes with the figures.** Each says its change from the window before in words: `up`, `down`, `not significant`,
`not tested` (too few answers, a figure without an interval, or one that can only be what it is: `by_construction`, such
as our visibility among answers read because they name us) or `no earlier figure`. The significant ones are also listed
apart, with how many were tested. The notes say how many figures rest on 30 answers or more, how many answers no
analysis has read, and which splits put an answer in several groups. Two averages are compared with Welch's test.

## Analyses side by side

Several analyses can read the same items: one folder each (e.g. `my_analysis` on gpt-4.1-mini and
`my_analysis_luna`, the same questions on gpt-6-luna), each with its own results, version, prompts switched on and mode.
A model change inside one folder is a new version, for what is collected from then on; a second folder reads the same
items with both.

- **The main analysis** (setting `main_analysis`, Configuration › Analyses; `config_tables.main_analysis()`) is the one
  Overview (its headline), Sources (the top pages' headline column), the Actions page's page rules and the MCP server
  (`get_overview` names it; `get_analysis_setup` opens it by default) report, and the one whose missed brands (Brand
  candidates) and false-match flags (Data quality, the answer's struck-through brands) are read, so a second analysis of
  the same items doubles none of them. Seeded with the first folder that has a `report.yaml`; a setting naming no
  current analysis falls back to the first by name with report settings (Configuration warns). The other analyses show
  only in the selectors (Perception, Analysis explorer, Examples; the main one first, marked "(main)"), by name in the
  MCP tools, and on Compare analyses. A confirmed false match applies to every analysis.
- **Compare analyses** (Operations; `figures/compare.py`): two analyses on the items that have an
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

### Test cases

Each analysis can have **test cases**, kept in the database (`eval_cases`) and written as files, `analyses/<name>/eval/`
(not part of its version: a change there re-analyses nothing). They are read in with a new folder; after that,
`configuration.py import analyses` adds new ones and, with `--changed`, takes a changed one's new content. Whoever
may read the data can read them through the MCP server (`get_analysis_setup`). [`templates/analysis/eval/`](../templates/analysis/eval/README.md) is the starting point: an
example case with its control, and the principles.

- `cases.yaml`: one entry per case: `id`, `problem` (the class of error it tests, e.g. `P1`; the report groups by
  it), `why`, `source` (where its text comes from), `control: true` when the label it tests *should* fire, and
  `expect`, what we expect. A case asserts only what it tests (e.g. `risks: {absent: [price]}`); unset fields are
  not checked.
- `cases/<id>.md`: the text, with YAML front matter: `item_type` (`answer`, `page`), `context` (the template
  variables: question and engine, or URL, title and date; neutral defaults for the ones left out) and
  `brands_found` (what the text search found in it).
- `variants/` (optional): prompt drafts, each a folder validated like an analysis (so its name is
  `[a-z][a-z0-9_]*`). They are read from the files only, by `--variant`.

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

### Running them

**Building cases** is done by hand (the case's text written or pasted into `cases/<id>.md`) or with an instance's own
script that reads the texts from production read-only and writes the files; an import brings them in. The dashboard's Examples page lists the items behind any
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
`config.LLM_PRICES`). It reads the cases and the current version from the database
and writes nothing there. Flags: `--variant <folder>` (repeatable; default: the current version) scores prompt folders
side by side; `--runs N` (default 3); `--cases p2-,p7-` (only cases whose id starts
so); `--model <deployment>` (every attempt to that deployment, to score another model).

**A prompt change:** export the analysis (Configuration › Files, or `configuration.py export analyses --to <folder>`),
edit a copy, and run the eval with both folders as variants;
the draft goes live only if no problem's pass rate falls below the current one's and it improves what it targets
(keep the report's table with the change). It goes live from the app or by an import. Then publish the run of
that version:
`llm_analysis.py --eval <name> --publish data/eval/<name>/<time>` (with `DATABASE_URL` set to the target database;
`--editor` names the change, as for `--switch` and `--pin`) writes the setting `eval.<name>` (logged): its
pass rate per field, for that version.

**Scoring one analysis on another's cases.** An analysis without cases of its own (e.g. the same questions on another
model, in a second folder) is run as a variant on another analysis's cases and published from that run with
`--analysis`: `--eval my_analysis --variant <config>/analyses/my_analysis_luna`, then
`--eval my_analysis --publish <run> --analysis my_analysis_luna`. The run must contain a variant at that analysis's
current version.

The dashboard labels an LLM figure "not yet evaluated" until its field has a pass rate for the analysis's *current*
version, so a new version needs a new published run. A prompt saved in the app is current at once and shows "not yet
evaluated" until then: `--eval <name>` scores it.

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
python src/llm_analysis.py --eval my_analysis [--variant <folder> ...]   # score prompts on the test cases
python src/llm_analysis.py --eval my_analysis --publish data/eval/my_analysis/<time>   # its pass rates go live

python src/redo.py extraction --dry-run                 # what today's parsers would read otherwise; without it: read
python src/redo.py light --from 2026-11-01              # today's light analysis, for the answers from that day on
python src/redo.py llm --analysis my_analysis --dry-run # how many past records it would analyse, why, and the cost
python src/redo.py llm --analysis my_analysis --prompts 1-25   # ... and, after a yes, run them (--version: another one)
python src/redo.py list                                 # the requests: number and cost of what waits for a yes
python src/redo.py approve 4                            # yes; `decline 4`: no
python src/redo.py failed --dry-run                     # what failed, why, and what trying again costs
python src/redo.py failed analysis page:311             # try these again (default: everything on the list)
```

`redo.py` takes the ticks' lock, except while it waits for your yes: while a tick runs, it changes nothing and says so.
