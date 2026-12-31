"""What a page is asked for: the names and values in its address, which are those of the MCP tools' inputs
(figures/inputs.py). Read here from text; whether they exist is for inputs.filters() to say, in the same words."""
import re

import config
from figures.fields import CannotAnswer
from figures.inputs import BRANDED, address

VIEW = ("weeks", "end", "provider", "perspective", "engines", "groups", "prompts")   # what the two tabs have in common
SAID = ("brand", "site", "page", "fields")   # filters on what an answer says
LISTS = ("engines", "groups", "prompts", "columns", *SAID)
WHOLE = {"weeks": (1, config.MAX_WEEKS), "prompts": (0, None), "page": (0, None), "from_row": (0, None), "from_char": (0, None),
         "version": (0, None), "collection": (0, None), "compare_to": (0, None), "change": (0, None)}
NUMBER = re.compile(r"[0-9]{1,9}")   # a database's id at most


class Asked(dict):
    """The inputs given, by name; `path` is the page they were given to."""

    def __init__(self, path, given):
        super().__init__(given)
        self.path = path

    def __getattr__(self, name):
        """An input, None when it wasn't given: for the templates."""
        return self.get(name)

    def link(self, path=None, only=None, **changes):
        """The address of this page, or of another, with these inputs (`only` some of them) and changes: None takes one
        out."""
        kept = {k: v for k, v in self.items() if only is None or k in only}
        return address(path or self.path, **{**kept, **changes})


def read(request, *names, path=None, **choices):
    """The Asked of a request whose page takes `names`, and `choices`: a name with the values it may have. An empty value
    is one not given, as a form sends it. Raises CannotAnswer."""
    known, given = (*names, *choices), {}
    for name, value in request.query_params.multi_items():
        if name not in known:
            raise CannotAnswer(f"this page has no filter {name!r}: {', '.join(known)}")
        if not value.strip():
            continue
        if "\0" in value:
            raise CannotAnswer(f"{name} holds a character that no text has")
        value = _whole(name, value.strip()) if name in WHOLE else value.strip()
        if name in choices and value not in choices[name]:
            raise CannotAnswer(f"{name} is one of {', '.join(choices[name])}, not {value!r}")
        if name not in LISTS:
            given[name] = value
        elif value not in given.setdefault(name, []):
            given[name].append(value)
    return Asked(path or request.url.path, given)


def view(asked):
    """What inputs.filters() takes of these inputs."""
    return {k: v for k, v in asked.items() if k in (*VIEW, *SAID, "branded")}


def _whole(name, value):
    least, most = WHOLE[name]
    if not NUMBER.fullmatch(value) or int(value) < least or most and int(value) > most:
        raise CannotAnswer(f"{name} is a whole number" + (f" from {least} to {most}" if most else "") + f", not {value!r}")
    return int(value)


def number(text):
    """The id in a path, or None when it can't be one."""
    return int(text) if NUMBER.fullmatch(text) else None


KINDS = tuple(BRANDED)   # the values of `branded`
