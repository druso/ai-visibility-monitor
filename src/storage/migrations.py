"""Changes to an existing database that schema.sql and schema_pg.sql can't make, as they only add: run by storage/db.py
before it applies them. Each looks at what the database has and does nothing where it doesn't apply, so it is safe to
run again."""


def before_schema(con, postgres):
    """The caller holds the transaction on Postgres and commits. On SQLite each change is a transaction of its own."""
    source_roles(con, postgres)
    linked_count(con, postgres)


def _columns(con, table, postgres):
    if postgres:
        return {r[0] for r in con.execute("SELECT column_name FROM information_schema.columns "
                                          "WHERE table_schema = current_schema() AND table_name = ?", (table,))}
    return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}


def linked_count(con, postgres):
    """answer_facts.n_inline is n_linked."""
    if "n_inline" in _columns(con, "answer_facts", postgres):
        con.execute("ALTER TABLE answer_facts RENAME COLUMN n_inline TO n_linked")


# sources.source_type (cited: the engine's list; inline: linked in the text; listed) with one row per page and type ->
# role, marked and linked with one row per page. Of a page's rows the first of cited, inline, listed is kept, with its
# id; the others give it their URLs, their quotes (the rows themselves, so their checks stay) and what it lacks. What
# they leave is deleted here: SQLite runs this with foreign keys off, so nothing cascades.
_KEEP = "CASE role WHEN 'cited' THEN 1 WHEN 'inline' THEN 2 ELSE 3 END"
_ROLES = f"""
CREATE TEMP TABLE source_merge AS
    SELECT id AS old_id, keep_id FROM (
        SELECT id, FIRST_VALUE(id) OVER (PARTITION BY response_id, page_id ORDER BY {_KEEP}) AS keep_id FROM sources) x
    WHERE id <> keep_id;
CREATE INDEX ix_source_merge ON source_merge(keep_id);
UPDATE sources SET marked = CASE WHEN role = 'cited' THEN 1 ELSE 0 END,
                   linked = CASE WHEN role = 'inline' OR EXISTS (
                       SELECT 1 FROM source_merge m JOIN sources o ON o.id = m.old_id
                       WHERE m.keep_id = sources.id AND o.role = 'inline') THEN 1 ELSE 0 END;
UPDATE sources SET
    title = COALESCE(NULLIF(title, ''), (SELECT MIN(NULLIF(o.title, '')) FROM source_merge m
                                         JOIN sources o ON o.id = m.old_id WHERE m.keep_id = sources.id), title),
    source_name = COALESCE(source_name, (SELECT MIN(o.source_name) FROM source_merge m
                                         JOIN sources o ON o.id = m.old_id WHERE m.keep_id = sources.id)),
    description = COALESCE(description, (SELECT MIN(o.description) FROM source_merge m
                                         JOIN sources o ON o.id = m.old_id WHERE m.keep_id = sources.id))
    WHERE id IN (SELECT keep_id FROM source_merge);
{{moves}}
DELETE FROM quote_checks WHERE quote_id IN (SELECT q.id FROM quotes q JOIN source_merge m ON m.old_id = q.source_id);
DELETE FROM quotes WHERE source_id IN (SELECT old_id FROM source_merge);
DELETE FROM source_urls WHERE source_id IN (SELECT old_id FROM source_merge);
DELETE FROM source_facts WHERE source_id IN (SELECT old_id FROM source_merge);
DELETE FROM sources WHERE id IN (SELECT old_id FROM source_merge);
UPDATE sources SET role = 'cited' WHERE role = 'inline';
CREATE TEMP TABLE source_rank AS
    SELECT id, ROW_NUMBER() OVER (PARTITION BY response_id, role ORDER BY marked DESC, rank, id) AS n FROM sources;
CREATE UNIQUE INDEX ix_source_rank ON source_rank(id);
UPDATE sources SET rank = (SELECT n FROM source_rank x WHERE x.id = sources.id);
DROP TABLE source_rank;
DROP TABLE source_merge
"""
# A row of `table` moves to the kept source, after its own, unless it has the same already (then the first one of the
# moved ones, as a page can have three rows); what is left goes with the source it hangs off.
_MOVE = """
CREATE TEMP TABLE child_move AS
    SELECT id, keep_id, top + ROW_NUMBER() OVER (PARTITION BY keep_id{kind} ORDER BY old_id, position) AS position
    FROM (
        SELECT c.id, m.keep_id, m.old_id, c.position{ckind},
               COALESCE((SELECT MAX(position) FROM {table} k WHERE k.source_id = m.keep_id{same_kind}), 0) AS top,
               ROW_NUMBER() OVER (PARTITION BY m.keep_id, c.{text}{ckind} ORDER BY m.old_id) AS copy
        FROM {table} c JOIN source_merge m ON m.old_id = c.source_id
        WHERE NOT EXISTS (SELECT 1 FROM {table} k WHERE k.source_id = m.keep_id AND k.{text} = c.{text}{same_kind})) x
    WHERE copy = 1;
CREATE UNIQUE INDEX ix_child_move ON child_move(id);
UPDATE {table} SET source_id = (SELECT keep_id FROM child_move v WHERE v.id = {table}.id),
                   position = (SELECT position FROM child_move v WHERE v.id = {table}.id)
    WHERE id IN (SELECT id FROM child_move);
DROP TABLE child_move;
"""
_MOVES = _MOVE.format(table="source_urls", text="url", kind="", ckind="", same_kind="") + \
    _MOVE.format(table="quotes", text="text", kind=", kind", ckind=", c.kind", same_kind=" AND k.kind = c.kind")

