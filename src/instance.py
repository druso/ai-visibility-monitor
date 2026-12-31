"""An instance's configuration folder as a whole: whether it is valid (check(), for src/check_config.py), and what an
instance's own tests may ask of it (brands_named(), branded_prompts(), site(), page_type(): docs/testing.md, "An
instance's own tests"). No database and no network. The rules of each file are where the app uses them:
storage/config_tables.py and config_files.py, llm/, config.py."""
import os
import re
from collections import namedtuple
from contextlib import contextmanager

import config
from analysis import domains, pages
from common import site_types, urls
from common.brands import brand_mentions
from storage import config_files, config_tables, dashboards

FILES = [f.name for f in (config.BRANDS_FILE, config.PROMPTS_FILE, config.DOMAIN_TYPES_FILE, config.SETTINGS_FILE,
                          config.TRACKING_FILE)]
DASHBOARDS = config.DASHBOARDS_DIR.name
ANALYSIS_FILES = ["analysis.yaml", "prompt.md", "schema.json", "eval",
                  *config_tables.FOLDER_SETTINGS.values()]


# ---- Is this folder a valid instance? ------------------------------------------------------------------------------

def check(folder, of_a_dashboard=dashboards.problems):
    """(problems, warnings) of a configuration folder, one line each. What depends on something that can't be read
    isn't checked, so one fault doesn't show as others. of_a_dashboard: as config_files.read_dashboards() takes its check."""
    problems, warnings = [], _unread_files(folder)
    brands_file, prompts_file, labels_file, settings_file, tracking_file = (folder / f for f in FILES)
    settings = dict(config.CORE_SETTINGS)
    bad = config.apply_settings(settings_file, settings)
    problems += [f"{settings_file.name}: {p}" for found in bad.values() for p in found]
    if bad.keys() & {"", "llm_models"}:
        settings["LLM_MODELS"] = {"": {}}   # every deployment's name starts with it: not checked
    with _applied(settings):
        brands = config_files.read_brands_file(brands_file, problems)
        if not config.present(brands_file) and not is_empty(folder):
            warnings.append(f"no {brands_file.name}: the brands that other files name aren't checked")
        names = config_files.analysis_folders(folder / "analyses", unread := [])
        problems += unread
        tracking, found = config_files.read_tracking(
            tracking_file, None if brands is None else {n: kind for n, (kind, _) in brands.items()},
            None if unread else names)
        problems += config_files.tracking_lines(found, tracking_file)
        config_files.read_prompts_file(prompts_file, None if unread else names, problems)
        config_files.read_labels_file(labels_file, brands, problems, config_files.declared_in(tracking, found))
        config_files.read_dashboards(folder / DASHBOARDS, problems, of_a_dashboard)
        for name in names:
            _, found, unsure = config_files.read_analysis(folder / "analyses" / name, brands)
            problems += [p for wrong in found.values() for p in wrong]
            warnings += unsure
    return problems, warnings


def is_empty(folder):
    """Whether the folder holds nothing the core reads."""
    return not any(config.present(folder / f) for f in FILES) and not _analyses(folder) and not _dashboards(folder)


def _analyses(folder):
    """The analysis folders' names; none when they can't be listed, which check() says."""
    return config_files.analysis_folders(folder / "analyses", [])


def _dashboards(folder):
    """The names of the dashboards' files."""
    root = folder / DASHBOARDS
    return [p.name for p in root.glob("*.yaml")] if root.is_dir() and os.access(root, os.R_OK) else []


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
    known = [(folder, [*FILES, "analyses", DASHBOARDS]), (root, names), (folder / DASHBOARDS, _dashboards(folder)),
             *((root / name, ANALYSIS_FILES) for name in names)]
    return [f"{path.relative_to(folder)}: not a name the core reads, ignored"
            for where, names in known if os.access(where, os.R_OK) for path in sorted(where.iterdir())
            if path.name not in names and path.name != "README.md" and not path.name.startswith((".", "_"))]


# ---- What an instance's own tests may use --------------------------------------------------------------------------
# A change to one of these is named in the release's tag.

Site = namedtuple("Site", "type group owner")
FACTS = {"title", "meta_types", "published", "words", "heading_brands"}


def _brands():
    return config_files.read_brands_file() or {}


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
    return {p["number"] for p in config_files.read_prompts_file() if config_tables.names_own_brand(p["text"], patterns)}


def _types(tracking):
    return site_types.Types(tracking.get("domain_types", {}))


def site(domain):
    """A site's (type, group, owner), by the labels and the core's rules; owner: ours, competitor or third_party."""
    brands, types = _brands(), _types(config_files.read_tracking_file())
    type_, brand, _ = domains.classify(domain, config_files.read_labels_file(brand_names=brands, types=types), brands)
    kind = brands[brand][0] if brand else None
    return Site(type_, types[type_]["group"], domains.owner(types.role(type_), kind))


def page_type(url, **facts):
    """The page's type, by its site and address and, when given, by its FACTS: title, meta_types (its schema.org types,
    a list), published, words (their number), heading_brands (how many tracked brands its headings name). Without facts:
    a page whose content we don't have."""
    if unknown := facts.keys() - FACTS:
        raise TypeError(f"unknown facts: {', '.join(sorted(unknown))} (known: {', '.join(sorted(FACTS))})")
    tracking = config_files.read_tracking_file()
    role, words = _types(tracking).role(site(urls.domain(url)).type), tracking.get("page_words", config.PAGE_WORDS)
    return pages.page_type(url, role, words, facts or None)[0]
