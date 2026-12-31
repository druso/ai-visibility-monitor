"""Nothing worth reading is out of an assistant's reach: every table, every setting and every function a page reads with is
read by an MCP tool, or is listed here with the reason why not. A new table, setting or page function fails until one of the
two is true; a reason that no longer applies fails too."""
import ast
import sqlite3
from pathlib import Path

import test_mcp
from test_mcp import full   # noqa: F401: the fixture

import config
from accounts import roles
from figures import metrics
from operations import setup
from storage import db

SRC = Path(__file__).parent.parent / "src"
READING = ("figures", "operations")

TABLES_LEFT_OUT = {
    **dict.fromkeys(db.PRIVATE, "people, their sessions and their assistants: the People and account pages"),
    "coverage": "which cards each parser can read: for rates of ads and products, which no tool gives yet",
    "domains": "which route a site needs, for the scraper",
    "logs": "run logs, for editors on the web",
    "prepared_changes": "what waits for apply_change, which reads it on a connection of its own",
    "llm_batches": "Azure's batch files: what they did is in jobs and marks",
    "schema_version": "the database's own version",
}
FIGURES = "get_figures"
PAGE_FUNCTIONS_LEFT_OUT = {
    # Another function of the same figures answers it.
    "figures.actions.evidence": "get_actions gives answer_ids and page_id: get_answer, get_page",
    "figures.analyses.analysed": FIGURES + ": n", "figures.analyses.analyses": "get_analysis_setup: versions",
    "figures.analyses.by_prompt": FIGURES + ": by prompt", "figures.analyses.distribution": FIGURES,
    "figures.analyses.occurrence": FIGURES, "figures.analyses.stances": FIGURES, "figures.analyses.top_values": FIGURES,
    "figures.analyses.page_coverage": "get_health: analyses", "figures.metrics.coverage": "get_health: analyses",
    "figures.answers.prompt_answers": "find_answers: prompts", "figures.answers.prompt_grid": FIGURES + ": by prompt and engine",
    "figures.answers.first_named": FIGURES + ": first_mention by prompt and brand",
    "figures.basis.without_a_site": "said by the preview of edit_dashboard",
    "figures.answers.prompts": "get_config: prompts", "figures.evidence.brand_answers": "find_answers: brand",
    "figures.evidence.citations": "find_answers: site, page", "figures.evidence.field_items": "find_answers: fields",
    "figures.metrics.brand_rate": FIGURES, "figures.metrics.field_rate": FIGURES,
    "figures.metrics.headline_rate": FIGURES + ": the field itself", "figures.metrics.top_competitors": FIGURES + ": sort",
    "figures.seo.quadrants": FIGURES + ": its shares are metrics", "figures.sources.fetched": "get_health: collection, pages",
    "figures.sources.gap_matrix": "get_sources: gaps", "figures.windows.annotations": "get_config: notes",
    "operations.quality.evaluation": "get_analysis_setup: scores", "operations.setup.changes": "get_history",
    "operations.setup.labels_by_type": "get_config: sites", "operations.setup.switched_on": "get_config: prompts",
    "operations.status.replies": "get_health: collection, engines", "operations.status.source_health": "get_health: collection",
    "operations.status.source_health_alerts": "get_health: status",
    # Of the pages only.
    "figures.answers.brand_spans": "the brands marked in an answer's text",
    "figures.basis.light_versions": "whether a window mixes readings: get_config to_review counts the past answers",
    "figures.basis.perspective_options": "a selector", "figures.definitions.tooltip": "a hover text: get_data_model item",
    "operations.setup.read_otherwise": "the preview of an edit", "operations.setup.suggest_pattern": "a form's first value",
    "operations.setup.test_patterns": "the preview of an edit",
    # Left out on purpose.
    "operations.status.batches": "Azure's batch files", "operations.status.logs": "run logs, for editors on the web",
    "operations.status.log": "run logs, for editors on the web",
}


