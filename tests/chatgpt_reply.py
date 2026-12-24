"""Hand-written Oxylabs ChatGPT replies, in the shape extraction/parsers/chatgpt.py reads. An answer is a list of
paragraphs, each a list of parts: text, Name(...) (a place ChatGPT shows as a card), Cite(url, ...) (a source mark)."""
import json


class Cite:
    def __init__(self, *urls):
        self.urls = urls


class Name(str):
    pass


def stream(paragraphs, found=None):
    """The events of raw_response: the search's pages (None: no search in the stream), then the answer as a program."""
    constants, components, code = {}, {}, []

    def constant(value):
        constants[str(len(constants))] = value
        return f'__dilConstants["{len(constants) - 1}"]'

    def component(tag, state):
        key = f"id-{len(components)}"
        components[key] = {"status": "resolved", "state": state}
        refs = constant(["turn0search1"])
        return f'__dilSafe(()=>(__dil.jsx({tag},{{"refs":{refs},"__resolutionId":{constant(key)}}})),null)'

    for parts in paragraphs:
        out = []
        for p in parts:
            if isinstance(p, Cite):
                out.append(component("Cite", {"items": [{"url": u, "title": f"Title of {u}"} for u in p.urls]}))
            elif isinstance(p, Name):
                out.append(f'__dil.jsx("bold",null,{component("Entity", {"value": str(p)})})')
            else:
                out.append(constant(p))
        code.append(f'__dil.jsx("text",null,{",".join(out)})')
    program = {"code": f"DIL.render(__dil.jsx(()=>{{return __dil.jsx(__dil.Fragment,null,{','.join(code)});}},"
                       '{"key":"body:0"}));',
               "constants": constants, "appData": {"opGenui": {"componentResults": components}}}
    events = [{"type": "content", "content": {"dil": program}}]
    if found is not None:
        entries = [{"url": u, "title": f"Title of {u}"} for u in found]
        events.insert(0, {"type": "reasoning", "status": {"reasoning": {"items": [
            {"searchSources": {"groups": [{"domain": "any.example", "entries": entries}]}}]}}})
    return [json.dumps(e) for e in events]


def markdown(paragraphs):
    """The same answer as markdown_text and markdown_json: a mark is a chip, its page's favicon, name and "+N"."""
    text, nodes = [], []

    def paragraph(children):
        nodes.append({"type": "paragraph", "children": children})

    for parts in paragraphs:
        words = "".join(f"**{p}**" if isinstance(p, Name) else p for p in parts if not isinstance(p, Cite))
        if words:
            text.append(words)
            paragraph([{"type": "text", "raw": words}])
        for c in (p for p in parts if isinstance(p, Cite)):
            icon = f"https://www.google.com/s2/favicons?domain={c.urls[0]}&sz=32"
            paragraph([{"type": "image", "attrs": {"url": icon}}])
            paragraph([{"type": "text", "raw": "Site"}])
            if len(c.urls) > 1:
                paragraph([{"type": "text", "raw": f"+{len(c.urls) - 1}"}])
    return "\n\n".join(text), nodes


def reply(paragraphs, citations=(), found=None, streamed=True, **fields):
    """The reply. citations: (url, origin) pairs, origin None for a reply without them."""
    md, nodes = markdown(paragraphs)
    j = {"markdown_text": md, "response_text": md, "markdown_json": nodes,
         "citations": [{"url": u, "title": "T", "text": "Site", **({"source": o} if o else {})} for u, o in citations]}
    if streamed:
        j["raw_response"] = stream(paragraphs, found)
    return {"results": [{"json": {**j, **fields}}]}
