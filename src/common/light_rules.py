"""The version of the light analysis: of its rules, which are numbered here, and of the configuration they read. A record
keeps the one it was read with (analysis/light.py); the settings app compares it with today's."""
import hashlib
import json

VERSION = 4    # bump after changing a rule of analysis/light.py, pages.py, text.py or domains.py
MENTIONS = 2   # bump after changing a matching rule (common/brands.py, analysis/mentions.py)


def rules():
    return json.dumps({"light": VERSION, "mentions": MENTIONS}, sort_keys=True)


def version(settings):
    """settings: config_tables.light_settings()."""
    return hashlib.sha256(f"{rules()}{settings}".encode()).hexdigest()[:12]
