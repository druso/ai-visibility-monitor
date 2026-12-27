"""Domain types and owners: what kind of site a domain is and whose it is (ours, a competitor's, a third party's). The
types are the instance's own (config.DOMAIN_TYPES); the rules here assign only types that every instance has, those
named after a role. docs/database.md, "Domain types".

Labels come from the domain_labels table (storage/config_tables.py; the configuration's domain_types.csv seeds it,
and the app edits it); a label applies to its subdomains unless a more specific one exists. Domains without a row go
through the rules (government and education suffixes; lookalikes of a tracked brand's name), else stay `unclassified`.
light.py keeps what a site was with each answer (`answer_sites`); the owner is derived, never stored (owner())."""
import re
import unicodedata

import config
from common.urls import most_specific
from storage import config_tables

OWN_KINDS = config_tables.OWN_KINDS
MIN_LOOKALIKE = 6                           # folded brand names shorter than this are not matched in domains


def fold(text):
    """Lower case ASCII letters and digits only: 'Ashby Bötanic Park' -> 'ashbybotanicpark'."""
    text = text.lower().replace("ð", "d").replace("þ", "th").replace("æ", "ae").replace("ø", "o")
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", text)


def _institution(domain):
    parts = domain.split(".")
    if parts[-1] in ("gov", "edu", "mil", "int"):
        return True
    return len(parts) > 2 and len(parts[-1]) == 2 and parts[-2] in ("gov", "govt", "edu", "ac", "mil")


def classify(domain, labels, brand_names):
    """(type, brand or None, rule) for a domain: the most specific label, else a rule, else unclassified.
    rule: 'csv' (a label, from the file or the app), 'rule:<name>' or None."""
    domain = domain.lower()
    match = most_specific(domain, labels)
    if match:
        return (*labels[match], "csv")
    if _institution(domain):
        return "institution", None, "rule:institution"
    folded = fold(domain.rsplit(".", 1)[0]) if "." in domain else fold(domain)
    hits = [b for b in brand_names if len(fold(b)) >= MIN_LOOKALIKE and fold(b) in folded]
    if hits:
        return "reseller", max(hits, key=lambda b: len(fold(b))), "rule:lookalike"
    return config.UNCLASSIFIED, None, None


def owner(type_, brand_kind):
    """ours | competitor | third_party, by the type's role. The view source_details holds the same rule in SQL."""
    if config.role(type_) == "official":
        if brand_kind in OWN_KINDS:
            return "ours"
        if brand_kind == "competitor":
            return "competitor"
    return "third_party"
