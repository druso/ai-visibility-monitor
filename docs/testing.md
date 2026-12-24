# Tests and dependencies

## Running the tests

```bash
DATABASE_URL= .venv/bin/pytest            # SQLite only; the Postgres tests are skipped
```

`DATABASE_URL=` (empty) forces SQLite, so the tests never reach the real database. They need no keys and no network:
the connectors are faked.

**On Postgres too.** A hosted instance usually runs on Postgres, which has code paths SQLite doesn't: the `PgConnection` wrapper,
`schema_pg.sql`, `FOR UPDATE SKIP LOCKED` claims, the tick's advisory lock, `tsvector` search, and copying databases
both ways. Set `TEST_DATABASE_URL` to a throwaway local Postgres, and these run as well:

```bash
docker run -d --name geo-test-pg -e POSTGRES_PASSWORD=test -e POSTGRES_DB=geo_test -p 127.0.0.1:5434:5432 postgres:16
DATABASE_URL= TEST_DATABASE_URL=postgresql://postgres:test@localhost:5434/geo_test .venv/bin/pytest
```

- Each test run creates its own database next to the one named in the URL (`geo_test_<pid>`), wipes it
  (`DROP SCHEMA public CASCADE`) before each test that uses it, and drops it at the end; a run that died leaves its
  database to the next run, which drops it. So several runs at once (worktrees) don't clash. The user needs the
  right to create databases and roles (a role belongs to the whole server: a test that makes one gives it a name of its
  own and drops it, even when it fails). `tests/conftest.py` refuses a host other than `localhost` / `127.0.0.1` /
  `::1` / `postgres` (a container reached by its service name; CI connects on `localhost:5432`), and a database name without
  `test`.
- **In parallel:** add `-n 4` (pytest-xdist; about half the CPUs). Each worker is a process of its own, so it gets its
  own database and data folder.
- What runs on it: the fixtures parametrised with `conftest.DATABASES` (`test_collection.py`, `test_analyse.py`,
  `test_metrics.py`, `test_redirects.py`, `test_spend.py`, `test_health.py`: collection end to end, the LLM queue and its
  batches, every dashboard metric and search, the recorded costs and the Azure limit, source health per engine), plus
  `test_postgres.py` (schema applied twice, claims that skip locked rows, the advisory lock, SQLite → Postgres →
  SQLite copies with every table and row).
- To run another test module on both databases, give its database fixture `params=DATABASES` and open the
  connection with `conftest.database(request.param, path)`.

## Before and after a release

`scripts/release_check.py` runs every check a release needs, against the instances' folders given as arguments
(clones or worktrees that each have `config/`, `instance_tests/` and a `Dockerfile`). When to use it:
[deployment.md](deployment.md#releasing). It needs Docker, and it never merges, tags, pushes or deploys.

```bash
.venv/bin/python scripts/release_check.py <instance folder>...                  # before the tag
.venv/bin/python scripts/release_check.py --image vX.Y.Z <instance folder>...   # once the image is published
```

- **Before the tag,** from a checkout of `develop`: the core's tests in parallel on SQLite and on a throwaway Postgres
  it starts itself, then each instance's `instance_tests` against this code. It doesn't start unless the branch is
  `develop`, equal to `origin/develop`. It ends with the commit it checked and a draft of the tag's message: the merges
  since the highest version tag. For an instance that must adapt to the release, pass the worktree of the branch that
  raises its pin.
- **With `--image`,** each instance's image is built on that release and its tests run inside it. The instance's
  `Dockerfile` must take the version from `ARG CORE_VERSION` in its `FROM`. It warns when the `Dockerfile` pins another
  version, since that one is what gets deployed.
- **In both,** it doesn't start if a checkout it tests has uncommitted changes, and the result is void if one changes
  while it runs. A skipped or deselected test counts as a failure. The shell's `GEO_*`, `PYTEST_*` and database
  variables don't reach the tests.
- Every check runs even if one fails, with a line each and the output of those that failed; the exit code is 1 on any
  failure. A command that hangs is stopped at its time limit. However the script ends, Ctrl-C and `kill -9` included,
  the processes, containers, images and temporary files it made are removed.
- A new check is a function that returns whether it passed, one line and its output, added to the list in `main()`.

## Test data

The tests never read an instance's configuration or data: `tests/conftest.py` sets `GEO_DATA_DIR` to a temporary
folder and `GEO_CONFIG_DIR` to `tests/config/`, a
configuration of its own around a fictional brand (Orchard Hall, in a fictional country, Valdoria, with competitors and
properties of its own): `brands.json`, 20 prompts, a few domain labels, and a test analysis `orchard_hall` with three
synthetic eval cases. The fixtures in `tests/fixtures/` (engine replies, answers, LLM replies, stored pages) are all
written by hand in the same fictional world, shaped like what the providers and engines return: a provider reply keeps
only the structure the parser reads (for an Oxylabs Google reply, the markdown around the AI answer and the json's
AI Overview fragments). No fixture comes from an instance's collected data: when a new reply shape needs a test, write
a small reply of that shape.

**A new instance's first screens** are tested by `tests/test_empty_states.py`: every dashboard page (with and
without a perspective) and every MCP tool on a database with the test configuration and a run whose jobs are all
still queued, but no answers, pages or analysis results, with and without an analysis loaded. Each shows an empty
state or a one-line reason, never an exception. A new page or tool belongs in its lists.

**An instance's own configuration** is not tested here. An instance can keep checks of its own next to its
configuration folder, in `instance_tests/`, and run them against the core's code with `GEO_CONFIG_DIR` set: `src/` of
the core checkout that `GEO_CORE_DIR` names (their `conftest.py` puts it on the path), or the image's `/app/src`. For
example that its brands compile, its seed files fill an empty database
(`storage.db.seed`), every analysis loads (`llm.definitions.load`), every eval case builds a request and its
expectations fit the analysis's schema (`llm.evaluate.build_request()`, `check()`), and the core's files name none of
its brands, sites or places.

## Checks on the code and the docs

Some tests read files rather than run code:

- `tests/test_schema.py`: `schema.sql` (SQLite) and `schema_pg.sql` (Postgres) define the same tables, columns and
  views.
- `tests/test_layout.py`: imports go one way between packages ([development.md](development.md#code-layout)).
- `tests/test_docs.py`: every relative link and anchor in the tracked Markdown resolves, and no tracked file points
  at local, untracked notes (everything needed is in these docs and the README).

## CI

`.github/workflows/tests.yml` runs the whole suite on every push to `main`, `develop` or `task/**` and on pull
requests to `main` or `develop`: Python 3.12, the pinned versions, SQLite and a Postgres 16 service. `.github/workflows/release.yml` builds
the Docker image on a version tag (`v1.2.3`) and publishes it to GitHub Container Registry
([deployment.md](deployment.md)).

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
