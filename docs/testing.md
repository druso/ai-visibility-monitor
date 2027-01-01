# Tests and dependencies

## Running the tests

```bash
.venv/bin/pytest            # SQLite only; the Postgres tests are skipped
```

The tests need no keys and no network: the connectors are faked. In the test process, `tests/conftest.py` drops every
secret named in `.env.example`, the shell's and those of the checkout's `.env`, so no test reaches a provider or a
real database.

**On Postgres too.** A hosted instance usually runs on Postgres, which has code paths SQLite doesn't: the `PgConnection` wrapper,
`schema_pg.sql`, `FOR UPDATE SKIP LOCKED` claims, the tick's advisory lock, `tsvector` search, and copying databases
both ways. Set `TEST_DATABASE_URL` to a throwaway local Postgres, and these run as well:

```bash
docker run -d --name geo-test-pg -e POSTGRES_PASSWORD=test -e POSTGRES_DB=geo_test -p 127.0.0.1:5434:5432 postgres:16
TEST_DATABASE_URL=postgresql://postgres:test@localhost:5434/geo_test .venv/bin/pytest
```

- Each test run creates its own database next to the one named in the URL (`geo_test_<pid>`), replaces it before each
  test that uses it (below), and drops it at the end; a run that died leaves its database to the
  next run, which drops it. So several runs at once (worktrees) don't clash. The user needs the right to create
  databases and roles (a role belongs to the whole server: a test that makes one gives it a name of its own and drops
  it, even when it fails). `tests/conftest.py` refuses a host other than `localhost` / `127.0.0.1` / `::1` / `postgres`
  (a container reached by its service name; CI connects on `localhost:5432`), and a database name without `test`.
- **An empty database is built once per process and copied for each test**, on both databases, because building it takes
  far longer than copying it: SQLite's from memory, Postgres's from a template (`geo_test_<pid>_ready`). A test about the
  building itself gets the real thing: on Postgres `conftest.postgres()` gives a database without the schema, on SQLite
  any file that already holds something is built on as in production.
- **In parallel:** add `-n 4` (pytest-xdist; about half the CPUs). Each worker is a process of its own, so it gets its
  own database and data folder.
- What runs on it: the fixtures parametrised with `conftest.DATABASES` (`test_collection.py`, `test_analyse.py`,
  `test_current_answers.py`, `test_metrics.py`, `test_redirects.py`, `test_spend.py`, `test_schedule.py`,
  `test_health.py`, `test_objects.py`, `test_sites.py`, `test_perspective.py`, `test_own_sites.py`,
  `test_setup_changes.py`, `test_accounts.py`, `test_web.py`, `test_web_reading.py`, `test_signin.py`, `test_assistants.py`: collection end to
  end, the LLM queue and its batches, every metric and search, the recorded costs and the Azure limit, the
  rhythm of the collections, source health per engine, products, ads and places, videos and threads, the figures under
  one brand's perspective, what changed in our own set-up, accounts, the web app, signing in and connecting an
  assistant), plus `test_schema.py` (what a start does at each schema version), `test_transactions.py` (a whole tick,
  below) and `test_postgres.py` (the schema applied twice, next to a held table and by four processes at once, claims
  that skip locked rows, the advisory lock, SQLite → Postgres → SQLite copies with every table and row).
- `test_ask.py` runs on SQLite and has one test that asks a set of questions on both databases and compares the answers.
- To run another test module on both databases, give its database fixture `params=DATABASES` and open the connection
  with `conftest.database(request.param, path)`.

## No transaction while waiting

