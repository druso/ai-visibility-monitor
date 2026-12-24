"""Analyses: derived from the extracted tables (and fetched pages), rebuildable at any time; they never write the
extracted tables. Brand mentions, and the brands of products, ads and places (mentions.py), quote checks (quotes.py),
light analyses (light.py: domain types from domains.py, page types from pages.py, text facts from text.py); LLM analyses
run as queue tasks (tasks/)."""
from datetime import datetime, timezone

from analysis import light, mentions, quotes
from storage import config_tables


def rebuild(con):
    """Rebuild every analysis derived from stored data: brand matches, the quote checks on fetched pages, and the
    light analyses (which read the mentions)."""
    n = mentions.mentions(con)
    mentions.object_brands(con)
    q = quotes.check_quotes(con)
    con.commit()
    light.rebuild(con)
    return n, q


def config_changed(con):
    """Whether the configuration (brands, domain labels, active prompts) changed since apply_config() last ran."""
    row = con.execute("SELECT version FROM scheduler_state WHERE task = 'config'").fetchone()
    return not row or row[0] != config_tables.config_version(con)


def apply_config(con):
    """Rebuild what the configuration feeds: answer and page mentions, the brands of products, ads and places,
    prompts.branded, the light analyses (domains included); then record the configuration version. The LLM sweep picks
    up items a new brand now triggers. Commits. Returns counts."""
    version = config_tables.config_version(con)
    counts = {"answers": mentions.mentions(con), "page_versions": mentions.page_mentions(con),
              "products_ads_places": mentions.object_brands(con),
              "branded_changed": config_tables.recompute_branded(con)}
    con.commit()
    counts.update(light.rebuild(con))
    con.execute("INSERT INTO scheduler_state (task, last_started, version) VALUES ('config', ?, ?) "
                "ON CONFLICT (task) DO UPDATE SET last_started = excluded.last_started, version = excluded.version",
                (datetime.now(timezone.utc).isoformat(timespec="seconds"), version))
    con.commit()
    return counts
