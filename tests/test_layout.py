"""The import directions between src/'s packages (docs/development.md, "Code layout"). A new import that
breaks them fails here: move the code to the right layer instead of widening the rule."""
import ast
from pathlib import Path

SRC = Path(__file__).parent.parent / "src"

# Entry scripts: run as `python src/<name>.py`; may import anything, imported by nothing in src/.
ENTRY = {"tick", "app", "collect", "rebuild", "labels", "scraper", "llm_analysis", "export", "mcp_server",
         "check_config"}

# Layer -> the first-party modules it may import (besides itself). Keys are packages or top-level modules;
# "extraction.parsers" is stricter than the rest of extraction: parsers are pure, and return extraction.model's objects.
ALLOWED = {
    "config": set(),
    "common": {"config"},
    "connectors": {"common", "config"},
    "storage": {"connectors", "config"},          # spend.py reads the connectors' prices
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
    "dashboard": {"llm", "storage", "common", "config"},   # llm: validate an edited analysis; field kinds
    "mcpserver": {"dashboard", "storage", "config"},       # dashboard: its queries only (test_mcp.py checks)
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


def test_dashboard_reads_never_import_streamlit():
    """The query layer, the statistics and the definitions are plain Python (notebooks, the MCP server); only
    the views and app.py use Streamlit."""
    pure = [*sorted((SRC / "dashboard" / "queries").rglob("*.py")), SRC / "dashboard" / "stats.py",
            SRC / "dashboard" / "definitions.py"]
    bad = []
    for path in pure:
        for node in ast.walk(ast.parse(path.read_text())):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                    [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            bad += [f"{path.relative_to(SRC)} imports {n}" for n in names if n.split(".")[0] == "streamlit"]
    assert not bad, "\n".join(bad)
