"""What the LLM analyses found, as columns of a list of answers or pages: per item and field what it says, with the quote
that goes with it."""
import pandas as pd

from figures import fields, frame
from storage import marks


def quote_of(con, field):
    """The path of the text that goes with a field: one beside it in the same object, called a quote or the first. None at
    the top level, and for a text itself."""
    if not field.record or field.kind == "text":
        return None
    beside = field.path.rpartition(".")[0]
    texts = [f.path for f in next(iter(fields.versions(con, field.analysis).values()), {}).values()
             if f.kind == "text" and f.record == field.record and f.path and f.path.rpartition(".")[0] == beside]
    return next((p for p in texts if "quote" in p.rpartition(".")[2]), next(iter(texts), None))


def read_by(con, analysis, ids, item_type="answer"):
    """Those of these answers or page texts that the analysis has read: about the others it says nothing."""
    ids, key = sorted({int(i) for i in ids}), marks.COLUMN[item_type]
    return {r[0] for r in con.execute(f"SELECT {key} FROM current_outputs WHERE analysis = ? AND {key} IN "
                                      f"({','.join('?' * len(ids))})", [analysis, *ids])} if ids else set()


def unread_notes(con, names, ids, item_type):
    """A sentence per analysis filtered on (its fields' names) that hasn't read all of these answers or page texts, the ones
    the filter chose from."""
    ids, notes = {int(i) for i in ids if not pd.isna(i)}, []
    for analysis in dict.fromkeys(fields.ask(con, name).field.analysis for name in names):
        if left := len(ids) - len(read_by(con, analysis, ids, item_type)):
            notes.append(f"{analysis} hasn't read {left} of the {len(ids)} {item_type}s this was looked for in: one that isn't "
                         "here may just not have been read.")
    return notes


def column(con, asked, ids, item_type="answer"):
    """{item id: what the output that counts for it says of a field (fields.Asked; with a value, only that)}: a text, or
    a list of texts for a field that can have several, `value — "quote"`, a stance's as `item: value — "quote"`. An item
    no version with the field has read isn't there."""
    field, ids = asked.field, sorted({int(i) for i in ids})
    if not ids:
        return {}
    if field.kind == "stances":
        out = {}
        for x in field.items:
            for i, v in column(con, fields.Asked(x), ids, item_type).items():
                out.setdefault(i, []).append(f"{x.name.split('.', 1)[1]}: {v}")
        return out
    quote, key = quote_of(con, field), marks.COLUMN[item_type]
    paths = [field.path, *([quote] if quote is not None else [])]
    df = frame(con, f"SELECT o.{key} AS item, af.position, af.field, af.n, af.value FROM current_outputs o "
                    "JOIN analysis_fields af ON af.output_id = o.output_id WHERE o.analysis = ? AND af.record = ? "
                    f"AND af.field IN ({','.join('?' * len(paths))}) AND o.{key} IN ({','.join('?' * len(ids))}) "
                    "ORDER BY o.output_id, af.position, af.n", [field.analysis, field.record, *paths, *ids])
    quotes = {(r.item, r.position): r.value for r in df[df["field"] == quote].itertuples()} if quote is not None else {}
    out = {}
    for r in df[df["field"] == field.path].itertuples():
        value = fields.NOT_GIVEN if pd.isna(r.value) else r.value
        if asked.op and value != asked.value:
            continue
        said = quotes.get((r.item, r.position))
        out.setdefault(int(r.item), []).append(f'{value} — "{said}"' if isinstance(said, str) and said.strip() else value)
    several = field.listed or field.kind == "several"
    return {i: v if several else v[0] for i, v in out.items()}
