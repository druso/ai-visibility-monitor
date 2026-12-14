"""`{{name}}` placeholders in an analysis's prompt, message templates and schema, filled per item from its context.

No template engine: a placeholder is replaced by the context's value. In text, a list is joined with ", ". In the
schema a placeholder may only be a whole string ("{{brands_found_list}}") and is replaced by the value itself (a list
becomes, e.g., an `enum`). An `enum` filled with an empty list (strict mode rejects it) is dropped and its array gets
`maxItems: 0`.
"""
import copy
import re

PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")

# The variables code builds per item type (tasks/analyse.py, contexts()). Lists are marked: in a schema they fill an
# enum; in text they are joined.
VARIABLES = {
    "answer": {"content", "question", "engine", "provider", "run_date", "brands_found", "brands_found_list"},
    "page": {"content", "url", "title", "published", "domain", "domain_type", "brands_found", "brands_found_list"},
}
LISTS = {"brands_found_list"}


def placeholders(text):
    """The variable names used in a text, in order of first use."""
    return list(dict.fromkeys(PLACEHOLDER.findall(text or "")))


def schema_placeholders(schema):
    """(path, name, whole) for every string in the schema that holds a placeholder; whole = the string is nothing
    but the placeholder (the only form allowed)."""
    out = []

    def walk(node, path):
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, f"{path}.{k}" if path else k)
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, f"{path}[{i}]")
        elif isinstance(node, str):
            for name in PLACEHOLDER.findall(node):
                out.append((path, name, PLACEHOLDER.fullmatch(node.strip()) is not None))

    walk(schema, "")
    return out


def _text_value(value):
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v) for v in value)
    return str(value)


def fill_text(text, context):
    """Replace every placeholder; an unknown one raises KeyError (the loader rejects those beforehand)."""
    return PLACEHOLDER.sub(lambda m: _text_value(context[m.group(1)]), text)


def fill_schema(schema, context):
    """A copy of the schema with whole-string placeholders replaced by their values, and empty enums turned into
    `maxItems: 0` on their array. Raises ValueError for an empty enum outside an array's items."""
    def fill(node):
        if isinstance(node, dict):
            return {k: fill(v) for k, v in node.items()}
        if isinstance(node, list):
            return [fill(v) for v in node]
        if isinstance(node, str):
            m = PLACEHOLDER.fullmatch(node.strip())
            if m:
                return copy.deepcopy(context[m.group(1)])
            return PLACEHOLDER.sub(lambda m: _text_value(context[m.group(1)]), node)
        return node

    def empty_enums(node, path):
        if isinstance(node, dict):
            items = node.get("items")
            if isinstance(items, dict) and items.get("enum") == []:
                del items["enum"]
                node["maxItems"] = 0
            if node.get("enum") == []:
                raise ValueError(f"{path or 'schema'}: its enum is empty for this item, and only an array's items "
                                 f"may have an empty enum")
            for k, v in node.items():
                empty_enums(v, f"{path}.{k}" if path else k)
        elif isinstance(node, list):
            for i, v in enumerate(node):
                empty_enums(v, f"{path}[{i}]")

    out = fill(schema)
    empty_enums(out, "")
    return out


def sample_context(item_type):
    """A context with every variable of the item type, for validating a definition at load."""
    return {v: (["Brand A", "Brand B"] if v in LISTS else f"<{v}>") for v in VARIABLES[item_type]}