def test_every_table_is_read_by_a_tool_or_left_out_for_a_reason(full):   # noqa: F811
    reads = set()

    def connect():
        con = db.connect_readonly(full)
        con.set_authorizer(lambda action, table, *_: (action == sqlite3.SQLITE_READ and reads.add(table)) or sqlite3.SQLITE_OK)
        return con
    results = test_mcp.run(full, test_mcp.EVERY_CALL, connections={roles.READ: connect})
    assert not [text for err, text in results if err]
    con = db.connect_readonly(full)
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
              if not r[0].startswith(("sqlite_", "answers_fts"))}
    con.close()
    assert sorted(tables - reads - set(TABLES_LEFT_OUT)) == [], "no tool reads them"
    assert sorted(set(TABLES_LEFT_OUT) - (tables - reads)) == [], "left out here, though read or gone"


def test_every_setting_is_in_a_section_of_get_config(full):   # noqa: F811
    """Of the database: all that the code writes, and what both test worlds hold. Of settings.yaml: every key."""
    con = db.connect_readonly(full)
    stored = {r[0] for r in con.execute("SELECT key FROM settings")}
    con.close()
    known = {k + "x" if k.endswith(".") else k for _, keys in setup.SECTIONS.values() for k in keys}
    assert {k: setup.section_of("settings", k) for k in stored | known if setup.section_of("settings", k) == "settings"} == {}
    assert set(config.IN_TRACKING) - {"domain_types"} <= known   # that one is a table
    out = test_mcp.call(full, "get_config", section="deployment")
    assert set(out["settings"]) == {k.lower() for k in config.OVERRIDABLE}


# ---- What the pages read with ----------------------------------------------------------------------------------------

def _imports(tree):
    """{name: (module, None) or (module, name in it)} of a file's imports from the reading packages."""
    out = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] in READING:
            for a in node.names:
                is_module = SRC.joinpath(*node.module.split("."), f"{a.name}.py").exists()
                out[a.asname or a.name] = (f"{node.module}.{a.name}", None) if is_module else (node.module, a.name)
    return out


def _used(node, imports, module=None, own=()):
    """What a piece of code names of the reading packages, as "module.name"."""
    out = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and imports.get(n.value.id, (0, 0))[1] is None:
            out.add(f"{imports[n.value.id][0]}.{n.attr}")
        elif isinstance(n, ast.Name) and n.id in imports and imports[n.id][1]:
            out.add(".".join(imports[n.id]))
        elif isinstance(n, ast.Name) and n.id in own:
            out.add(f"{module}.{n.id}")
    return out


def _named_in(folder):
    out = set()
    for path in SRC.joinpath(folder).glob("*.py"):
        tree = ast.parse(path.read_text())
        out |= _used(tree, _imports(tree))
    return out


def _reading_code():
    """({"module.name": what it names} of everything at the top of the reading modules, those that are functions)."""
    names, functions = {}, set()
    for path in (p for folder in READING for p in SRC.joinpath(folder).glob("*.py")):
        tree, module = ast.parse(path.read_text()), f"{path.parent.name}.{path.stem}"
        top = {}
        for n in tree.body:
            if isinstance(n, (ast.FunctionDef, ast.ClassDef)):
                top[n.name] = n
            elif isinstance(n, ast.Assign):
                top |= {x.id: n for x in n.targets if isinstance(x, ast.Name)}
        for name, node in top.items():
            names[f"{module}.{name}"] = _used(node, _imports(tree), module, top)
            functions |= {f"{module}.{name}"} if isinstance(node, ast.FunctionDef) else set()
    return names, functions


def test_every_function_a_page_reads_with_is_reached_by_a_tool():
    names, functions = _reading_code()
    # get_figures finds a metric by its key.
    reached, todo = set(), [*_named_in("mcpserver"), *_named_in("questions"), *(f"{f.__module__}.{f.__name__}" for k, f in metrics.METRICS.items()
                                                       if k != "headline_rate")]
    while todo:
        name = todo.pop()
        if name in names and name not in reached:
            reached.add(name)
            todo += names[name]
    missing = {n for n in _named_in("dashboard/views") | _named_in("web") | _named_in("dashboards") if n in functions} - reached
    assert "figures.sources.top_domains" in reached and len(functions) > 100   # the search itself works
    assert sorted(missing - set(PAGE_FUNCTIONS_LEFT_OUT)) == [], "a page reads with it and no tool does"
    assert sorted(set(PAGE_FUNCTIONS_LEFT_OUT) - missing) == [], "left out here, though reached or gone"
