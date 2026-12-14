"""A validated reply flattened into analysis_fields rows, what the dashboard reads.

Shape rule (definitions.check_shape() enforces it at load): top-level fields are scalars, lists of scalars, objects
or lists of objects; an object holds scalars, lists of scalars or objects of scalars. Per row:
- record: the top-level field for lists and objects; '' for a top-level scalar;
- position: the index (1…) in a top-level list of objects, else 0;
- field: the path inside the record, dots between levels ('' for the items of a top-level list of scalars);
- n: the index (1…) in a list of scalars, else 0;
- value: the value as text (booleans `true` / `false`); number: numbers and booleans (1 / 0) as a float.
Empty lists give no rows.
"""

SCALARS = (str, int, float, bool, type(None))


def _row(record, position, field, n, value):
    if isinstance(value, bool):
        return (record, position, field, n, "true" if value else "false", 1.0 if value else 0.0)
    if isinstance(value, (int, float)):
        return (record, position, field, n, str(value), float(value))
    return (record, position, field, n, value, None)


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
