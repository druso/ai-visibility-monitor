"""The fields of the LLM analyses: what each is called, its kind, what can be asked of it, and which versions of its
analysis could have given a value. All from the schemas, never from a name in the code (docs/llm_analysis.md, "Asking for
a field").

A field is named `<analysis>.<field>`: a top-level field by its name, one inside an object as `<object>.<field>`, and in
a list of objects `<list>.<field>`. Shorter where nothing is lost: a list of objects with one field of fixed values goes
by the list's name (`risks` for `risks.risk`), and so does an object inside an object (`values.nature` for
`values.nature.stance`). `values` alone is then every one of them.

Kinds:
- one:     one of fixed values;                       - several: any number of them (each item counts once per value);
- yes_no:  true or false;                             - stances: an object whose objects each have fixed values;
- number:  a number, or one per entry of a list;      - text:    a text, or a list of texts."""
import json
import re
from dataclasses import dataclass, replace

from llm import definitions, flatten

OPERATORS = (">=", "<=", "=", ">", "<")
NOT_GIVEN = "(not given)"   # the value of a field that may be null, and is
NONE = "(none)"             # a list without entries, as a group of its own


class CannotAnswer(ValueError):
    """A question that can't be answered as asked: the message says what to ask instead."""


@dataclass(frozen=True)
class Field:
    name: str              # without its analysis
    kind: str
    record: str            # record and path: where analysis_fields has it (llm/flatten.py)
    path: str
    values: tuple = None   # as stored (flatten.text()); None: not fixed
    items: tuple = ()      # stances: its fields, one per item
    listed: bool = False   # an item can have several
    analysis: str = ""

    @property
    def full(self):
        return f"{self.analysis}.{self.name}"

    @property
    def splits(self):
        return self.kind in ("one", "yes_no", "several")


# ---- The schema ----------------------------------------------------------------------------------------------------

def _types(node):
    t = node.get("type")
    return set(t if isinstance(t, list) else [t]) - {"null", None}


def _values(node):
    enum = node.get("enum")
    return tuple(NOT_GIVEN if v is None else flatten.text(v) for v in enum) if isinstance(enum, list) else None


def _scalar(name, record, path, node, listed=False):
    values, types = _values(node), _types(node)
    if types == {"boolean"}:
        kind, values = ("several" if listed else "yes_no"), ("true", "false")
    elif values is not None:
        kind = "several" if listed else "one"
    else:
        kind = "number" if types and types <= {"number", "integer"} else "text"
    return Field(name, kind, record, path, values, listed=listed)


def _inside(name, record, props, listed):
    """The fields of an object: of its scalars, lists of scalars and objects of scalars."""
    out = []
    for k, node in props.items():
        if definitions.is_object(node):
            inner = node.get("properties") or {}
            fixed = [x for x, v in inner.items() if _values(v) is not None]
            for x, v in inner.items():
                short = fixed == [x] and not listed
                out.append(_scalar(f"{name}.{k}" if short else f"{name}.{k}.{x}", record, f"{k}.{x}", v, listed))
        elif definitions.is_scalar(node):
            out.append(_scalar(f"{name}.{k}", record, k, node, listed))
        else:
            out.append(_scalar(f"{name}.{k}", record, k, node.get("items") or {}, True))
    return out


def read(schema):
    """The fields of a schema, in its order: {name: Field}."""
    out = []
    for name, node in ((schema or {}).get("properties") or {}).items():
        if definitions.is_object(node):
            props = node.get("properties") or {}
            inside = _inside(name, name, props, False)
            stances = tuple(f for f in inside if f.kind == "one" and f.name.count(".") == 1
                            and definitions.is_object(props[f.name.split(".", 1)[1]]))
            if stances:
                values = tuple(dict.fromkeys(v for f in stances for v in f.values))
                out.append(Field(name, "stances", name, "", values, stances))
            out += inside
        elif definitions.is_list(node, definitions.is_object):
            inside = _inside(name, name, node["items"].get("properties") or {}, True)
            fixed = [f for f in inside if f.kind == "several"]
            out += [replace(f, name=name) if fixed == [f] else f for f in inside]
        elif definitions.is_scalar(node):
            out.append(_scalar(name, "", name, node))
        else:
            out.append(_scalar(name, name, "", node.get("items") or {}, True))
    return {f.name: f for f in out}


def versions(con, analysis):
    """{version: its fields}, the current version first. {} for an analysis there is none of."""
    return {v: read(json.loads(s)) for v, s in con.execute(
        "SELECT version, schema FROM analyses WHERE name = ? ORDER BY current_since DESC", (analysis,))}


def _at(fields, record, path):
    return next((f for f in fields.values() if f.kind != "stances" and (f.record, f.path) == (record, path)), None)


def answering(con, analysis, record, path, value=None):
    """The versions of an analysis that could have given a field (and, with a value, that value): what a share of it is
    out of. A value no version declares: those with the field."""
    have = {v: f for v, fields in versions(con, analysis).items() if (f := _at(fields, record, path))}
    if value is None:
        return set(have)
    return {v for v, f in have.items() if f.values is None or value in f.values} or set(have)


