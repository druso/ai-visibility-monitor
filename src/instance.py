"""An instance's configuration folder as a whole: whether it is valid (check(), for src/check_config.py), and what an
instance's own tests may ask of it (brands_named(), branded_prompts(), site(), page_type(): docs/testing.md, "An
instance's own tests"). No database and no network. The rules of each file are where the app uses them:
storage/config_tables.py, llm/, config.py."""
import os
import re
from collections import namedtuple
from contextlib import contextmanager

import config
from analysis import domains, pages
from common import urls
from common.brands import brand_mentions
from llm import definitions, evaluate, flatten
from storage import config_tables

FILES = [f.name for f in (config.BRANDS_FILE, config.PROMPTS_FILE, config.DOMAIN_TYPES_FILE, config.SETTINGS_FILE)]
ANALYSIS_FILES = ["analysis.yaml", "prompt.md", "schema.json", "views.sql", "eval",
                  *config_tables.FOLDER_SETTINGS.values()]


# ---- Is this folder a valid instance? ------------------------------------------------------------------------------

def check(folder):
    """(problems, warnings) of a configuration folder, one line each. What depends on something that can't be read
    isn't checked, so one fault doesn't show as others."""
    problems, warnings = [], _unread_files(folder)
    brands_file, prompts_file, labels_file, settings_file = (folder / f for f in FILES)
    settings = dict(config.CORE_SETTINGS)
    bad = config.apply_settings(settings_file, settings)
    problems += [f"{settings_file.name}: {p}" for found in bad.values() for p in found]
    if bad.keys() & {"", "llm_models"}:
        settings["LLM_MODELS"] = {"": {}}   # every deployment's name starts with it: not checked
    with _applied(settings):
        brands = config_tables.read_brands_file(brands_file, problems)
        if not config.present(brands_file) and not is_empty(folder):
            warnings.append(f"no {brands_file.name}: the brands that other files name aren't checked")
        if brands is not None:
            problems += _perspective(settings["PERSPECTIVE"], brands)
        analyses = config_tables.analysis_folders(folder / "analyses", unread := [])
        problems += unread
        config_tables.read_prompts_file(prompts_file, own_patterns=[], analyses=None if unread else analyses,
                                        problems=problems)
        config_tables.read_labels_file(labels_file, brands, problems, check_types=not bad.keys() & {"", "domain_types"})
        for name in analyses:
            _check_analysis(folder / "analyses" / name, brands, problems, warnings)
    return problems, warnings


def is_empty(folder):
    """Whether the folder holds nothing the core reads."""
    return not any(config.present(folder / f) for f in FILES) and not _analyses(folder)


def _analyses(folder):
    """The analysis folders' names; none when they can't be listed, which check() says."""
    return config_tables.analysis_folders(folder / "analyses", [])


@contextmanager
def _applied(settings):
    """These settings in config, where the rules read them, for the time of a check."""
    before = {name: getattr(config, name) for name in settings}
    vars(config).update(settings)
    try:
        yield
    finally:
        vars(config).update(before)


def _unread_files(folder):
    """A warning per file with a name the core doesn't read: maybe a misspelt one."""
    root, names = folder / "analyses", _analyses(folder)
    known = [(folder, [*FILES, "analyses"]), (root, names), *((root / name, ANALYSIS_FILES) for name in names)]
    return [f"{path.relative_to(folder)}: not a name the core reads, ignored"
            for where, names in known if os.access(where, os.R_OK) for path in sorted(where.iterdir())
            if path.name not in names and path.name != "README.md" and not path.name.startswith((".", "_"))]


def _perspective(name, brands):
    if name is None or name in brands and brands[name][0] != "competitor":   # a wrong kind is named already
        return []
    what = "a competitor" if name in brands else "no brand of brands.json"
    return [f"{config.SETTINGS_FILE.name}: perspective: {name!r} is {what}; it must be one of our brands"]


