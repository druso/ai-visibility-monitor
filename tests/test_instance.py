"""An instance's configuration folder as a whole (src/instance.py): what check() finds in it, the command
src/check_config.py, and the four functions an instance's own tests may use (docs/testing.md)."""
import csv
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import config
import instance
import worlds
from conftest import DATABASES, database
from storage import config_tables as ct
from storage import db

SCRIPT = Path(__file__).parent.parent / "src" / "check_config.py"
ED = "Tester"


@pytest.fixture
def folder(tmp_path):
    """The test configuration, to spoil."""
    copy = Path(shutil.copytree(config.CONFIG_DIR, tmp_path / "config"))
    yield copy
    for path in (copy / "analyses", copy / HALL):   # readable again, for pytest to remove it
        path.chmod(0o755)


def edit(folder, name, old, new):
    path = folder / name
    text = path.read_text(encoding="utf-8")
    assert old in text, (name, old)
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def put(name, text):
    return lambda folder: (folder / name).write_text(text, encoding="utf-8")


def add(name, line):
    return lambda folder: (folder / name).write_text((folder / name).read_text(encoding="utf-8") + line + "\n",
                                                     encoding="utf-8")


def swap(name, old, new):
    return lambda folder: edit(folder, name, old, new)


def drop(name):
    return lambda folder: (folder / name).unlink()


def brand(value, name="Foo Garden"):
    def change(folder):
        brands = json.loads((folder / "brands.json").read_text(encoding="utf-8"))
        (folder / "brands.json").write_text(json.dumps({**brands, name: value}), encoding="utf-8")
    return change


def only_a_competitor(folder):
    put("brands.json", '{"Foo Garden": {"kind": "competitor", "patterns": ["foo"]}}')(folder)
    drop("domain_types.csv")(folder)                       # whose brands would be unknown
    edit(folder, f"{HALL}/analysis.yaml", "brands: [Orchard Hall]", "brands: [Foo Garden]")


HALL = "analyses/orchard_hall"
CASES = f"{HALL}/eval/cases.yaml"