# ---- Asking for one --------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Asked:
    """A field, and what is asked of it: op None = the field as a whole."""
    field: Field
    op: str = None
    value: str = None

    @property
    def name(self):
        return f"{self.field.full}{self.op or ''}{self.value or ''}"


def named(fields, name):
    """The field of one version that goes by this name, short or in full, or None."""
    return fields.get(name) or next((x for x in fields.values() if x.kind != "stances"
                                     and name == ".".join(p for p in (x.record, x.path) if p)), None)


def find(con, name):
    """The Field of a name `<analysis>.<field>`, in the current version or, when it has gone since, the latest that has
    it; its values are those of every version. Raises CannotAnswer."""
    analysis, _, rest = name.partition(".")
    if not (every := versions(con, analysis)):
        names = [r[0] for r in con.execute("SELECT name FROM current_analyses ORDER BY name")]
        raise CannotAnswer(f"unknown analysis {analysis!r} in {name!r}: a field is <analysis>.<field>, and the analyses "
                           f"are {names}")
    found = None
    for fields in every.values():
        if (f := named(fields, rest)) is None:
            continue
        if found is None:
            found = f
        elif f.values and found.values and (f.kind, f.record, f.path) == (found.kind, found.record, found.path):
            found = replace(found, values=tuple(dict.fromkeys((*found.values, *f.values))))
    if found is None:
        raise CannotAnswer(f"{analysis} has no field {rest!r}; its fields: {list(next(iter(every.values())))}")
    return replace(found, analysis=analysis, items=tuple(replace(f, analysis=analysis) for f in found.items))


def ask(con, text):
    """`<analysis>.<field>`, alone or with `=<value>` (a number also `>=`, `<=`, `>`, `<`), as an Asked. Raises
    CannotAnswer naming what is accepted."""
    m = re.match(r"(.*?)(>=|<=|=|>|<)(.*)$", text, re.S)
    field = find(con, (m[1] if m else text).strip())
    if not m:
        return Asked(field)
    op, value = m[2], m[3].strip()
    if field.kind == "stances":
        raise CannotAnswer(f"{field.full} has one value per item: name the item, as in "
                           f"{field.items[0].full}={field.items[0].values[0]}; its items: {[f.name for f in field.items]}")
    if field.kind == "number":
        try:
            float(value)
        except ValueError:
            raise CannotAnswer(f"{field.full} is a number, and {value!r} is none") from None
    elif op != "=":
        raise CannotAnswer(f"{op} is for numbers, and {field.full} is none: use =")
    elif field.values is not None and value not in field.values:
        raise CannotAnswer(f"{value!r} is no value of {field.full}; its values: {list(field.values)}")
    return Asked(field, op, value)


@dataclass(frozen=True)
class Condition:
    """A filter on one field: any of these tests holds (`versions`: those that give it as a number)."""
    asked: tuple
    versions: tuple = ()

    def sql(self, item, item_type):
        """(SQL, params): whether the output that counts for an item (its id) has it."""
        f, tests, params = self.asked[0].field, [], []
        for a in self.asked:
            if f.kind == "number":   # CASE: another version's text is never read as a number
                marks_ = ",".join("?" * len(self.versions)) or "NULL"
                tests.append(f"CASE WHEN fo.version IN ({marks_}) THEN CAST(fa.value AS REAL) END {a.op} ?")
                params += [*self.versions, float(a.value)]
            else:
                tests.append("fa.value IS NULL" if a.value == NOT_GIVEN else "fa.value = ?")
                params += [] if a.value == NOT_GIVEN else [a.value]
        column = "answer_id" if item_type == "answer" else "text_id"
        return (f"{item} IN (SELECT fo.{column} FROM current_outputs fo JOIN analysis_fields fa "
                "ON fa.output_id = fo.output_id WHERE fo.analysis = ? AND fa.record = ? AND fa.field = ? "
                f"AND ({' OR '.join(tests)}))", [f.analysis, f.record, f.path, *params])


def conditions(con, texts):
    """What Filters.fields takes, from `<analysis>.<field>=<value>` texts: of one field's values any, of different fields
    all."""
    per = {}
    for a in (ask(con, t) for t in texts):
        if a.op is None:
            raise CannotAnswer(f"a filter on {a.field.full} needs a value: {a.field.full}=<value>"
                               + (f", one of {list(a.field.values)}" if a.field.values else ""))
        per.setdefault(a.field.full, []).append(a)
    return tuple(Condition(tuple(asked), tuple(sorted(numeric(con, asked[0].field)))) for asked in per.values())


def numeric(con, field):
    """The versions in which a number field is one."""
    if field.kind != "number":
        return set()
    return {v for v, fields in versions(con, field.analysis).items()
            if (f := _at(fields, field.record, field.path)) and f.kind == "number"}
