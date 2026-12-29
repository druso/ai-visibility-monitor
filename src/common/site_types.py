"""An instance's site types and the words of its industry: their rules, without a database (storage/config_tables.py keeps
them, `domain_types` and `page_words` of tracking.yaml bring them in).

The core has no list of categories. A site's type (domain_labels.type) is one the instance declares, with the group the
figures show it under and, where it has one, its role. The code asks only for a type's role (config.ROLES), and there is
one per behaviour that needs it:
  official      the business's own site: with a brand of ours it is "ours", with a competitor's "competitor"
  reseller      sells a tracked brand (its brand column): not a page to get onto; the action "Reseller cited"
  forum         its pages are threads
  social        its pages are posts and videos
  institution   given to government and education suffixes; not a page a brand gets onto
  unclassified  no label and no rule: the labelling worklist
Each role is also a type, of the same name, that is always there: the rules of analysis/domains.py assign some of them,
and an instance that declares nothing has these. docs/configuration.md, "Site types"."""
import re

from config import OTHER_GROUP, ROLE_TYPES, ROLES, UNCLASSIFIED


class Types(dict):
    """{type: {"group", "role"}}: the declared types in their order (the figures' order of groups), then the roles' own
    types that are not among them."""

    def __init__(self, declared=()):
        declared = dict(declared)
        super().__init__({**declared, **{t: d for t, d in ROLE_TYPES.items() if t not in declared}})

    def role(self, type_):
        """The role of a type, or None: a type without one, one that isn't declared, no type."""
        return self.get(type_, {}).get("role")

    def having(self, *roles):
        """The types that have one of these roles."""
        return [t for t, d in self.items() if d["role"] in roles]

    def of_labels(self):
        """The types a label can have: every one but `unclassified`, which is having no label."""
        return [t for t in self if t != UNCLASSIFIED]

    def of_brands(self):
        """The types whose label can name a brand: the site of its owner, or of one who resells it."""
        return self.having("official", "reseller")

    def groups(self):
        """The groups the figures split third-party sites into, in the types' order, `other` last. Not those of official
        and reseller sites, which are shown by owner."""
        groups = dict.fromkeys(d["group"] for t, d in self.items() if t not in self.of_brands())
        return [g for g in groups if g != OTHER_GROUP] + [OTHER_GROUP]


# ---- What a type may be ----------------------------------------------------------------------------------------------

# Names the figures give to sites shown by owner (and the dashboard's label of the last one): a group of the same name
# would be added to them.
OWNER_GROUPS = ("ours", "competitor", "third_party", "untracked brand site", "our_other_brands", "our other brands")
TYPE_NAME = re.compile(r"[a-z][a-z0-9_]*")


def declared(name, d):
    """A declared type's group and role; those of a type named after a role default to its name."""
    own = name if name in ROLES else None
    group = d.get("group", own)
    return {"group": group.strip() if isinstance(group, str) else group, "role": d.get("role", own)}


def type_problem(name, d):
    """What is wrong with one declared type, or None."""
    where = f"domain_types.{name}"
    if not isinstance(name, str) or not TYPE_NAME.fullmatch(name):
        return f"{where}: a type is a lower-case word (letters, digits, _)"
    if name == UNCLASSIFIED:
        return f"{where} is the core's: what has no type yet"
    if not isinstance(d, dict) or set(d) - {"group", "role"}:
        return f"{where} must be a mapping of group and, where it has one, role"
    d = declared(name, d)
    if name in ROLES and d["role"] != name:
        return f"{where}: the role of this type is its name"
    if d["role"] is not None and d["role"] not in ROLES[:-1]:   # the last is unclassified
        return f"{where}.role must be one of {', '.join(ROLES[:-1])}"
    if not isinstance(d["group"], str) or not d["group"]:
        return f"{where} needs a group, a text"
    if d["group"] in OWNER_GROUPS:
        return f"{where}: {d['group']!r} is no group: figures use it for sites shown by owner"
    return None


def types_problems(value):
    if not isinstance(value, dict):
        return ["domain_types must be a mapping of types"]
    return [p for name, d in value.items() if (p := type_problem(name, d))]


# ---- The industry's words --------------------------------------------------------------------------------------------

WORDS = {   # what an entry of each list looks like
    "product_paths": (re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*"), "a word of an address, lower case (garden-tools)"),
    "product_schemas": (re.compile(r"[A-Z][A-Za-z0-9]*"), "a schema.org type (Book)"),
    "listing_nouns": (re.compile(r"[^\W\d_]+(?:[ '’-][^\W\d_]+)*"), "a word or two (garden tools)"),
    "listing_verbs": (re.compile(r"[^\W\d_]+(?:[ '’-][^\W\d_]+)*"), "a word or two (look at)"),
}


def words_problems(value):
    if not isinstance(value, dict):
        return ["page_words must be a mapping"]
    out = []
    for name, words in value.items():
        if name not in WORDS:
            out.append(f"unknown page_words entry {name!r} (known: {', '.join(WORDS)})")
        elif not isinstance(words, list):
            out.append(f"page_words.{name} must be a list")
        else:   # YAML reads a bare yes, no, on, off as true/false
            pattern, what = WORDS[name]
            out += [f"page_words.{name}: {w!r} is not {what}" for w in words
                    if not isinstance(w, str) or not pattern.fullmatch(w)]
    return out
