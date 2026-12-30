"""The import directions between src/'s packages (docs/development.md, "Code layout"). A new import that
breaks them fails here: move the code to the right layer instead of widening the rule."""
import ast
import re
from pathlib import Path

SRC = Path(__file__).parent.parent / "src"

# Entry scripts: run as `python src/<name>.py`; may import anything, imported by nothing in src/.
ENTRY = {"tick", "app", "collect", "redo", "configuration", "scraper", "llm_analysis", "export", "mcp_server",
         "check_config", "people"}

# Layer -> the first-party modules it may import (besides itself). Keys are packages or top-level modules;
# "extraction.parsers" is stricter than the rest of extraction: parsers are pure, and return extraction.model's objects.
ALLOWED = {
    "config": set(),
    "common": {"config"},
    "connectors": {"common", "config"},
    "storage": {"connectors", "llm", "common", "config"},   # spend.py: the connectors' prices; marks.py: the triggers
    "jobqueue": {"storage", "config"},
    "extraction.model": set(),
    "extraction.parsers": {"extraction.model", "common"},
    "extraction": {"extraction.parsers", "extraction.model", "storage", "common", "config"},
    "analysis": {"storage", "common", "config"},
    "scraping": {"connectors", "common", "config"},
    "collection": {"extraction", "extraction.parsers", "analysis", "connectors", "storage", "common", "config"},
    "llm": {"common", "config"},                   # pure: no connection
    "instance": {"llm", "storage", "analysis", "common", "config"},   # a configuration folder as a whole
    "tasks": {"jobqueue", "llm", "scraping", "analysis", "connectors", "storage", "common", "config"},
    "past": {"collection", "tasks", "analysis", "storage"},    # a request about the past, record by record
    "figures": {"llm", "storage", "common", "config"},     # llm: the kinds of an analysis's fields, its trigger
    "operations": {"figures", "analysis", "llm", "storage", "common", "config"},   # analysis: what a draft would read
    "dashboard": {"figures", "operations", "llm", "storage", "common", "config"},   # llm: validate an edited analysis
    "changes": {"operations", "storage"},     # knows no kind of change: each comes from its own layer
    "questions": {"figures", "operations", "storage", "config"},
    "dashboards": {"changes", "questions", "figures", "storage"},
    "mcpserver": {"changes", "dashboards", "questions", "figures", "operations", "accounts", "storage", "config"},
    "accounts": {"storage", "config"},
    "web": {"dashboards", "questions", "figures", "operations", "accounts", "storage", "config"},
}
FIRST_PARTY = {p.stem for p in SRC.glob("*.py")} | {p.name for p in SRC.iterdir() if (p / "__init__.py").exists()}


def layer(module):
    """The ALLOWED key a dotted module name belongs to."""
    return next((k for k in ("extraction.parsers", "extraction.model") if module.startswith(k)), module.split(".")[0])


def imports(path):
    """The first-party modules a file imports, as dotted names."""
    out = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            out |= {f"{node.module}.{a.name}" for a in node.names}
    return {m for m in out if m.split(".")[0] in FIRST_PARTY}


def test_import_directions():
    bad = []
    for path in sorted(SRC.rglob("*.py")):
        module = ".".join(path.relative_to(SRC).with_suffix("").parts).removesuffix(".__init__")
        if module in ENTRY:
            continue
        own = layer(module)
        assert own in ALLOWED, (f"{module}: no rule for layer {own}; add it to ALLOWED "
                                "(and to docs/development.md, 'Code layout')")
        for target in imports(path):
            to = layer(target)
            if to in ENTRY:
                bad.append(f"{module} imports the entry script {target}")
            elif to != own and to not in ALLOWED[own] and not (own == "extraction.parsers" and to == "extraction"
                                                               and target.startswith("extraction.parsers")):
                bad.append(f"{module} ({own}) imports {target} ({to})")
    assert not bad, "\n".join(bad)


def test_no_package_module_runs_as_a_script():
    """Package modules are imported, never run: a script's folder goes first on sys.path, where a module named like a
    stdlib one (connectors/web.py vs http, ...) would shadow it."""
    scripts = [str(p.relative_to(SRC)) for p in SRC.rglob("*.py")
               if p.parent != SRC and '__name__ == "__main__"' in p.read_text()]
    assert not scripts


