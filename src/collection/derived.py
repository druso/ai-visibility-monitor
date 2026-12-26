"""What is derived from the answers (brand mentions, quote checks, light analyses) and the pages' keys, rebuilt when the
code that derives it changes. The tick runs rebuild() when due() (under its lock), so a deploy with a rule change applies
to past data on the next tick; `python src/rebuild.py` runs it by hand. The dashboard never does (a Serverless dashboard
wakes often, and a rebuild there would race the tick). The answers themselves are never read again by it: a changed
parser reads new replies, and the stored ones only by hand (`rebuild.py extract`, collection/reading.py).

The code version is a hash of urls.VERSION (url_key()'s rules: pages are remapped first,
extraction/store.remap_pages()), light.VERSION and mentions.VERSION, kept in scheduler_state row `rebuild`. Bump those
numbers next to the code they version; configuration changes (brands, labels, prompts) are
config_tables.config_version(), applied by analysis.apply_config() on its own."""
import hashlib
import json
from datetime import datetime, timezone

import analysis
from analysis import light, mentions, quotes
from common import urls
from extraction.store import remap_pages

TASK = "rebuild"


def code_version():
    blob = json.dumps({"light": light.VERSION, "mentions": mentions.VERSION, "urls": urls.VERSION})
    return hashlib.sha1(blob.encode()).hexdigest()[:12]


def due(con):
    row = con.execute("SELECT version FROM scheduler_state WHERE task = ?", (TASK,)).fetchone()
    return not row or row[0] != code_version()


def rebuild(con):
    """Remap pages to the current url_key() rules, rebuild mentions, prompts.branded and the light analyses, check new
    quotes; then record the code version. Makes no API calls. Commits. Returns counts."""
    version = code_version()
    counts = dict(remap_pages(con))
    counts.update(analysis.apply_config(con))
    counts["quote checks"] = quotes.check_quotes(con)
    con.execute("INSERT INTO scheduler_state (task, last_started, version) VALUES (?, ?, ?) "
                "ON CONFLICT (task) DO UPDATE SET last_started = excluded.last_started, version = excluded.version",
                (TASK, datetime.now(timezone.utc).isoformat(timespec="seconds"), version))
    con.commit()
    return counts