The code never waits on a provider, a page, an LLM or a pause with a transaction open
([development.md](development.md#database-code)). Two things check it, on Postgres above all, where a `SELECT` is enough
to open one:

- **Every test:** `conftest.no_transaction_while_waiting` fails a test in which `db.connect()` gave a connection that is
  in a transaction when the code reaches a provider's `submit` or `fetch`, a redirect lookup or the wait for the LLM
  pool. A fake of anything else calls `conftest.external("<what>")` where the real thing would wait, as `FakeAzure`
  does: do the same in a new one.
- **`tests/test_transactions.py`:** a whole tick, with batch and with sync analyses, faked only at the transport
  (`requests`, the Azure client, `time.sleep`), so that a new call on the tick's path is checked without being listed.

## Before and after a release

`scripts/release_check.py` runs every check a release needs, against the instances' folders given as arguments
(clones or worktrees that each have `config/`, `instance_tests/` and a `Dockerfile`). When to use it:
[deployment.md](deployment.md#releasing). It needs Docker, and it never merges, tags, pushes or deploys.

```bash
.venv/bin/python scripts/release_check.py <instance folder>...                  # before the tag
.venv/bin/python scripts/release_check.py --commit REF <instance folder>...     # the same, on an earlier commit
.venv/bin/python scripts/release_check.py --image vX.Y.Z <instance folder>...   # once the image is published
```

- **Before the tag,** from a checkout of `develop`: [brand neutrality](#brand-neutrality), which fails without a word
  list, the core's tests in parallel on SQLite and on a throwaway Postgres it starts itself, then, for each instance,
  [the check of its configuration folder](configuration.md#checking-the-folder) and its `instance_tests`, against this
  code. It runs them in a temporary clone, without the checkout's `.env`. It doesn't
  start unless the branch is `develop`, equal to `origin/develop`, with nothing uncommitted; with `--commit`, whatever
  the checkout is on, the commit must be in `origin/develop`: for a release cut before its tip. It ends with the
  commit it checked and a draft of the tag's message: the merges since the highest version tag. For an instance that
  must adapt to the release, pass the worktree of the branch that raises its pin.
- **With `--image`,** each instance's image is built on that release and its tests run inside it. The instance's
  `Dockerfile` must take the version from `ARG CORE_VERSION` in its `FROM`. It warns when the `Dockerfile` pins another
  version, since that one is what gets deployed.
- **In both,** it doesn't start if an instance's folder has uncommitted changes, and the result is void if one changes
  while it runs. A skipped or deselected test counts as a failure. The shell's `GEO_*`, `PYTEST_*`, database
  and `NEUTRAL_WORDS` variables don't reach the checks, nor does any secret.
- Every check runs even if one fails, with a line each and the output of those that failed; the exit code is 1 on any
  failure. A command that hangs is stopped at its time limit. However the script ends, Ctrl-C and `kill -9` included,
  the processes, containers, images and temporary files it made are removed.
- A new check is a function that returns whether it passed, one line and its output, added to the list in `main()`.

## Test data

The tests never read an instance's configuration or data: `tests/conftest.py` sets `GEO_DATA_DIR` to a temporary
folder and `GEO_CONFIG_DIR` to `tests/config/`, a
configuration of its own around a fictional brand (Orchard Hall, in a fictional country, Valdoria, with competitors and
properties of its own): `brands.json`, 20 prompts, a few domain labels, the site types and words of its
industry (`tracking.yaml`), and a test analysis `orchard_hall` with three
synthetic test cases. A second world, a maker of bicycles (`tests/config_bicycles/`), has site types, words and an
analysis of another shape (two weak values, risks without a quote, no list of missed brands): a rule that knows a word of
the first fails in the second. `tests/worlds.py` describes both and builds the same small database in either; a test of
an action rule, or of a page or tool that reads report settings, runs on both. The fixtures in `tests/fixtures/` (engine replies, answers, LLM replies, stored pages) are all
written by hand in the same fictional world, shaped like what the providers and engines return: a provider reply keeps
only the structure the parser reads (for an Oxylabs Google reply, the markdown around the AI answer and the json's
AI Overview fragments). No fixture comes from an instance's collected data: when a new reply shape needs a test, write
a small reply of that shape.

**Rows put into a database by hand** come from `tests/builders.py`, one function per row (`collection`, `reply`,
`answer`, `page`, `version`, `source`, `organic`, `job`, `mark`, `output`, `fields`): the test names what it is about
and the builder fills in the rest, so a change to a table is one change there. What a reply or a fetch would make goes
through the code that stores it. An answer gets its light analysis again after each source added to it: a test that
makes many answers with sources puts them in `with builders.light_together(con):`, which does it once at the end.

**A new instance's first screens** are tested by `tests/test_empty_states.py`: every page of the settings
app and every MCP tool on a database with the test configuration and a collection whose questions are
all still queued, but no answers, pages or LLM outputs, with and without an analysis loaded. Each shows an empty
state or a one-line reason, never an exception. A new page or tool belongs in its lists.

**An instance's own configuration** is not tested here: `src/check_config.py` says whether it is valid
([configuration.md](configuration.md#checking-the-folder)), and the instance keeps tests of what it should say.

## An instance's own tests

An instance can test that its configuration says what it means: that a pattern finds a brand and not its namesake, that
a site counts as ours. They live next to its configuration folder, in `instance_tests/`, and may use four functions of
`src/instance.py`, which read the folder `GEO_CONFIG_DIR` names, without a database. The rest of the code is the core's
own and changes without notice; a change to one of these is named in the release's tag.

| Function | Gives |
|---|---|
| `brands_named(text)` | the tracked brands the text names, in the order they first appear |
| `branded_prompts(brand=None)` | the set of the prompt numbers that name this brand; none given: any brand of ours |
| `site(domain)` | its `type`, `group` and `owner` (`ours`, `competitor`, `third_party`), by its label and the core's rules |
| `page_type(url, **facts)` | the page's type, by its site and address and, when given, by the facts `title`, `meta_types` (its schema.org types), `published`, `words` (how many) and `heading_brands` (how many tracked brands its headings name) |

```python
from instance import brands_named, site

def test_the_cider_is_not_the_garden():
    assert brands_named("A glass of Orchard Hall cider") == []

def test_our_shop_is_ours():
    assert site("shop.orchardhall.com").owner == "ours"
```

`PYTHONPATH` says which code they run against: `src/` of a core checkout, or `/app/src` in the image.

```bash
PYTHONPATH=<core>/src GEO_CONFIG_DIR=$PWD/config DATABASE_URL= <core>/.venv/bin/python -m pytest instance_tests
```

## Checks on the code and the docs

Some tests read files rather than run code, or hold every module of a kind to one rule:

- `tests/test_schema.py`: `schema.sql` (SQLite) and `schema_pg.sql` (Postgres) define the same tables, columns (order,
  type, `NOT NULL`, default), keys, checks, indexes and views, but for the search index; neither changes without a new
  `db.SCHEMA_VERSION`; the schema can be applied again, and a database of an earlier release is refused.
- `tests/test_schedule.py`: no code assumes a day or a week between collections. The tests of the rhythm run whole days
  of ticks on a clock of their own (`Clock`), so no result depends on when they run.
- `tests/test_categories.py`: no list of site types and no word of one industry in the code, the schemas and the
  analysis template; the core works with nothing declared, and with a second made-up industry's types and words.
- `tests/test_contract.py`: what every parser guarantees, over a reply per provider and engine; a new one adds its
  reply.
- `tests/test_layout.py`: imports go one way between packages ([development.md](development.md#code-layout)); replies,
  answers and their parts are written by the few modules named there and read through `current_answers`
  ([development.md](development.md#database-code)); no statement names a table or a column that is gone.
- `tests/test_mcp_coverage.py`: every table, setting and function that a page reads with is within reach of an MCP tool, or
  listed there with the reason why not. Tests call a tool through `tests/tool_calls.py`, which also checks each reply's
  length and what it declares about web text.
- `tests/test_design.py`: every component says what it is and shows it, stands on components and tokens only, and its
  markup is typed nowhere else; every address has a kind, every page's parts stand in the order of its kind, and the
  design pages are written from the full and the empty sample ([design.md](design.md)).
- `tests/test_web_reading.py`: every page of the data says what its tool says, every tool that reads has its page or
  none on purpose, and a tool's `link` opens the same ([mcp.md](mcp.md#pages-and-tools)).
- `tests/test_web.py`: every route of the MCP service declares the permission it needs, and each page is tried as
  nobody, as every role and as an unknown one. `conftest.signed_in(con, username, role)` makes a person and a session,
  and gives the cookie's value; `conftest.accounts_database()` a database whose accounts are reached through their own
  role on Postgres.
- `tests/test_signin.py`: both ways to sign in, with a fake Google at `requests.post`, what is refused and that it all
  looks the same, tries and first sign-ins at the same moment, and that no log line holds what was typed.
- `tests/test_assistants.py`: an assistant connected by a person. The SDK's own client goes the whole way over a socket;
  the rest is step by step: the return addresses and their look-alikes, the question, codes and tokens used twice or at
  the same moment, what ends a connection, the role at each call, a tool that writes although it says it reads, a flood
  of made-up requests, and that no token is stored or logged.
- `tests/test_current_answers.py`: every figure stays the same when the stored replies are read again,
  while a collection is under way and when a reply can't be read, and follows the new reading when it differs.
- `tests/test_redo.py`: the past made again on request, from a collection to the preview, the yes or no and the tick;
  what is taken over, what waits, and that nothing is paid twice.
- `tests/test_docs.py`: every relative link and anchor in the tracked Markdown resolves, and no tracked file points at
  local, untracked notes (everything needed is in these docs and the README).

## Brand neutrality

`scripts/check_neutral.py` checks that this repository names nothing of the instances built on it: no brand,
competitor, site or place. It is the maintainer's tool: the words are private, so they are never in the repository, and
without them it says `SKIPPED: no word list`. It needs only Python and git.

```bash
python3 scripts/check_neutral.py --require                 # before a push
python3 scripts/check_neutral.py --text message.txt        # one text, before it is published
python3 scripts/check_neutral.py --print-words              # the whole list
```

- **Where the words come from:** `neutral-words.txt` in the folder above the repository, and the brand names in the
  `config/brands.json` of every instance next to it (linked worktrees are skipped) or given as an argument. From a
  linked worktree of this repository, wherever it is, these are the ones around the main checkout.
  A brand's `patterns` are not read: add the spellings worth guarding to the file. If the environment has
  `NEUTRAL_WORDS`, only that: separated by commas, as `--print-words` prints it. `--require` fails when there is no
  word, or when the file or the instances' brands are missing.
- **The list:** one entry per line; `#` starts a comment. An entry of 8 letters or more is found anywhere, a shorter
  one only as whole words: `name*` and `*name` lift that at that end (needed for a script written without spaces).
  `!name` drops a brand name that is an everyday word. An entry without letters is an error.
- **What counts as the same name:** any case, accents or none, joined or with up to 40 characters that aren't letters
  between its words (`orchard-hall`, `OrchardHall`, a name over two lines of indented code), HTML tags or a string
  prefix there (`f"`), and `\uXXXX`, `%XX` or HTML codes for its letters.
- **What it reads:** the tracked files as they are on disk, and their paths; every commit since the last release
  (message, paths and each version of each file, so also a name added and then removed); the messages of the tags since
  then. The last release is the highest version tag (`v1.2.3`) that doesn't contain the commit being checked, so a
  release's own tag is checked too. `--since REF` starts after another commit, `--since root` reads the whole history.
- **What it says:** `path:line: word` for each place, and always the number of words. A place marked `(blob …)` is in an
  earlier version: `git log --find-object=<blob>` names its commits. The exit code is 0 when clean, 1 when it found a
  name, 2 when it couldn't check.
- **It runs only on the maintainer's computer:** in [`release_check.py`](#before-and-after-a-release), and in a git
  `pre-push` hook if the clone has one, so that a name is found before it is public. Such a hook should
  check the commits being pushed (each in a temporary worktree, with `NEUTRAL_WORDS` set from `--print-words`), since
  the script reads the checkout it is in and its `HEAD`.
- **Its limits:** a name in a commit keeps the check failing until the next release even once the file is fixed.
  It doesn't read binary files (images), branch names, commit authors or pull request texts, and it can't know a name
  nobody listed.

## CI

`.github/workflows/tests.yml` runs the whole suite on every push to `main`, `develop` or `task/**` and on pull
requests to `main` or `develop`: Python 3.12, the pinned versions, SQLite and a Postgres 16 service.

`.github/workflows/release.yml` builds the Docker image on a version tag (`v1.2.3`), which the image
keeps as its version, and publishes it to GitHub
Container Registry ([deployment.md](deployment.md)).

## Dependencies

- `requirements.txt` lists what the app needs, with minimum versions; `requirements-dev.txt` adds pytest,
  `pytest-xdist` (tests in parallel) and `ipykernel`, to run the query layer from a local Jupyter notebook (no notebook
  is tracked).
- `constraints.txt` pins the exact versions the tests passed on (a `pip freeze` of the dev venv, Python 3.12).
  Every install goes through it, so a deploy builds what was tested:

  ```bash
  .venv/bin/pip install -r requirements-dev.txt -c constraints.txt   # local
  pip install -r requirements.txt -c constraints.txt                 # the Dockerfile
  ```

- **Upgrading** (when needed, not on a schedule): in a fresh venv, install without the constraints
  (`pip install -U -r requirements-dev.txt`, or raise one package), run the tests on both databases, then regenerate
  the file: keep its two comment lines and replace the rest with `.venv/bin/pip freeze`. Commit it with any code
  changes the upgrade needed; the next release image builds with it.
- The venv uses Python 3.12, like the container (`python:3.12-slim`).
