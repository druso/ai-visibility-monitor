"""An MCP tool called on an open connection, without a server: what it returns, written out as the server does."""
import json

from mcpserver import descriptions, tools
from questions import reply

TOOLS = {fn.__name__: fn for fn in tools.TOOLS}


def call(con, tool, **given):
    """The reply as a dict, with `web`: whether the tool marked it as carrying web text, which must be as it declares."""
    text, web = reply.render(TOOLS[tool](con, **given))
    assert len(text) <= reply.MAX_CHARS
    assert not (web and descriptions.WEB_TEXT[tool] == descriptions.NEVER), f"{tool} says it never carries web text"
    return {**json.loads(text), **({"web": True} if web else {})}