PROBLEMS = [
    # brands.json
    (put("brands.json", "{"), "brands.json: "),
    (put("brands.json", "[]"), "brands.json: "),
    (only_a_competitor, "brands.json: no brand of kind own"),
    (brand(["foo"]), "brands.json: Foo Garden must be a mapping"),
    (brand({"kind": "rival", "patterns": ["foo"]}), "brands.json: Foo Garden: kind must be one of own, "),
    (brand({"kind": "competitor", "patterns": []}), "Foo Garden: a brand needs at least one pattern"),
    (brand({"kind": "competitor", "patterns": ["foo("]}), "not a valid regular expression"),
    (brand({"kind": "competitor", "patterns": ["foo\0"]}), "Foo Garden: a text holds a character that can't be stored"),
    (brand({"kind": "competitor", "patterns": ["foo"]}, name=" "), "brands.json: "),
    # prompts.csv
    (put("prompts.csv", "number,text\n1,Which garden?\n"), "prompts.csv"),
    (add("prompts.csv", "21,A,G"), "prompts.csv, line 22: "),
    (add("prompts.csv", "21,A,G,Which garden, or which park?,,,,1"), "prompts.csv, line 22: "),
    (add("prompts.csv", "0,A,G,Which garden?,,,,1"), "prompts.csv, line 22: "),
    (add("prompts.csv", "21,,G,Which garden?,,,,1"), "prompts.csv, line 22: "),
    (add("prompts.csv", "21,A,G,Which garden?,,nope,,1"), "prompts.csv, line 22: no analysis folder 'nope'"),
    (add("prompts.csv", "1,A,G,Which garden?,,,,1"), "prompts.csv, line 22: prompt number 1 is already on line 2"),
    (add("prompts.csv", "21,A,G, ,,,,1"), "prompts.csv, line 22: "),
    (add("prompts.csv", "21,A,G,What are the best gardens in Valdoria right now?,,,,1"),
     "prompts.csv, line 22: the same text as line 2"),
    (add("prompts.csv", "21,A,G,Which garden?,,,,0"), "prompts.csv, line 22: "),
    (add("prompts.csv", "21,A,G,Which garden?,,,,1e300"), "prompts.csv, line 22: the weight must be a number"),
    (add("prompts.csv", "3000000000,A,G,Which garden?,,,,1"), "prompts.csv, line 22: the number must be"),
    (add("prompts.csv", "21,A,G,Which\0garden?,,,,1"), "prompts.csv: can't be read: it holds a NUL"),
    # domain_types.csv
    (add("domain_types.csv", "a.example,shop,,hand,"), "unknown type 'shop'"),
    (add("domain_types.csv", "not a domain,forum,,hand,"), "domain_types.csv, line "),
    (add("domain_types.csv", "a.example,official,Nope Gardens,hand,"), "'Nope Gardens' is not a tracked brand"),
    (add("domain_types.csv", "orchardhall.com,forum,,hand,"), "orchardhall.com is listed twice"),
    # settings.yaml (tests/test_configuration.py has every rule)
    (put("settings.yaml", "locations: ["), "settings.yaml: "),
    (add("settings.yaml", "engines: [gemni]"), "settings.yaml: unknown engine 'gemni' (known: "),
    # tracking.yaml (tests/test_config_files.py has every rule)
    (put("tracking.yaml", "schedule: ["), "tracking.yaml: can't be read"),
    (add("tracking.yaml", "engines: [chatgpt]"), "tracking.yaml: unknown setting 'engines' (known: schedule, "),
    (add("tracking.yaml", "perspective: Rosewood Gardens"), "tracking.yaml: perspective: 'Rosewood Gardens' is a "),
    (add("tracking.yaml", "perspective: Nobody"), "tracking.yaml: perspective: 'Nobody' is no tracked brand"),
    (add("tracking.yaml", "main_analysis: gone"), "tracking.yaml: main_analysis: there is no analysis 'gone'"),
    # an analysis folder
    (put(f"{HALL}/report.yaml", ""), f"{HALL}/report.yaml: "),
    (swap(f"{HALL}/report.yaml", "field: prominence", "field: mood"), "'mood'"),
    (swap(f"{HALL}/report.yaml", "value: key", "value: main"), "'main'"),
    (swap(f"{HALL}/report.yaml", "enum: risk", "enum: hazard"), "'hazard'"),
    (swap(f"{HALL}/report.yaml", "quote: quote", "ignore: [rain]"), "risks.ignore: 'rain' is no value of risks"),
    (swap(f"{HALL}/report.yaml", "quote: quote", "ignore: price"), "risks.ignore must be a list of values"),
    (swap(f"{HALL}/report.yaml", "value: key\n", "\n"), f"{HALL}/report.yaml: headline needs value"),
    (swap(f"{HALL}/report.yaml", "weak: [passing]", "weak: [faint]"), "headline.weak: 'faint' is no value of "),
    (swap(f"{HALL}/report.yaml", "weak: [passing]", "weak: [no]"), "headline.weak: False is no value of prominence"),
    (swap(f"{HALL}/report.yaml", "weak: [passing]", "weak: [key]"), "headline.weak: 'key' is the headline value"),
    (swap(f"{HALL}/report.yaml", "weak: [passing]", "weak: passing"), "headline.weak must be a list of values"),
    (swap(f"{HALL}/report.yaml", "weak: [none, negative]", "weak: [absent]"), "stances.weak: 'absent' is no value of "),
    (swap(f"{HALL}/report.yaml", "weak: [none, negative]", "weak:"), "stances.weak must be a list of values"),
    (swap(f"{HALL}/report.yaml", "_field: missed_brands", "_field: risks"), "no top-level list of texts 'risks'"),
    (swap(f"{HALL}/report.yaml", "_field: missed_brands", "_field:"), "missed_brands_field must be a text"),
    (put(f"{HALL}/explain.yaml", "prominence: {values: [key]}"), f"{HALL}/explain.yaml: "),
    (put(f"{HALL}/analysis.yaml", "trigger: ["), f"{HALL}/analysis.yaml: "),
    (put(f"{HALL}/schema.json", "{"), f"{HALL}/schema.json: "),
    (drop(f"{HALL}/prompt.md"), f"{HALL}"),
    (swap(f"{HALL}/analysis.yaml", "brands: [Orchard Hall]", "brands: [Orchard Hal]"), f"{HALL}/analysis.yaml: "),
    (add(f"{HALL}/report.yaml", "future: {since: 2026-01-01}"), "future.since: 2026-01-01 can't be stored"),
    (add(f"{HALL}/report.yaml", "future: 2026-13-45"), f"{HALL}/report.yaml: "),
    (put(f"{HALL}/explain.yaml", "prominence: {values: {yes: good, unclear: u}}"),
     "prominence.values: the key True must be a text: put it in quotes"),
    (put(f"{HALL}/explain.yaml", "prominence: 2026-13-45"), f"{HALL}/explain.yaml: "),
    (put(f"{HALL}/explain.yaml", "prominence: &a {again: *a}"), f"{HALL}/explain.yaml: it contains itself"),
    (add(f"{HALL}/analysis.yaml", "stopper: 2026-13-45"), f"{HALL}/analysis.yaml: "),
    (swap(f"{HALL}/analysis.yaml", "description: ", "description: 2026-01-01 #"), "`description` must be a text"),
    (add(f"{HALL}/analysis.yaml", "on: 1\nfoo: 2"), "unknown keys [True, 'foo']"),
    (lambda folder: (folder / HALL).chmod(0), f"{HALL}: can't be read"),
    (lambda folder: (folder / "analyses").chmod(0), "analyses: can't be read"),
    # its eval
    (add(CASES, "- 2026-13-45"), f"{CASES}: can't be read"),
    (put(CASES, "- id: ["), f"{CASES}: "),
    (swap(CASES, "- id: p2-booking-guide-pointer", "- id: p3-crowded-control"), "p3-crowded-control"),
    (drop(f"{HALL}/eval/cases/p3-crowded-control.md"), "p3-crowded-control"),
]


