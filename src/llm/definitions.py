"""Analysis definitions: read a folder of analyses/ (analysis.yaml, prompt.md, schema.json, optional views.sql),
validate it, and give it a version.

A definition is a dict: name, config (the YAML, parsed), prompt, schema, views (SQL or None), version. The same
validation runs on a definition read back from the `analyses` table (from_parts()), so a version saved by the app
passes the same rules. A bad definition raises DefinitionError naming the file and the problem.

The version is a hash of the parsed config, the prompt and the schema (not views.sql: a view doesn't change a
reply): a comment-only YAML edit doesn't make a new version, and the app's save of the same content hashes the same.
"""
import hashlib
import json
import re
from pathlib import Path

import jsonschema
import yaml

import config
from llm import templates, triggers

ROOT = config.ANALYSES_DIR
ITEM_TYPES = ("answer", "page")
KEYS = {"description", "applies_to", "trigger", "stopper", "models", "quote_fields", "false_match_field", "message"}
REQUIRED = {"applies_to", "trigger", "message"}
SCALAR_TYPES = {"string", "number", "integer", "boolean", "null"}
NAME = re.compile(r"^[a-z][a-z0-9_]*$")   # it goes into job keys and SQL literals


class DefinitionError(Exception):
    pass


def version(cfg, prompt, schema):
    blob = json.dumps({"config": cfg, "prompt": prompt, "schema": schema}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(blob.encode()).hexdigest()[:10]


def read_folder(path):
    """The raw parts of a folder: name, config, prompt, schema, views. Raises DefinitionError."""
    path = Path(path)

    def read(file, parse=str):
        try:
            text = (path / file).read_text(encoding="utf-8")
            if "\0" in text:
                raise ValueError("holds a NUL character")
            return parse(text)
        except (OSError, ValueError, yaml.YAMLError) as e:   # ValueError: not UTF-8, not JSON, an impossible date
            raise DefinitionError(f"{path / file}: {e}") from None

    return {"name": path.name, "config": read("analysis.yaml", yaml.safe_load), "prompt": read("prompt.md"),
            "schema": read("schema.json", json.loads),
            "views": read("views.sql") if config.present(path / "views.sql") else None}


def load(path, brand_names=None):
    """A validated definition from a folder."""
    return from_parts(**read_folder(path), where=Path(path), brand_names=brand_names)


def load_all(root=ROOT, brand_names=None):
    """Every analysis folder under root (folders starting with `_` are skipped), as {name: definition}."""
    if not Path(root).is_dir():      # a configuration without analyses
        return {}
    try:
        folders = [p for p in sorted(Path(root).iterdir()) if p.is_dir() and not p.name.startswith(("_", "."))]
    except OSError as e:
        raise DefinitionError(f"{root}: {e}") from None
    return {p.name: load(p, brand_names) for p in folders}


def from_parts(name, config, prompt, schema, views=None, where=None, brand_names=None):
    """Validate the parts and return the definition. `where` names the source in errors (a folder; default
    `analysis <name>`). brand_names: the tracked brands a trigger may name (from the database; None = not checked)."""
    where = Path(where) if where else None

    def err(file, problem):
        raise DefinitionError(f"{(where / file if file else where) if where else f'analysis {name} ({file})'}: "
                              f"{problem}")

    cfg = config
    if not NAME.match(name or ""):
        err("", f"the analysis name `{name}` must be lowercase letters, digits and `_`, starting with a letter")
    if not isinstance(cfg, dict):
        err("analysis.yaml", "must be a mapping of keys")
    if unknown := set(cfg) - KEYS:
        err("analysis.yaml", f"unknown keys {sorted(unknown, key=str)} (known: {', '.join(sorted(KEYS))})")
    if missing := REQUIRED - set(cfg):
        err("analysis.yaml", f"missing keys {sorted(missing)}")
    if not isinstance(cfg.get("description"), (str, type(None))):   # a date, which YAML reads from 2026-01-15
        err("analysis.yaml", "`description` must be a text: put it in quotes")
    applies = cfg["applies_to"]
    if not isinstance(applies, list) or not applies or any(t not in ITEM_TYPES for t in applies):
        err("analysis.yaml", f"`applies_to` must be a non-empty list of {', '.join(ITEM_TYPES)}")
    try:
        triggers.check("trigger", cfg["trigger"], allow_always=True, brand_names=brand_names)
        if cfg.get("stopper") is not None:
            triggers.check("stopper", cfg["stopper"], allow_always=False, brand_names=brand_names)
    except ValueError as e:
        err("analysis.yaml", str(e))
    _check_models(cfg.get("models"), lambda p: err("analysis.yaml", p))
    message = cfg["message"]
    if not isinstance(message, dict) or any(not isinstance(message.get(t), str) or not message[t].strip()
                                            for t in applies):
        err("analysis.yaml", f"`message` must have a template for each item type in applies_to ({applies})")
    if extra := set(message) - set(applies):
        err("analysis.yaml", f"`message` has templates for {sorted(extra, key=str)}, not in applies_to")
    if not isinstance(prompt, str) or not prompt.strip():
        err("prompt.md", "is empty")

    # Placeholders: known variables of every item type the analysis applies to.
    for t in applies:
        known = templates.VARIABLES[t]
        for file, text in (("prompt.md", prompt), ("analysis.yaml", message[t])):
            if bad := [v for v in templates.placeholders(text) if v not in known]:
                err(file, f"unknown placeholders {bad} for item type {t} (known: {', '.join(sorted(known))})")
        for path, var, whole in templates.schema_placeholders(schema):
            if not whole:
                err("schema.json", f"{path}: a placeholder must be the whole string, e.g. \"{{{{{var}}}}}\"")
            if var not in known:
                err("schema.json", f"{path}: unknown placeholder {var} for item type {t}")

    # Schema: strict-mode compatible, the shape rule, valid once filled.
    if not isinstance(schema, dict) or schema.get("type") != "object":
        err("schema.json", "the top level must be an object (`\"type\": \"object\"`)")
    try:
        check_strict(schema)
        check_shape(schema)
        for t in applies:
            filled = templates.fill_schema(schema, templates.sample_context(t))
            jsonschema.Draft202012Validator.check_schema(filled)
            check_strict(filled)
    except (ValueError, jsonschema.SchemaError) as e:
        err("schema.json", getattr(e, "message", None) or str(e))
    except TypeError as e:   # a keyword with a value of another kind, met before the schema's own check
        err("schema.json", f"not a JSON schema: {e}")

    quote_fields = cfg.get("quote_fields") or []
    if not isinstance(quote_fields, list) or not all(isinstance(q, str) for q in quote_fields):
        err("analysis.yaml", "`quote_fields` must be a list of paths, e.g. [risks.quote, values.*.quote]")
    for q in quote_fields:
        if problem := _check_path(schema, q):
            err("analysis.yaml", f"`quote_fields` {q}: {problem}")
    fm = cfg.get("false_match_field")
    if fm is not None:
        node = schema.get("properties", {}).get(fm) if isinstance(fm, str) else None
        if not (isinstance(node, dict) and node.get("type") == "array"
                and isinstance(node.get("items"), dict) and node["items"].get("type") == "string"):
            err("analysis.yaml", f"`false_match_field` {fm}: must be a top-level list of strings in the schema")

    try:
        hash_ = version(cfg, prompt, schema)
    except ValueError as e:   # half of a character pair (\ud83d), which UTF-8 can't write
        err("", f"holds a text that can't be stored: {e}")
    return {"name": name, "config": cfg, "prompt": prompt, "schema": schema, "views": views, "version": hash_}


def _check_models(models, err):
    if models is None:
        return
    if not isinstance(models, dict) or set(models) - {"batch", "sync"}:
        err("`models` must be a mapping with `batch` and / or `sync`, each a list of deployment names")
    for mode, names in models.items():
        if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
            err(f"`models.{mode}` must be a non-empty list of deployment names")
        for n in names:
            if not any(n.startswith(p) for p in config.LLM_MODELS):
                err(f"`models.{mode}`: {n} matches no config.LLM_MODELS prefix ({', '.join(config.LLM_MODELS)})")


def mode(definition):
    """How the analysis runs on the queue: "sync" when its `models` has `sync` and no `batch` (a model deployed only
    sync, e.g. gpt-6-luna), "batch" when it has `batch`, None when it sets no models (the task's mode,
    config.TASKS)."""
    own = definition["config"].get("models") or {}
    if own.get("batch"):
        return "batch"
    return "sync" if own.get("sync") else None


def models(definition, item_type, sync):
    """The deployments an analysis uses, attempt by attempt: its own, else config.TASKS["analyse_<item type>"]. A
    sync-only analysis has no batch models: asking for them raises ValueError (never the task's batch default)."""
    own = (definition["config"].get("models") or {}).get("sync" if sync else "batch")
    if own:
        return own
    if not sync and mode(definition) == "sync":
        raise ValueError(f"analysis {definition['name']} runs sync only: it has no batch models")
    return config.TASKS[f"analyse_{item_type}"]["sync_models" if sync else "batch_models"]


# ---- Schema rules --------------------------------------------------------------------------------------------------

def _types(node):
    t = node.get("type")
    return set(t) if isinstance(t, list) else ({t} if t else set())


def is_scalar(node):
    if not isinstance(node, dict):
        return False
    t = _types(node)
    return (bool(t) and t <= SCALAR_TYPES) or (not t and "enum" in node)


def is_object(node):
    return isinstance(node, dict) and ("object" in _types(node) or "properties" in node)


def is_list(node, of):
    return isinstance(node, dict) and "array" in _types(node) and of(node.get("items"))


def check_strict(schema, path="schema"):
    """Every object closes its properties and requires them all (Azure / OpenAI strict structured output)."""
    if isinstance(schema, dict):
        if is_object(schema):
            if schema.get("additionalProperties") is not False:
                raise ValueError(f"{path}: every object needs `\"additionalProperties\": false` (strict mode)")
            props = set(schema.get("properties") or {})
            if missing := props - set(schema.get("required") or []):
                raise ValueError(f"{path}: every property must be required (strict mode); not required: "
                                 f"{sorted(missing)}")
        for k, v in schema.items():
            if k in ("properties", "$defs", "definitions") and isinstance(v, dict):
                for name, sub in v.items():
                    check_strict(sub, f"{path}.{name}")
            elif isinstance(v, (dict, list)) and k not in ("enum", "const", "default", "examples"):
                check_strict(v, path if k in ("items", "anyOf", "oneOf", "allOf") else f"{path}.{k}")
    elif isinstance(schema, list):
        for x in schema:
            check_strict(x, path)


def check_shape(schema):
    """Top-level fields: scalars, lists of scalars, objects or lists of objects; an object holds scalars, lists of
    scalars or objects of scalars. At most three levels, so the flattener and the queries stay simple."""
    def obj_of_scalars(node):
        return is_object(node) and all(is_scalar(p) for p in (node.get("properties") or {}).values())

    def inner_object(node, path):
        if not is_object(node):
            raise ValueError(f"{path}: must be an object")
        for name, p in (node.get("properties") or {}).items():
            if not (is_scalar(p) or is_list(p, is_scalar) or obj_of_scalars(p)):
                raise ValueError(f"{path}.{name}: inside an object, a field must be a scalar, a list of scalars or "
                                 f"an object of scalars (shape rule)")

    for name, p in (schema.get("properties") or {}).items():
        if is_scalar(p) or is_list(p, is_scalar):
            continue
        if is_object(p):
            inner_object(p, name)
        elif is_list(p, is_object):
            inner_object(p["items"], f"{name}[]")
        else:
            raise ValueError(f"{name}: a top-level field must be a scalar, a list of scalars, an object or a list "
                             f"of objects (shape rule)")


def _check_path(schema, path):
    """None if the quote path leads to strings in the schema, else the problem."""
    nodes = [schema]
    for part in path.split("."):
        nxt = []
        for n in nodes:
            while isinstance(n, dict) and "array" in _types(n):
                n = n.get("items") or {}
            props = (n or {}).get("properties") or {}
            if part == "*":
                nxt += list(props.values())
            elif part in props:
                nxt.append(props[part])
        if not nxt:
            return f"no field `{part}` in the schema"
        nodes = nxt
    for n in nodes:
        while isinstance(n, dict) and "array" in _types(n):
            n = n.get("items") or {}
        if "string" not in _types(n):
            return "does not lead to a string"
    return None
