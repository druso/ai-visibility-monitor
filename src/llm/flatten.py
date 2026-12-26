"""A validated reply flattened into analysis_fields rows, what the dashboard reads.

Shape rule (definitions.check_shape() enforces it at load): top-level fields are scalars, lists of scalars, objects
or lists of objects; an object holds scalars, lists of scalars or objects of scalars. Per row:
- record: the top-level field for lists and objects; '' for a top-level scalar;
- position: the index (1…) in a top-level list of objects, else 0;
- field: the path inside the record, dots between levels ('' for the items of a top-level list of scalars);
- n: the index (1…) in a list of scalars, else 0;
- value: the value as text (booleans `true` / `false`); number: numbers and booleans (1 / 0) as a float.
Empty lists give no rows.

The same rule read from the schema: fields() gives each field's kind, what the dashboard and the eval go by:
- enum:        a scalar with an enum (top level, or inside a top-level object) -> distribution of its values;
- occurrence:  a list of objects with an enum -> share of items with each value, and the quotes;
- stances:     an object of objects that each have an enum -> per key, the distribution of that enum, and quotes;
- strings:     a list of strings, or a scalar without enum -> the most frequent values.
"""

SCALARS = (str, int, float, bool, type(None))


def text(value):
    """A scalar as the `value` of its row."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value) if isinstance(value, (int, float)) else value


def _row(record, position, field, n, value):
    return (record, position, field, n, text(value), float(value) if isinstance(value, (int, float)) else None)


def _inside(record, position, prefix, node, rows):
    """An object's fields (any depth the shape rule allows)."""
    for k, v in node.items():
        field = f"{prefix}.{k}" if prefix else k
        if isinstance(v, dict):
            _inside(record, position, field, v, rows)
        elif isinstance(v, list):
            rows += [_row(record, position, field, i, x) for i, x in enumerate(v, 1)]
        else:
            rows.append(_row(record, position, field, 0, v))


def flatten(data):
    """Rows (record, position, field, n, value, number), in the reply's order."""
    rows = []
    for k, v in data.items():
        if isinstance(v, dict):
            _inside(k, 0, "", v, rows)
        elif isinstance(v, list):
            for i, x in enumerate(v, 1):
                if isinstance(x, dict):
                    _inside(k, i, "", x, rows)
                else:
                    rows.append(_row(k, 0, "", i, x))
        else:
            rows.append(_row("", 0, k, 0, v))
    return rows


# ---- The schema's fields --------------------------------------------------------------------------------------------

def _enum(node):
    return isinstance(node, dict) and isinstance(node.get("enum"), list)


def _quote_field(props):
    texts = _texts(props)
    return next((k for k in texts if "quote" in k), next(iter(texts), None))


def _texts(props):
    return [k for k, v in props.items() if v.get("type") == "string" and not _enum(v)]


def fields(schema_):
    """The schema's fields as [{name, kind, record, field, enum, values, quote, texts, keys, listed}] (see the module
    docstring); texts: the text fields a list's object has; listed: whether a `strings` field is a list of texts, none of
    them null."""
    out = []
    for name, node in (schema_ or {}).get("properties", {}).items():
        t = node.get("type")
        if t == "array" and node.get("items", {}).get("type") == "object":
            props = node["items"].get("properties", {})
            for k, v in props.items():
                if _enum(v):
                    out.append({"name": name, "kind": "occurrence", "record": name, "enum": k, "values": v["enum"],
                                "quote": _quote_field(props), "texts": _texts(props)})
        elif t == "array":
            out.append({"name": name, "kind": "strings", "record": name, "field": "",
                        "listed": node.get("items", {}).get("type") == "string"})
        elif t == "object":
            props = node.get("properties", {})
            inner = {k: v for k, v in props.items() if v.get("type") == "object"}
            if inner:
                first = next(iter(inner.values()))
                enum = next((k for k, v in first.get("properties", {}).items() if _enum(v)), None)
                if enum:
                    out.append({"name": name, "kind": "stances", "record": name, "enum": enum,
                                "values": first["properties"][enum]["enum"], "keys": list(inner),
                                "quote": _quote_field(first.get("properties", {}))})
            for k, v in props.items():
                if _enum(v):
                    out.append({"name": f"{name}.{k}", "kind": "enum", "record": name, "field": k,
                                "values": v["enum"]})
        elif _enum(node):
            out.append({"name": name, "kind": "enum", "record": "", "field": name, "values": node["enum"]})
        else:
            out.append({"name": name, "kind": "strings", "record": "", "field": name, "listed": False})
    return out