def _check_analysis(folder, brands, problems, warnings):
    where, definition, fields = f"analyses/{folder.name}", None, None
    if not os.access(folder, os.R_OK | os.X_OK):
        problems.append(f"{where}: can't be read: permission denied")
        return
    try:
        definition = definitions.load(folder, brand_names=brands)
        fields = flatten.fields(definition["schema"])
    except definitions.DefinitionError as e:
        problems.append(f"{where}{' '.join(str(e).split()).removeprefix(str(folder))}")
    for kind, file in config_tables.FOLDER_SETTINGS.items():
        if config.present(folder / file):
            value, found = config_tables.read_folder_setting(folder, kind, fields)
            problems += found
            if kind == "report":
                warnings += [f"{where}/{file}: {w}" for w in config_tables.report_warnings(value)]
    if definition and config.present(folder / "eval" / "cases.yaml"):
        found, unsure = _check_cases(definition, folder / "eval")
        problems += [f"{where}/eval/cases.yaml: {p}" for p in found]
        warnings += [f"{where}/eval/cases.yaml: {w}" for w in unsure]


def _check_cases(definition, eval_dir):
    problems = []
    cases = evaluate.load_cases(eval_dir, problems=problems)
    never = evaluate.check(cases, {definition["name"]: definition["schema"]}, problems)
    for case in cases:
        try:   # without the text, which may hold braces of its own
            request = evaluate.build_request(definition, {**case, "text": ""})
        except KeyError as e:
            problems.append(f"case {case['id']}: no value for {e} in a request about this item_type or context")
        except ValueError as e:   # an enum with no value for this case
            problems.append(f"case {case['id']}: {e}")
        else:
            if left := re.search(r"\{\{.*?(\}\}|$)", f"{request['system']}\n{request['user']}", re.M):
                problems.append(f"case {case['id']}: the request keeps an unfilled {left[0]}")
    return problems, [*(f"case {n}: the schema has no such key or value" for n in never),
                      *(f"case {c['id']}: expects nothing" for c in cases if not c["expect"])]


# ---- What an instance's own tests may use --------------------------------------------------------------------------
# A change to one of these is named in the release's tag.

Site = namedtuple("Site", "type group owner")
FACTS = {"title", "meta_types", "published", "words", "heading_brands"}


def _brands():
    return config_tables.read_brands_file() or {}


def brands_named(text):
    """The tracked brands the text names, in the order they first appear, as an answer or a page is read."""
    patterns = [(None, name, [re.compile(p, re.I) for p in pats]) for name, (_, pats) in _brands().items()]
    return [hit["brand"] for hit in brand_mentions(text, patterns)]


def branded_prompts(brand=None):
    """The numbers of the prompts that name this brand; none given: any brand of ours."""
    brands = _brands()
    if brand is not None and brand not in brands:
        raise ValueError(f"no brand named {brand!r} in {config.BRANDS_FILE.name}")
    patterns = config_tables.own_brand_patterns(brands) if brand is None else brands[brand][1]
    return {p["number"] for p in config_tables.read_prompts_file(own_patterns=patterns) if p["branded"]}


def site(domain):
    """A site's (type, group, owner), by the labels and the core's rules; owner: ours, competitor or third_party."""
    brands = _brands()
    type_, brand, _ = domains.classify(domain, config_tables.read_labels_file(brand_names=brands), brands)
    kind = brands[brand][0] if brand else None
    return Site(type_, config.DOMAIN_TYPES[type_]["group"], domains.owner(type_, kind))


def page_type(url, **facts):
    """The page's type, by its site and address and, when given, by its FACTS: title, meta_types (its schema.org types,
    a list), published, words (their number), heading_brands (how many tracked brands its headings name). Without facts:
    a page whose content we don't have."""
    if unknown := facts.keys() - FACTS:
        raise TypeError(f"unknown facts: {', '.join(sorted(unknown))} (known: {', '.join(sorted(FACTS))})")
    return pages.page_type(url, site(urls.domain(url)).type, facts or None)[0]
