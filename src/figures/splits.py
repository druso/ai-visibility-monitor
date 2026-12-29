"""What figures are split by: the groups an answer or a cited page belongs to, and what an LLM analysis said of it.

An answer is in one group of an engine, a prompt group, a prompt, a week, or a field with one value; in several of those
in OVERLAPPING and of a field with several values, so their counts add up to more than the answers. One without any (it
cites nothing, no analysis read it) is in no group."""
from dataclasses import replace

import pandas as pd

from figures import basis, fields, frame
from storage import marks

OF_ANSWERS = ("engine", "group_code", "prompt_id", "week", "brand", "site", "site_type")
OF_PAGES = ("engine", "site", "site_type")
OVERLAPPING = ("brand", "site", "site_type")


def readings(con, f, field, item_type="answer"):
    """What the outputs that count say of a field, for the items of the base set (page texts: those its citations were
    read with): the item's id, version, value; a row per item and value, fields.NONE for a list without entries. Only
    outputs of a version that has the field."""
    base, params = basis.base_sql(f if item_type == "answer" else replace(f, fields=None))   # those are the page's: pages()
    column = marks.COLUMN[item_type]
    items = f"SELECT answer_id FROM ({base}) b" if item_type == "answer" else basis.CITED_TEXTS.format(answers=base)
    df = frame(con, f"SELECT o.{column}, o.version, af.output_id AS given, af.value FROM current_outputs o "
                    "LEFT JOIN analysis_fields af ON af.output_id = o.output_id AND af.record = ? AND af.field = ? "
                    f"WHERE o.analysis = ? AND o.{column} IN ({items})",
               [field.record, field.path, field.analysis, *params])
    df = df[df["version"].isin(fields.answering(con, field.analysis, field.record, field.path))]
    missing = df["given"].isna()
    df["value"] = df["value"].astype(object).where(df["value"].notna(), fields.NOT_GIVEN).mask(missing, fields.NONE)
    return df[[column, "version", "value"]].drop_duplicates(ignore_index=True)


def _groups(con, f, name):
    if name == "brand":
        return basis.hits(con, f)[["answer_id", "brand"]]
    if name in ("site", "site_type"):
        sql, params = basis.base_sql(f)
        return frame(con, f"SELECT DISTINCT d.answer_id, d.{'domain' if name == 'site' else 'type_group'} AS {name} "
                          "FROM source_details d WHERE d.role = 'cited' "
                          f"AND d.answer_id IN (SELECT answer_id FROM ({sql}) b)", params)
    raise fields.CannotAnswer(f"{name!r} is no split of answers")


def grouped(con, f, items, by, item_type="answer"):
    """These answers (or page texts) with a column for each split of `by` they don't have yet, a row per group."""
    for name in by:
        if name in items.columns:
            continue
        if "." in name:
            groups = readings(con, f, fields.find(con, name), item_type).drop(columns="version")
            groups = groups.rename(columns={"value": name})
        else:
            groups = _groups(con, f, name)
        items = items.merge(groups, on=marks.COLUMN[item_type])
    return items


def pages(con, f, by=()):
    """The page texts the base set's citations were read with, a row per group of OF_PAGES in `by`: text_id and those.
    The filters on fields are about the page itself, the others about the answers citing it."""
    sql, params = basis.base_sql(replace(f, fields=None))
    said = [c.sql("d.text_id", "page") for c in f.fields or ()]
    own = [n for n in by if n in OF_PAGES]
    df = frame(con, "SELECT DISTINCT d.text_id, d.engine, d.domain AS site, d.type_group AS site_type FROM source_details d "
                    f"WHERE d.role = 'cited' AND d.text_id IS NOT NULL AND d.answer_id IN (SELECT answer_id FROM ({sql}) b)"
                    + "".join(f" AND {c}" for c, _ in said), [*params, *(v for _, values in said for v in values)])
    return df[["text_id", *own]].drop_duplicates(ignore_index=True)


def items(con, f, by=(), item_type="answer"):
    """The base set's answers, or its cited page texts, split by `by`."""
    df = basis.answers(con, f) if item_type == "answer" else pages(con, f, by)
    return grouped(con, f, df, by, item_type)


def per_unit(ans, units, column, by, wanted=None, item="answer_id"):
    """Of the answers (or what `item` is the id of) of each group, how many have each unit (units: `item`, `column`): the rate per unit, 0 in a
    group without. wanted: the units to give; None = every one met."""
    by = list(by)
    met = units.drop_duplicates().merge(ans[[item, *by]], on=item)
    names = list(met[column].value_counts().index) if wanted is None else list(wanted)
    if ans.empty or not names:
        return pd.DataFrame(columns=[column, *by, "k", "n"])
    n = ans.groupby(by).size().rename("n").reset_index() if by else pd.DataFrame({"n": [len(ans)]})
    k = met.groupby([column, *by]).size().rename("k").reset_index()
    out = pd.DataFrame({column: names}).merge(n, how="cross").merge(k, on=[column, *by], how="left")
    return out.assign(k=out["k"].fillna(0).astype(int))[[column, *by, "k", "n"]]