@pytest.mark.parametrize("spoil, message", PROBLEMS, ids=range(len(PROBLEMS)))
def test_one_fault_is_one_problem(folder, spoil, message):
    spoil(folder)
    problems, _ = instance.check(folder)
    assert len(problems) == 1 and message in problems[0], problems


@pytest.mark.parametrize("change, message", [
    (add(f"{HALL}/report.yaml", "future: {field: x}"), f"{HALL}/report.yaml: unknown section 'future', ignored"),
    (put("prompt.csv", ""), "prompt.csv: not a name the core reads, ignored"),
    (put(f"{HALL}/reports.yaml", ""), f"{HALL}/reports.yaml: not a name the core reads, ignored"),
    (put(f"{HALL}/views.sql", ""), f"{HALL}/views.sql: not a name the core reads, ignored"),
    (swap(CASES, "absent: [booking]", "absent: [bookings]"), f"{CASES}: case "),
])
def test_what_the_core_ignores_is_a_warning(folder, change, message):
    change(folder)
    problems, warnings = instance.check(folder)
    assert not problems and len(warnings) == 1 and message in warnings[0], warnings


NOT_LOADED = drop("brands.json")   # valid, yet the start leaves the analysis: the brand its trigger names isn't tracked
VALID = [   # odd, and fine
    NOT_LOADED, drop("domain_types.csv"), drop("prompts.csv"), drop(f"{HALL}/report.yaml"),
    add(f"{HALL}/report.yaml", "future: {since: '2026-01-01', on_top: [1, 2.5, null, yes]}"),
    swap(f"{HALL}/report.yaml", "weak: [passing]", "weak: []"),
    swap(f"{HALL}/report.yaml", "missed_brands_field: missed_brands", ""),
    swap(f"{HALL}/report.yaml", "  quote: quote\n", ""),
    put(f"{HALL}/explain.yaml", "prominence: {values: {'yes': good, 'no': bad, unclear: u}}"),
    add("tracking.yaml", "perspective: null"),
    add("prompts.csv", "1000000000,A,G,Which garden?,,,,1000"),
    swap(f"{HALL}/analysis.yaml", "description: ", "description: # "),
    swap(f"{HALL}/prompt.md", "a", "a\u2028\U0001f33f"),
]


