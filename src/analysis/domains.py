"""Domain types and owners: what kind of site a domain is (official site, reseller, review site, institution, …)
and whose it is (ours, a competitor's, a third party's). Types are defined in docs/database.md.

Labels come from the domain_labels table (storage/config_tables.py; the configuration's domain_types.csv seeds it,
and the app edits it); a label applies to its subdomains unless a more specific one exists. Domains without a row go through the rules (government
and education suffixes; lookalikes of a tracked brand's name), else stay `unclassified`. Written to the `domains`
table by sync(); the owner is derived, never stored (owner())."""
import re
import unicodedata

from common.urls import in_domains
from storage import config_tables

TYPES = config_tables.LABEL_TYPES               # official, reseller, booking, …: config.DOMAIN_TYPE_GROUPS's keys
UNCLASSIFIED = "unclassified"
OWN_KINDS = config_tables.OWN_KINDS
BRAND_TYPES = config_tables.BRAND_TYPES       # the types whose brand column may be set
MIN_LOOKALIKE = 6                           # folded brand names shorter than this are not matched in domains


def load_labels(con):
    """{domain: (type, brand or None)} from the domain_labels table."""
    return config_tables.labels(con)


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
    """(type, brand or None, type_source) for a domain: the most specific label, else a rule, else unclassified.
    type_source is 'csv' (a label, from the file or the app), 'rule:<name>' or None."""
    domain = domain.lower()
    match = max((d for d in labels if in_domains(domain, [d])), key=len, default=None)
    if match:
        return (*labels[match], "csv")
    if _institution(domain):
        return "institution", None, "rule:institution"
    folded = fold(domain.rsplit(".", 1)[0]) if "." in domain else fold(domain)
    hits = [b for b in brand_names if len(fold(b)) >= MIN_LOOKALIKE and fold(b) in folded]
    if hits:
        return "reseller", max(hits, key=lambda b: len(fold(b))), "rule:lookalike"
    return UNCLASSIFIED, None, None


def owner(type_, brand_kind):
    """ours | competitor | third_party. The view source_details holds the same rule in SQL."""
    if type_ == "official" and brand_kind in OWN_KINDS:
        return "ours"
    if type_ == "official" and brand_kind == "competitor":
        return "competitor"
    return "third_party"


def sync(con, domains=None):
    """Classify these domains (all known ones by default: pages, organic results, offers, ads, places, the scraper's)
    into `domains`. The caller commits. Returns the number of domains written."""
    if domains is None:
        domains = [r[0] for r in con.execute(
            "SELECT domain FROM pages UNION SELECT domain FROM organic_results UNION SELECT domain FROM offers "
            "UNION SELECT domain FROM ads UNION SELECT domain FROM places UNION SELECT domain FROM domains")]
    domains = sorted({d for d in domains if d})
    if not domains:
        return 0
    brands = {r["name"]: r["id"] for r in con.execute("SELECT id, name FROM brands")}
    labels = load_labels(con)
    rows = []
    for d in domains:
        t, b, source = classify(d, labels, brands)
        rows.append((d, t, brands.get(b), source))
    con.executemany(
        "INSERT INTO domains (domain, type, brand_id, type_source) VALUES (?,?,?,?) "
        "ON CONFLICT (domain) DO UPDATE SET type = excluded.type, brand_id = excluded.brand_id, "
        "type_source = excluded.type_source", rows)
    return len(rows)


def unclassified(con, limit=50):
    """The unclassified domains most cited (answers citing them): the labelling worklist."""
    return con.execute(
        "SELECT p.domain, COUNT(DISTINCT s.response_id) AS answers, COUNT(DISTINCT p.id) AS pages "
        "FROM sources s JOIN pages p ON p.id = s.page_id JOIN domains d ON d.domain = p.domain "
        "WHERE d.type = 'unclassified' AND s.role = 'cited' "
        "GROUP BY p.domain ORDER BY answers DESC, p.domain LIMIT ?", (limit,)).fetchall()