# SQLite can't drop a UNIQUE or NOT NULL: the table is made again, under the same name for those that reference it.
_SQLITE_TABLE = """
CREATE TABLE sources_new (
    id INTEGER PRIMARY KEY, response_id INTEGER NOT NULL REFERENCES responses(id) ON DELETE CASCADE,
    page_id INTEGER NOT NULL REFERENCES pages(id), role TEXT, marked INTEGER, linked INTEGER, rank INTEGER NOT NULL,
    title TEXT, source_name TEXT, description TEXT, UNIQUE (response_id, page_id));
INSERT INTO sources_new (id, response_id, page_id, role, marked, linked, rank, title, source_name, description)
    SELECT id, response_id, page_id, role, marked, linked, rank, title, source_name, description FROM sources;
DROP TABLE sources;
ALTER TABLE sources_new RENAME TO sources
"""


def _run(con, script):
    for statement in script.split(";"):
        if statement.strip():
            con.execute(statement)


def source_roles(con, postgres):
    if postgres:
        _source_roles(con, postgres)
        return
    con.commit()
    con.execute("PRAGMA foreign_keys = OFF")   # else dropping the old table deletes what hangs off its rows
    try:
        con.execute("BEGIN IMMEDIATE")
        _source_roles(con, postgres)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    finally:
        con.execute("PRAGMA foreign_keys = ON")


def _source_roles(con, postgres):
    if "source_type" not in _columns(con, "sources", postgres):
        return
    con.execute("DROP VIEW IF EXISTS source_details")   # the schema creates it again
    _run(con, "ALTER TABLE sources RENAME COLUMN source_type TO role; ALTER TABLE sources ADD COLUMN marked INTEGER; "
              "ALTER TABLE sources ADD COLUMN linked INTEGER")
    _run(con, _ROLES.format(moves=_MOVES))
    if not postgres:
        _run(con, _SQLITE_TABLE)
        return
    for (name,) in con.execute("SELECT conname FROM pg_constraint WHERE conrelid = 'sources'::regclass "
                               "AND contype = 'u'").fetchall():
        con.execute(f'ALTER TABLE sources DROP CONSTRAINT "{name}"')
    _run(con, "ALTER TABLE sources ALTER COLUMN role DROP NOT NULL; "
              "ALTER TABLE sources ADD UNIQUE (response_id, page_id)")