@pytest.mark.parametrize("kind", DATABASES)
@pytest.mark.parametrize("change", [*VALID, *(spoil for spoil, _ in PROBLEMS)], ids=range(len(VALID) + len(PROBLEMS)))
def test_a_folder_the_check_calls_valid_is_loaded(folder, tmp_path, monkeypatch, capsys, kind, change):
    """And one it doesn't is refused in words: the seed raises nothing else."""
    change(folder)
    problems, _ = instance.check(folder)
    assert not (change in VALID and problems), problems
    worlds.configure(monkeypatch, folder)
    with database(kind, tmp_path / "t.db") as con:
        try:
            db.seed(con)
        except ct.ConfigError:
            assert problems
        loaded = con.execute("SELECT COUNT(*) FROM analyses").fetchone()[0]
    said = capsys.readouterr().out
    if not problems:
        assert (loaded == 0) == ("Not loaded" in said) == (change is NOT_LOADED), said


def test_without_brands_the_names_are_not_checked(folder):
    (folder / "brands.json").unlink()
    problems, warnings = instance.check(folder)
    assert not problems and len(warnings) == 1 and warnings[0].startswith("no brands.json")


def test_what_depends_on_an_unreadable_file_is_not_checked(folder):
    put("brands.json", "{")(folder)
    put("tracking.yaml", "domain_types: [dealer]\nperspective: Nobody\n")(folder)
    problems, _ = instance.check(folder)
    assert [p.partition(":")[0] for p in problems] == ["brands.json", "tracking.yaml"], problems


def board(text, name="mine.yaml"):
    def change(folder):
        (folder / "dashboards").mkdir(exist_ok=True)
        put(f"dashboards/{name}", text)(folder)
    return change


def test_the_dashboards_are_checked_with_their_modules_by_the_command(folder):
    good = "title: Mine\nmodules:\n- {shows: figure, title: Seen, measures: [visibility]}\n"
    board(good)(folder)
    assert instance.check(folder) == ([], [])
    board(good, "mine.yml")(folder)
    assert instance.check(folder) == ([], ["dashboards/mine.yml: not a name the core reads, ignored"])
    board(good.replace("figure", "pie"))(folder)
    board("title: Mine\nmodules: 3\ncolour: red\n", "Not A Key.yaml")(folder)
    lines = command(folder).stdout
    assert "dashboards/mine.yaml: module 1: shows is one of" in lines and lines.count("dashboards/Not A Key.yaml: ") == 3


def test_a_folder_with_only_dashboards_is_not_empty(tmp_path):
    board("title: Mine\nmodules: []\n")(tmp_path)
    assert not instance.is_empty(tmp_path)


def test_the_check_leaves_the_settings_as_they_were(folder):
    add("settings.yaml", "engines: [chatgpt]")(folder)
    before = {name: getattr(config, name) for name in config.OVERRIDABLE}
    instance.check(folder)
    assert {name: getattr(config, name) for name in config.OVERRIDABLE} == before


# ---- The command ---------------------------------------------------------------------------------------------------

def command(*args, **env):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True, timeout=60,
                          env={**os.environ, **env})


def test_a_folder_with_many_faults_lists_them_all(folder):
    for spoil in (brand({"kind": "rival", "patterns": ["foo("]}), add("prompts.csv", "1,A,G,Which garden?,,nope,,0"),
                  add("domain_types.csv", "a.example,shop,,hand,"), add("domain_types.csv", "b.example,shop,,hand,"),
                  add("settings.yaml", "engines: [gemni]\nlocations: [GB, DE]"),
                  add(f"{HALL}/report.yaml", "future: {field: x}"), put(f"{HALL}/schema.json", "{")):
        spoil(folder)
    run = command(folder)
    lines = run.stdout.splitlines()
    assert run.returncode == 1 and not run.stderr
    for text in ("kind must be one of", "not a valid regular expression", "prompt number 1 is already on line 2",
                 "no analysis folder 'nope'", "weight", "domain_types.csv, line 26", "domain_types.csv, line 27",
                 "unknown engine 'gemni'",
                 "locations takes one country: the figures would add up several", f"{HALL}/schema.json"):
        assert sum(text in line for line in lines) == 1, (text, run.stdout)
    assert f"warning: {HALL}/report.yaml: unknown section 'future', ignored" in lines
    assert lines[-1] == f"{folder}: 10 problems, 1 warning"