def test_the_reads_never_import_streamlit():
    """The figures and the operations reads are plain Python (notebooks, the MCP server); only
    the views and app.py use Streamlit."""
    pure = [p for package in ("figures", "operations") for p in sorted((SRC / package).rglob("*.py"))]
    bad = []
    for path in pure:
        for node in ast.walk(ast.parse(path.read_text())):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                    [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            bad += [f"{path.relative_to(SRC)} imports {n}" for n in names if n.split(".")[0] == "streamlit"]
    assert not bad, "\n".join(bad)


# ---- Which tables a module names in its SQL ---------------------------------------------------------------------------

SQL_NAME = r"\b(?:FROM|JOIN|INTO|UPDATE|TABLE|REFERENCES|ON|EXISTS)\s+{}\b"
# replies and answers hold what doesn't count too: replies without an answer, answers replaced since, collections under
# way. Whoever reads them says why here; the rest reads the view current_answers.
WRITE = {"collection/replies.py", "collection/reading.py", "collection/redirects.py", "extraction/store.py"}
READ = {"operations/status.py": "the Pipeline page's collections and costs",
        "figures/answers.py": "any answer by its id, a replaced one too",
        "figures/raw.py": "a reply as it came, whatever became of it",
        "operations/collection.py": "every question of a collection, those without an answer too",
        "analysis/light.py": "the light analysis of an answer as it is stored",
        "storage/false_matches.py": "a confirmation belongs to the reply",
        "storage/marks.py": "what an output was made from, whichever answer counts now",
        "storage/health.py": "what failed or can't be read, and the questions asked whatever came back",
        "storage/spend.py": "money hangs off replies", "storage/retries.py": "failed replies tried again",
        "storage/export.py": "the search index of a whole copy"}


def sql_of(path):
    """The file with its adjacent string literals joined, so a statement over several lines is one text."""
    return re.sub(r"[\"']\s*\n\s*[fr]?[\"']", "", path.read_text())


def naming(names):
    pattern = re.compile(SQL_NAME.format(f"(?:{'|'.join(names)})"))
    return {str(p.relative_to(SRC)) for p in SRC.rglob("*.py") if pattern.search(sql_of(p))}


def test_only_these_modules_read_replies_and_answers_past_the_view():
    assert naming(["replies", "answers"]) == WRITE | set(READ)


# Where the dashboard and the MCP server read a brand's kind or a domain's label of today, and why. A figure takes them
# from the record: mentions.kind, question_brands.kind, answer_sites.
OF_TODAY = {"operations/setup.py": "the Configuration page shows the setup as it is",
            "operations/quality.py": "false_matches(): a brand once, with its kind of today",
            "operations/status.py": "how many labels the database has",
            "dashboard/views/common.py": "one colour per brand"}


def test_no_figure_reads_todays_kinds_or_labels():
    today = re.compile(r"\b(?:b|br|brands)\.kind\b|" + SQL_NAME.format("domain_labels"))
    found = {str(p.relative_to(SRC)) for folder in ("figures", "operations", "dashboard", "mcpserver") for p in (SRC / folder).rglob("*.py")
             if today.search(sql_of(p))}
    assert found == set(OF_TODAY)


def test_the_names_of_earlier_releases_are_gone():
    """The tables, and the columns that named them. One place knows an old one: the check that refuses its database."""
    assert not naming(["runs", "responses", "source_redirects", "page_versions"])
    old = re.compile(r"\b(?:source_redirects|page_versions|response_id|version_id|current_version_id|run_id|"
                     r"extracted_hash)\b|[\"']responses[\"']")
    found = [(str(p.relative_to(SRC)), m.group()) for p in SRC.rglob("*") if p.suffix in (".py", ".sql")
             for m in old.finditer(p.read_text())]
    assert found == [("storage/db.py", '"responses"')]
    facts = re.compile(r"\b(?:page_facts|answer_facts|source_facts|p(?:rompts)?\.branded)\b")
    assert not [str(p.relative_to(SRC)) for p in SRC.rglob("*") if p.suffix in (".py", ".sql")
                and facts.search(p.read_text())]
    schemas = "".join((SRC / "storage" / f).read_text() for f in ("schema.sql", "schema_pg.sql"))
    assert not re.search(SQL_NAME.format("(?:runs|responses)"), schemas)


def test_one_module_says_which_record_needs_which_analysis():
    """A trigger is evaluated where the marks are written; whoever else needs to know reads the marks."""
    calls = re.compile(r"\btriggers\.where\(|\bfrom llm\.triggers import\b.*\bwhere\b")
    assert {str(p.relative_to(SRC)) for p in SRC.rglob("*.py") if calls.search(p.read_text())} == {"storage/marks.py"}
    gone = re.compile(r"\b(?:analysis_results|is_current|reanalyse)\b")
    assert not [str(p.relative_to(SRC)) for p in SRC.rglob("*") if p.suffix in (".py", ".sql")
                and gone.search(p.read_text())]


# Whose edits a table says, in the column `editor`, or the database role of that name (mcp_server.py): not the role of a
# person.
EDITOR_COLUMN = {"changes.py", "mcp_server.py", "storage/service_role.py", "dashboard/views/common.py", "dashboard/views/configuration.py",
                 "dashboard/views/pipeline.py", "mcpserver/setup.py", "operations/setup.py", "redo.py",
                 "storage/redo_requests.py", "web/configuration.py", "history.html"}


def test_a_role_is_named_in_one_module():
    """Elsewhere the code asks accounts.roles.allows() for a permission, so that roles can change in one place."""
    from accounts import roles
    found = {}
    for path in SRC.rglob("*.py"):
        name = str(path.relative_to(SRC))
        found[name] = {node.value for node in ast.walk(ast.parse(path.read_text()))
                       if isinstance(node, ast.Constant) and node.value in roles.ROLES}
    for path in (SRC / "web" / "templates").rglob("*.html"):
        found[path.name] = {r for r in roles.ROLES
                            if re.search(rf"[\"']{r}[\"']|\broles\.{r}\b", path.read_text(), re.I)}
    assert {name for name, names in found.items() if names - ({"editor"} if name in EDITOR_COLUMN else set())} == {
        "accounts/roles.py"}
