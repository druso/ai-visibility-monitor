"""The trigger and stopper of an analysis as SQL, per item type. No connection: the SQL is run by tasks/analyse.py.

An analysis's `trigger` is `always` or a mapping of conditions that must all hold; its optional `stopper` a mapping
of which any one stops it. Each condition kind is one entry in KINDS: a validator of its value (raises ValueError) and
a builder of an SQL boolean expression on the item, for each item type. The item's row is aliased ITEM_ALIAS[item
type]: `a` (current_answers) for answers, `v` (page_texts) for pages. Builders return (sql, params) with `?`
placeholders. Adding a kind: one function pair here and a test.
"""
ITEM_ALIAS = {"answer": "a", "page": "v"}

KINDS = {}   # kind -> {"check": (value, known) -> None, "sql": (value, item_type) -> (sql, params)}
# `known` = {"brands": the tracked brand names, or None to skip that check}: passed in by the caller, which reads them
# from the database (this package has no connection).


def kind(name, check):
    def register(sql):
        KINDS[name] = {"check": check, "sql": sql}
        return sql
    return register


# ---- brands: any of these tracked brands is found in the item (mentions / page_mentions) -------------------------

def _check_brands(value, known):
    if not isinstance(value, list) or not value or not all(isinstance(v, str) for v in value):
        raise ValueError("`brands` must be a non-empty list of brand names")
    names = known.get("brands")
    unknown = [v for v in value if names is not None and v not in names]
    if unknown:
        raise ValueError(f"unknown brands {unknown}: not tracked brands (Configuration > Brands)")


@kind("brands", _check_brands)
def _brands_sql(value, item_type):
    names = ",".join("?" * len(value))
    if item_type == "answer":
        sql = ("EXISTS (SELECT 1 FROM mentions m JOIN brands b ON b.id = m.brand_id "
               f"WHERE m.answer_id = a.answer_id AND b.name IN ({names}))")
    else:
        sql = ("EXISTS (SELECT 1 FROM page_mentions m JOIN brands b ON b.id = m.brand_id "
               f"WHERE m.text_id = v.id AND b.name IN ({names}))")
    return sql, list(value)


# ---- Combining ----------------------------------------------------------------------------------------------------

def check(section, conditions, allow_always, brand_names=None):
    """Validate a trigger (allow_always) or stopper. brand_names: the tracked brands (None = don't check names).
    Raises ValueError naming the problem."""
    if allow_always and conditions == "always":
        return
    if not isinstance(conditions, dict) or not conditions:
        raise ValueError(f"`{section}` must be " + ("`always` or " if allow_always else "")
                         + f"a mapping of conditions ({', '.join(sorted(KINDS))})")
    for k, v in conditions.items():
        if k not in KINDS:
            raise ValueError(f"`{section}`: unknown condition kind `{k}` (known: {', '.join(sorted(KINDS))})")
        try:
            KINDS[k]["check"](v, {"brands": brand_names})
        except ValueError as e:
            raise ValueError(f"`{section}.{k}`: {e}") from None


def where(trigger, stopper, item_type):
    """The SQL condition (and its params) selecting the items an analysis runs on: every trigger condition holds and
    no stopper condition does."""
    parts, params = [], []
    if trigger != "always":
        for k, v in trigger.items():
            sql, p = KINDS[k]["sql"](v, item_type)
            parts.append(sql)
            params += p
    if stopper:
        stops = []
        for k, v in stopper.items():
            sql, p = KINDS[k]["sql"](v, item_type)
            stops.append(sql)
            params += p
        parts.append("NOT (" + " OR ".join(stops) + ")")
    return (" AND ".join(f"({p})" for p in parts) or "1 = 1"), params


def trigger_brands(trigger):
    """The brands a trigger names (for the false-match rule); none for `always`."""
    return [] if trigger == "always" else list(trigger.get("brands", []))