def test_a_valid_folder_and_an_empty_one(tmp_path):
    run = command(config.CONFIG_DIR)
    assert (run.returncode, run.stdout, run.stderr) == (0, f"{config.CONFIG_DIR}: valid\n", "")
    run = command(GEO_CONFIG_DIR=str(tmp_path))
    assert (run.returncode, run.stdout) == (0, f"{tmp_path}: empty, which is valid\n")


@pytest.mark.parametrize("args", [["/no/such/folder"], ["--what"], ["a", "b"]])
def test_it_could_not_run(args):
    run = command(*args)
    assert run.returncode == 2 and "Traceback" not in run.stderr


def test_no_socket_no_database_nothing_written(folder):
    """An audit hook in the process itself: it sees what any module does."""
    code = ("import sys, runpy\n"
            "def hook(event, args):\n"
            "    if event == 'socket.bind' and args[1] == ('::1', 0):\n"   # urllib3, imported, asks whether this computer has IPv6
            "        return\n"
            "    if event in ('socket.connect', 'socket.bind', 'socket.getaddrinfo', 'sqlite3.connect') or (\n"
            "            event == 'open' and args[1] and set(args[1]) & set('wax+') and args[0] != '/dev/null'):\n"
            "        print('FORBIDDEN', event, args, file=sys.stderr)\n"
            "sys.addaudithook(hook)\n"
            f"sys.argv = ['check_config.py', {str(folder)!r}]\n"
            f"sys.path.insert(0, {str(SCRIPT.parent)!r})\n"
            f"runpy.run_path({str(SCRIPT)!r}, run_name='__main__')\n")
    run = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0 and "FORBIDDEN" not in run.stderr, run.stderr


# ---- The app and the command ---------------------------------------------------------------------------------------

def test_the_app_and_the_command_say_the_same(folder, tmp_path):
    con = db.connect(tmp_path / "t.db")
    db.seed(con)
    bad = {"kind": "competitor", "patterns": ["foo("]}
    report = {"headline": {"field": "prominence"}}
    brand(bad)(folder)
    add("domain_types.csv", "a.example,shop,,hand,")(folder)
    put(f"{HALL}/report.yaml", json.dumps(report))(folder)
    problems, _ = instance.check(folder)
    assert len(problems) == 3
    for save, line in ((lambda: ct.save_brand(con, ED, "Foo Garden", **bad), problems[0]),
                       (lambda: ct.save_label(con, ED, "a.example", "shop"), problems[1]),
                       (lambda: ct.set_setting(con, ED, "report.orchard_hall", report), problems[2])):
        with pytest.raises(ct.ConfigError) as e:
            save()
        said = str(e.value).removeprefix("report.orchard_hall not saved: ")
        assert line.endswith(said), (line, said)
    con.close()


# ---- What an instance's own tests may use --------------------------------------------------------------------------

def test_brands_named_in_order():
    assert instance.brands_named("Rosewood Gardens, then the Orchard Hall and Rosewood Gardens again.") == \
        ["Rosewood Gardens", "Orchard Hall"]
    assert instance.brands_named("The village of Orchard Hall cider.") == []


def test_branded_prompts():
    ours = instance.branded_prompts()
    hall = instance.branded_prompts("Orchard Hall")
    with open(config.PROMPTS_FILE, encoding="utf-8") as f:
        texts = {int(r["number"]): r["text"] for r in csv.DictReader(f)}
    assert hall and hall <= ours < set(texts)
    assert hall == {n for n, text in texts.items() if "Orchard Hall" in instance.brands_named(text)}
    with pytest.raises(ValueError, match="no brand named 'Orchard Hal'"):
        instance.branded_prompts("Orchard Hal")


def test_site_gives_type_group_and_owner():
    assert instance.site("www.orchardhall.com") == ("official", "official", "ours")
    assert instance.site("cliffside.com").owner == "competitor"
    assert instance.site("en.wikipedia.org") == ("institution", "reference", "third_party")
    assert instance.site("nobody-knows.example").type == "unclassified"


def test_page_type_by_address_and_by_facts():
    assert instance.page_type("https://a.example/tours/north") == "product"
    facts = {"title": "The 10 best gardens", "words": 900, "heading_brands": 6}
    assert instance.page_type("https://a.example/x", **facts) == "listing"
    with pytest.raises(TypeError, match="unknown facts: word"):
        instance.page_type("https://a.example/x", word=900)
