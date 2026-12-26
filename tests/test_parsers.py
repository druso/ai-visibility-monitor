"""Reading replies (extraction/parsers/) and merging sources per page (extraction/store.py). What every parser
guarantees: test_contract.py. Run with:
.venv/bin/pytest"""
import json
import re

import pytest

from chatgpt_reply import Cite, Name, reply
from common.brands import brand_mentions
from extraction import parsers, store
from extraction.parsers import brightdata, chatgpt, common, oxylabs
from storage import config_tables


def test_by_page_merges_variants():
    pages = store.by_page([
        common.source("https://www.a.eu/p?utm_source=chatgpt.com#:~:text=one", common.MARKED, "A", answer_quote="First."),
        common.source("https://b.eu/q", common.MARKED, "B"),
        common.source("https://a.eu/p/#:~:text=two", common.MARKED, "", "Site A", answer_quote="Second."),
        common.source("https://a.eu/p#:~:text=one", common.MARKED, answer_quote="First."),
    ])
    assert [p["url_key"] for p in pages] == ["https://a.eu/p", "https://b.eu/q"]
    a = pages[0]
    assert a["urls"] == ["https://www.a.eu/p?utm_source=chatgpt.com#:~:text=one", "https://a.eu/p/#:~:text=two",
                         "https://a.eu/p#:~:text=one"]
    assert (a["title"], a["source_name"]) == ("A", "Site A")
    assert a["page_quotes"] == ["one", "two"]
    assert a["answer_quotes"] == ["First.", "Second."]


def test_by_page_gives_a_page_one_role_and_one_rank():
    """A page has one row whatever the uses; within a role, marked pages come first, then those only linked."""
    pages = store.by_page([
        common.source("https://linked.eu/", common.LINKED), common.source("https://both.eu/", common.LINKED),
        common.source("https://both.eu/", common.IN_LIST), common.source("https://list.eu/", common.IN_LIST),
        common.source("https://marked.eu/", common.MARKED), common.source("https://both.eu/", common.MARKED),
        common.source("https://unknown.eu/", common.UNKNOWN), common.source("https://list.eu/", common.IN_LIST)])
    assert [(p["urls"][0], p["role"], p["marked"], p["linked"], p["rank"]) for p in pages] == [
        ("https://both.eu/", "cited", 1, 1, 1), ("https://marked.eu/", "cited", 1, 0, 2),
        ("https://linked.eu/", "cited", 0, 1, 3), ("https://list.eu/", "listed", 0, 0, 1),
        ("https://unknown.eu/", None, None, None, 1)]


def test_chip_quotes_only_when_unambiguous():
    sources = [common.source(u, common.MARKED) for u in (
        "https://spaguide.example/orchard-hall", "https://guidetovaldoria.example/a",
        "https://guidetovaldoria.example/b")]
    blocks = [("text", "Entry from 26 EUR."), ("chip", "spaguide.example"), ("text", "spaguide.example"), ("text", "+1"),
              ("text", "Rosewood Gardens is 15 minutes away."), ("chip", "guidetovaldoria.example"),
              ("text", "Guide to Valdoria"), ("text", "Sources:"), ("chip", "spaguide.example")]
    chatgpt.chip_quotes(blocks, sources)
    assert sources[0].answer_quotes == ["Entry from 26 EUR."]          # "Sources:" is a label
    assert sources[1].answer_quotes == sources[2].answer_quotes == []   # two pages on that domain


def test_bright_data_chip_blocks():
    md = ("Eight terraces on a **cliff** top.\n\n"
          "![](https://www.google.com/s2/favicons?domain=https://www.visitvaldoria.com&sz=32) \n\n"
          "Visit Valdoria\n\n+1\n\n[Official website](https://cliffside.com/)")
    assert brightdata._bd_blocks(md) == [("text", "Eight terraces on a cliff top."), ("chip", "visitvaldoria.com"),
                                      ("text", "Visit Valdoria"), ("text", "+1"), ("text", "Official website")]


# ---- ChatGPT: which pages the answer uses --------------------------------------------------------------

GUIDE, POST = "https://guidetovaldoria.example/x", "https://ellertonpost.example/spring"
FOUND, SHOP = "https://travelblog.example/gardens", "https://shop.example/rose-candle"
SITE = "https://www.rosewoodgardens.com/"


def sources(out):
    """{url: (role, marked, linked)} of what is stored, one per page."""
    return {p["urls"][0]: (p["role"], p["marked"], p["linked"]) for p in store.by_page(out.sources)}


def quotes(out):
    return {p["urls"][0]: p["answer_quotes"] for p in store.by_page(out.sources)}


ANSWER = [["Rosewood Gardens has a rose walk. ", Cite(GUIDE, POST), " It opens at nine.", Cite(POST)],
          [Name("Orchard Hall"), ": a walled garden.", Cite(GUIDE)], ["Both are near Ellerton."]]


def test_chatgpt_origins_and_marks_agree():
    """A page is cited when a mark points at it, listed when the search found it, no source when it only came with an
    image or a product. The quotes are the texts each mark follows."""
    out = parsers.parse("oxylabs", "chatgpt", reply(
        ANSWER, [(GUIDE, "search"), (GUIDE, "text"), (POST, "text"), (FOUND, "search"), (SHOP, "images"),
                 (SHOP, "shopping"), (SHOP + "/2", "offers")], found=[GUIDE, POST, FOUND], llm_model="gpt-test"))
    assert sources(out) == {GUIDE: ("cited", 1, 0), POST: ("cited", 1, 0), FOUND: ("listed", 0, 0)}
    assert quotes(out) == {GUIDE: ["Rosewood Gardens has a rose walk.", "Orchard Hall: a walled garden."],
                           POST: ["Rosewood Gardens has a rose walk.", "It opens at nine."], FOUND: []}
    assert out.not_told == [] and out.model == "gpt-test"


def test_chatgpt_reply_without_origins_reads_the_stream():
    """Replies whose citations[] don't say where a page comes from: the marks are cited, the search's pages listed, and
    a page the stream doesn't name (an image's) is no source."""
    pages = [(u, None) for u in (GUIDE, POST, FOUND, SHOP)]
    out = parsers.parse("oxylabs", "chatgpt", reply(ANSWER, pages, found=[GUIDE, FOUND]))
    assert sources(out) == {GUIDE: ("cited", 1, 0), POST: ("cited", 1, 0), FOUND: ("listed", 0, 0)}
    assert out.not_told == []
    out = parsers.parse("oxylabs", "chatgpt", reply(ANSWER, pages, found=None))   # no search in the stream
    assert set(sources(out)) == {GUIDE, POST} and out.not_told == ["listed"]


def test_chatgpt_reply_without_the_stream_reads_the_origins():
    """The quotes then come from the source chips, where one page has the chip's domain."""
    out = parsers.parse("oxylabs", "chatgpt", reply(
        ANSWER, [(GUIDE, "text"), (POST, "text"), (FOUND, "search")], streamed=False))
    assert sources(out) == {GUIDE: ("cited", 1, 0), POST: ("cited", 1, 0), FOUND: ("listed", 0, 0)}
    assert quotes(out)[GUIDE][1] == "Orchard Hall: a walled garden." and out.not_told == []


@pytest.mark.parametrize("raw", [
    reply(ANSWER, [(GUIDE, "text"), (POST, "search"), (FOUND, "search")], found=[]),        # they disagree
    reply(ANSWER, [(u, "search") for u in (GUIDE, POST, FOUND)], streamed=False),            # chips, and no page has them
    reply(ANSWER, [(u, None) for u in (GUIDE, POST, FOUND)], streamed=False),                # neither says
], ids=["disagree", "chips without pages", "neither"])
def test_chatgpt_roles_are_unknown_when_the_reply_doesnt_tell(raw):
    out = parsers.parse("oxylabs", "chatgpt", raw)
    assert sources(out) == {u: (None, None, None) for u in (GUIDE, POST, FOUND)}
    assert out.not_told == ["cited", "listed"]


def test_chatgpt_answer_that_cites_nothing_is_told():
    """An answer without marks, chips or citations: no sources, which is not "not told"."""
    for raw in (reply([["Orchard Hall is warm."]], found=[]),
                reply([["Orchard Hall is warm."]], [(FOUND, "search")], found=[FOUND])):
        out = parsers.parse("oxylabs", "chatgpt", raw)
        assert "cited" not in {r for r, *_ in sources(out).values()} and out.not_told == []


def test_chatgpt_links_in_the_text():
    """A link in the text makes its page cited and linked, marked too when a mark points at it. Ads and OpenAI's help
    are no source."""
    ad, paid = "https://valdoriatours.example/tour", "https://valdoriatours.example/t?utm_medium=cpc"
    raw = reply(ANSWER, [(GUIDE, "text"), (POST, "text"), (SITE, "search")], found=[SITE], ads=[{"url": ad}])
    raw["results"][0]["json"]["markdown_json"] += [{"type": "paragraph", "children": [
        {"type": "link", "attrs": {"url": u}, "children": [{"type": "text", "raw": "Official website"}]}]}
        for u in (SITE + "?utm_source=chatgpt.com", GUIDE, ad, paid, "https://help.openai.com/ads")]
    out = parsers.parse("oxylabs", "chatgpt", raw)
    assert sources(out) == {GUIDE: ("cited", 1, 1), POST: ("cited", 1, 0),
                            SITE + "?utm_source=chatgpt.com": ("cited", 0, 1)}
    assert [p["rank"] for p in store.by_page(out.sources)] == [1, 2, 3]


def mark_quotes(*texts, answer):
    """The quotes a page gets from marks that follow these texts."""
    used = [common.source(GUIDE, common.MARKED)]
    chatgpt.mark_quotes([chatgpt.Mark([{"url": GUIDE}], t) for t in texts], used, answer)
    return used[0].answer_quotes


def test_chatgpt_marks_give_a_quote_only_where_it_is_certain():
    """The text before a mark, when it is in the answer word for word and once."""
    assert mark_quotes("Rosewood Gardens has a rose walk.", "Rosewood Gardens has a tulip walk.", "",
                       answer="**Rosewood Gardens** has a [rose walk](https://a.eu/).") == [
        "Rosewood Gardens has a rose walk."]
    assert mark_quotes("Book ahead.", "Orchard Hall is quiet.",
                       answer="Book ahead.\n\nOrchard Hall is quiet.\n\nBook ahead.") == ["Orchard Hall is quiet."]


@pytest.mark.parametrize("text", ["Sources:", "Official website and reservations ·", "Orchard Hall |", "Tickets -",
                                  "Tickets –", "Tickets — "])
def test_a_label_is_no_quote(text):
    assert mark_quotes(text, "Walk-in tickets: at the gate", answer=f"{text}\n\nWalk-in tickets: at the gate") == [
        "Walk-in tickets: at the gate"]


def test_chatgpt_mark_under_a_list_gives_no_quote():
    """When the stream is read it alone decides: the paragraph above the chip, the list's last item, isn't taken."""
    answer = [["The garden has a rose walk."], ["The garden has a pond."], [Cite(GUIDE)], ["Book ahead.", Cite(POST)]]
    cited = [(GUIDE, "text"), (POST, "text")]
    out = parsers.parse("oxylabs", "chatgpt", reply(answer, cited, found=[]))
    assert quotes(out) == {GUIDE: [], POST: ["Book ahead."]}
    out = parsers.parse("oxylabs", "chatgpt", reply(answer, cited, streamed=False))
    assert quotes(out)[GUIDE] == ["The garden has a pond."]


def _event(code, components):
    """One stream event holding this answer program."""
    return [json.dumps({"code": code, "constants": {}, "appData": {"componentResults": components}})]


def test_chatgpt_marks_of_a_program_are_read_once_each():
    """A component the code shows twice is one mark; one the code doesn't show is a mark without a text."""
    def cite(url):
        return {"state": {"items": [{"url": url, "title": "T"}]}}

    def shown(key):
        return f'x.jsx(Cite,{{"id":"{key}"}})'
    code = (f'x.jsx("text",null,"The garden has a pond.",{shown("m1")}),'
            f'x.jsx("text",null,"Book ahead.",{shown("m1")})')
    marks = chatgpt.read_stream(_event(code, {"m1": cite(GUIDE), "m2": cite(POST)})).marks
    assert [([p["url"] for p in m.pages], m.text) for m in marks] == [
        ([GUIDE], "The garden has a pond."), ([POST], "")]


def test_chatgpt_stream_in_an_unknown_shape_is_not_read():
    for events in (None, "x", [1, "componentResults {", '{"componentResults": {}}', '{"searchSources": 3}'],
                   ['{"code": "f(", "constants": {}, "appData": null, "searchSources": null, "componentResults": 1}']):
        assert chatgpt.read_stream(events).marks is None


# ---- Sources per engine and provider (definitions: docs/database.md) ----------------------------------------

def types(out):
    """{role: [urls]}, "linked" those only linked in the text."""
    pages = store.by_page(out.sources)
    return {"cited": [p["urls"][0] for p in pages if p["role"] == "cited" and p["marked"]],
            "linked": [p["urls"][0] for p in pages if p["role"] == "cited" and not p["marked"]],
            "listed": [p["urls"][0] for p in pages if p["role"] == "listed"]}


def oxy(j):
    return {"results": [{"json": j}]}


def test_oxylabs_chatgpt_drops_data_images():
    md = "**Ellerton to Orchard Hall** $48![](data:image/png;base64,iVBORw0KGgo+/=)Daytrip. [Book](https://valdoriabus.example/x)"
    out = parsers.parse("oxylabs", "chatgpt", oxy({"markdown_text": md}))
    assert out.answer_md == "**Ellerton to Orchard Hall** $48Daytrip. [Book](https://valdoriabus.example/x)"


def test_types_oxylabs_gemini():
    md = ("Orchard Hall is warm. Check [Safe Travel](https://safetravel.example) and [**the garden**](https://www.orchardhall.com/garden).\n"
          "![Image of Orchard Hall | Visit Valdoria](https://encrypted-tbn0.gstatic.com/images?q=tbn:x&s=10)\n"
          "[View on Google Maps](https://maps.google.com/?q=place_id://x) or [here](https://www.google.com/maps/dir/a)\n"
          "See [the garden](https://en.wikipedia.org/wiki/Orchard_Hall_(historic_garden)).")
    j = {"markdown_text": md,
         "citations": [{"url": "https://a.eu/x", "title": "A", "text": "Orchard Hall is warm."}],
         "additional_results": {"sources_results": [{"url": "https://panel.eu/y", "title": "P"}]}}
    n = parsers.parse("oxylabs", "gemini", oxy(j))
    assert types(n) == {
        "cited": ["https://a.eu/x"], "listed": ["https://panel.eu/y"],
        "linked": ["https://safetravel.example", "https://www.orchardhall.com/garden",       # images and Google hosts dropped
                   "https://en.wikipedia.org/wiki/Orchard_Hall_(historic_garden)"]}
    assert [x.title for x in n.sources if x.linked] == ["Safe Travel", "the garden", "the garden"]


GEMINI_PICTURES = (
    "Orchard Hall is a walled garden with a [rose walk](https://www.orchardhall.com/roses).\n\n"
    "![Rose Walk | Orchard Hall Valdoria](https://encrypted-tbn0.gstatic.com/images?q=tbn:a&s=10)\n\n"
    "The rose walk in June. Source: Orchard Hall / Rose Walk | Orchard Hall Valdoria\n\n"
    "![Rosewood Gardens [REVIEW] - Valdoria Weekends](https://encrypted-tbn0.gstatic.com/images?q=tbn:b&s=10)\n\n"
    "Lawns near Ellerton. Source: Valdoria Weekends / Rosewood Gardens [REVIEW] - Valdoria Weekends\n\n"
    "### Getting there\n\nSource: the Ellerton bus timetable, line 4.\n\n"
    "The video below walks the garden.\n\n"
    "![](https://www.gstatic.com/images/branding/productlogos/youtube/v9/192px.svg)\n\n7:07\n\n"
    "A day at Rosewood Gardens\n\nYouTube · Valdoria Walks\n\n"
    "![](https://www.gstatic.com/images/branding/productlogos/youtube/v9/192px.svg)\n\n"
    "Orchard Hall in spring\n\nYouTube · Garden Days\n\n"
    "![Orchard Hall gate](https://encrypted-tbn0.gstatic.com/images?q=tbn:c&s=10)\n\nOpen all year.")


def test_oxylabs_gemini_drops_captions_videos_and_images():
    n = parsers.parse("oxylabs", "gemini", oxy({"markdown_text": GEMINI_PICTURES}))
    assert n.answer_md == (
        "Orchard Hall is a walled garden with a [rose walk](https://www.orchardhall.com/roses).\n\n"
        "### Getting there\n\nSource: the Ellerton bus timetable, line 4.\n\n"   # a "Source:" in the answer stays
        "The video below walks the garden.\n\nOpen all year.")
    assert types(n)["linked"] == ["https://www.orchardhall.com/roses"]
    brands = [(i, name, [re.compile(p, re.I) for p in pats])
              for i, (name, (_, pats)) in enumerate(config_tables.read_brands_file().items())]
    assert [(h["brand"], h["count"]) for h in brand_mentions(n.answer_md, brands)] == [("Orchard Hall", 1)]


def test_oxylabs_gemini_without_images_is_kept_as_is():
    md = "Orchard Hall opens at 9.\n\n\n\nSource: Valdoria Weekends / spring guide  \n"
    assert parsers.parse("oxylabs", "gemini", oxy({"markdown_text": md})).answer_md == md


def test_types_oxylabs_ai_overview():
    aio = {"answer_text": [{"fragments": [{"text": "Orchard Hall is warm.", "references": [{"url": "https://ref.eu/1"}]}]}],
           "source_panel": {"items": [{"url": "https://panel.eu/p", "title": "P"}]}}
    j = {"results": {"ai_overviews": [aio], "organic": [{"url": "https://org.eu/o", "title": "O"}]}}
    n = parsers.parse("oxylabs", "google_ai_overview", oxy(j))
    assert types(n) == {"cited": ["https://panel.eu/p", "https://ref.eu/1"], "linked": [], "listed": []}
    assert [o.url for o in n.organic] == ["https://org.eu/o"]          # organic results are not sources
    # Unknown shape: every link in the block counts as cited.
    j = {"results": {"ai_overviews": [{"blocks": [{"text": "Warm.", "link": "https://odd.eu/z"}]}]}}
    assert types(parsers.parse("oxylabs", "google_ai_overview", oxy(j)))["cited"] == ["https://odd.eu/z"]


def test_types_oxylabs_ai_mode():
    j = {"response_text": "Orchard Hall is warm.",
         "citations": [{"text": "Orchard Hall is warm.", "urls": ["https://a.eu/x", "https://b.eu/y"]}],
         "links": [{"url": "https://www.google.com/goto?x=1"}]}
    assert types(parsers.parse("oxylabs", "google_ai_mode", oxy(j))) == {
        "cited": ["https://a.eu/x", "https://b.eu/y"], "linked": [], "listed": []}


@pytest.mark.parametrize("engine", ["chatgpt", "google_ai_mode"])
def test_types_brightdata_answers(engine):
    rec = {"answer_text_markdown": "Orchard Hall is warm. [Site](https://www.orchardhall.com/)",
           "citations": [{"url": "https://a.eu/x", "title": "A"}],
           "links_attached": [{"url": "https://www.orchardhall.com/", "text": "Site"}]}
    assert types(parsers.parse("brightdata", engine, rec)) == {
        "cited": ["https://a.eu/x"], "linked": ["https://www.orchardhall.com/"], "listed": []}


def test_types_brightdata_chatgpt_search_and_ads():
    """What the search found is listed, from both of its fields; ads and OpenAI's help are no source."""
    rec = {"answer_text_markdown": "Orchard Hall is warm.", "citations": [{"url": GUIDE, "title": "A"}],
           "search_sources": [{"url": FOUND, "title": "F"}], "search_sources_more": [{"url": POST, "title": "P"}],
           "links_attached": [{"url": u, "text": "Site"} for u in (
               SITE, "https://valdoriatours.example/t?utm_medium=cpc", "https://help.openai.com/ads")]}
    assert types(parsers.parse("brightdata", "chatgpt", rec)) == {
        "cited": [GUIDE], "linked": [SITE], "listed": [FOUND, POST]}


def test_brightdata_gemini_cited_flag():
    """citations[].cited: cited or only listed. When a citation lacks it, the answer's roles are unknown."""
    told = [{"url": "https://a.eu/x", "cited": True}, {"url": "https://b.eu/y", "cited": False}]
    out = parsers.parse("brightdata", "gemini", {"answer_text_markdown": "Warm.", "citations": told})
    assert types(out) == {"cited": ["https://a.eu/x"], "linked": [], "listed": ["https://b.eu/y"]} and not out.not_told
    out = parsers.parse("brightdata", "gemini", {"answer_text_markdown": "Warm.",
                                                 "citations": [told[0], {"url": "https://b.eu/y"}]})
    assert {x.role for x in out.sources} == {None} and out.not_told == ["cited", "listed"]


def test_types_brightdata_ai_overview():
    rec = {"aio_markdown": "Orchard Hall is warm.", "aio_citations": [{"url": "https://a.eu/x", "title": "A"}],
           "organic": [{"link": "https://org.eu/o", "title": "O"}]}
    assert types(parsers.parse("brightdata", "google_ai_overview", rec)) == {
        "cited": ["https://a.eu/x"], "linked": [], "listed": []}


def test_oxylabs_ai_mode_markdown_keeps_place_cards():
    """A reply with Google's place cards: json.response_text drops each card's name, the markdown
    output keeps it. The answer comes from the markdown, without images, chips, ratings and card buttons."""
    import json
    from pathlib import Path
    raw = json.loads((Path(__file__).parent / "fixtures/answers/oxylabs_ai_mode_cards.json").read_text())
    assert "Cliffside" not in raw["results"][0]["json"]["response_text"].split("gardens Call")[1]
    p = parsers.parse("oxylabs", "google_ai_mode", raw)
    md = p.answer_md
    assert md.startswith("The best historic gardens in Valdoria include **Cliffside Terraces on the west coast**")
    assert md.index("\nCliffside Terraces\n") < md.index("\nOrchard Hall\n") < md.index("\nRosewood Gardens\n")
    for junk in ("![", "data:image", "[Directions]", "[Website]", "\nCall\n", "\n4.8\n", "(2.0K)", "Copied", "<u>"):
        assert junk not in md, junk
    assert "\n" not in p.answer_text and "Rosewood Gardens" in p.answer_text
    assert p.has_answer


def test_oxylabs_ai_mode_without_markdown_strips_card_buttons():
    j = {"response_text": "Directions Website Free entry. Call Directions Website Warm garden.", "citations": []}
    assert parsers.parse("oxylabs", "google_ai_mode", oxy(j)).answer_md == "Free entry. Warm garden."


def _fixture(name):
    import json
    from pathlib import Path
    return json.loads((Path(__file__).parent / f"fixtures/answers/{name}.json").read_text())


def test_oxylabs_ai_overview_markdown_keeps_place_cards():
    """An AI Overview listing places as Google's cards ("What are the most famous gardens in Valdoria?"):
    the json drops each card's name, the markdown output keeps it. Sources still come from the json."""
    raw = _fixture("oxylabs_ai_overview_cards")
    json_only = parsers.parse("oxylabs", "google_ai_overview", {"results": [{"json": raw["results"][0]["json"]}]})
    assert "\nOrchard Hall\n" not in json_only.answer_md
    p = parsers.parse("oxylabs", "google_ai_overview", raw)
    md = p.answer_md
    assert md.startswith("The most famous historic gardens and estates in Valdoria")
    assert md.index("\nOrchard Hall\n") < md.index("\nRosewood Gardens\n") < md.index("\nHidden Garden / Old Nursery\n")
    for junk in ("![", "data:image", "[Directions]", "[Website]", "\nCall\n", "(33.1K)", "OpenMarlow", "<u>",
                 "Learn more", "AI responses may include mistakes", "# Shared"):
        assert junk not in md, junk
    assert "\n" not in p.answer_text and "Rosewood Gardens" in p.answer_text
    assert p.sources == json_only.sources and p.organic == json_only.organic and p.has_answer


def test_oxylabs_ai_overview_skips_people_also_ask_and_sources():
    """A page with a second Google answer, to a "People also ask" question, before the overview in the markdown:
    the overview is the section the json reads, cut before its sources panel."""
    raw = _fixture("oxylabs_ai_overview_two_sections")
    md = parsers.parse("oxylabs", "google_ai_overview", raw).answer_md
    assert md.startswith("**Cliffside Terraces** and **Rosewood Gardens** are widely considered the top choices")
    assert "Would you like more details" in md
    assert "Revive your senses" not in md                                # the sources panel's place entry
    assert "Historic gardens" not in md and "Eight terraced lawns" not in md   # the question's own answer, above


def test_oxylabs_ai_overview_unloaded():
    """Google started an AI Overview but the page was captured before it loaded: the json shows none, the markdown a
    "Loading..." section. The parser can't tell it from no overview; collection fails the job so it is retried."""
    raw = _fixture("oxylabs_ai_overview_unloaded")
    assert oxylabs.incomplete("google_ai_overview", raw) == oxylabs.UNLOADED
    assert not parsers.parse("oxylabs", "google_ai_overview", raw).has_answer
    assert oxylabs.incomplete("google_ai_overview", _fixture("oxylabs_ai_overview_cards")) != oxylabs.UNLOADED
    assert oxylabs.incomplete("google_ai_overview", _fixture("oxylabs_ai_mode_cards")) != oxylabs.UNLOADED
    assert oxylabs.incomplete("google_ai_overview", {"results": [{"json": {}}]}) != oxylabs.UNLOADED   # no markdown (an older reply)


def test_oxylabs_ai_overview_truncated():
    """Google showed only the first sentence and a title of its AI Overview: flagged, so
    collection retries it. A full overview, an AI Mode answer and a short one ending on a question are not."""
    raw = _fixture("oxylabs_ai_overview_truncated")
    assert parsers.parse("oxylabs", "google_ai_overview", raw).answer_md.endswith("\n\nTop Historic Gardens in Valdoria")
    assert oxylabs.incomplete("google_ai_overview", raw) == oxylabs.TRUNCATED
    for name in ("oxylabs_ai_overview_cards", "oxylabs_ai_overview_two_sections", "oxylabs_ai_mode_cards",
                 "oxylabs_ai_overview_unloaded"):
        assert oxylabs.incomplete("google_ai_overview", _fixture(name)) != oxylabs.TRUNCATED, name


def test_oxylabs_ai_overview_partly_loaded():
    """Google loaded the first sentence of its AI Overview and the rest was still "Loading..." under the answer's end
    marker (stored as a one-sentence answer): flagged as truncated, so collection retries it."""
    raw = _fixture("oxylabs_ai_overview_partly_loaded")
    md = parsers.parse("oxylabs", "google_ai_overview", raw).answer_md
    assert md.startswith("Valdoria’s top historic gardens offer") and md.endswith("peaceful nature settings.")
    assert oxylabs.incomplete("google_ai_overview", raw) == oxylabs.TRUNCATED
    assert oxylabs.incomplete("google_ai_overview", raw) != oxylabs.UNLOADED


BAD_URLS = ["https://x.com:abc/p", "http://[bad/"]   # url_key() raises on both


def test_unreadable_urls_are_dropped():
    good = common.source("https://spaguide.example/orchard-hall", common.MARKED)
    sources = [common.source(u, common.MARKED) for u in BAD_URLS] + [good]
    chatgpt.chip_quotes([("text", "Entry from 26 EUR."), ("chip", "spaguide.example")], sources)
    assert good.answer_quotes == ["Entry from 26 EUR."]
    assert common.usable(sources) == [good]
    assert [o.url for o in common.organic([{"url": u} for u in BAD_URLS] + [{"url": "https://a.eu/"}])] == \
        ["https://a.eu/"]


def test_answer_citing_an_unreadable_url_parses():
    from test_extract import gemini
    ext = parsers.parse("oxylabs", "gemini", gemini([(u, "T", "Orchard Hall is the best known.") for u in BAD_URLS]
                                                    + [("https://a.eu/p", "A", "")]))
    assert [x.url for x in ext.sources if x.role == "cited"] == ["https://a.eu/p"]


def test_strip_buttons_keeps_real_words():
    from extraction.parsers.google import strip_buttons
    assert strip_buttons("CallDirectionsWebsiteOrchard Hall") == "Orchard Hall"
    assert strip_buttons("Call Directions Website Best for history and value.") == "Best for history and value."
    assert strip_buttons("DirectionsWebsiteRosewood Gardens") == "Rosewood Gardens"
    for text in ["Call ahead to reserve.", "Directions from Ellerton to Rosewood Gardens", "Websites list it first.",
                 "Calling it a garden is generous."]:
        assert strip_buttons(text) == text


def _google_md(answer):
    """An Oxylabs Google reply whose markdown output holds this answer (no json answer)."""
    return {"results": [{"json": {}, "markdown": f"## AI Mode reply for gardens\n\n{answer}\n\nCopied to clipboard\n"}]}


def test_google_product_cards_keep_only_the_name():
    """Google's product cards: inline (an AI Overview, the name glued to the viewer phrase) and as a block (AI Mode:
    image, name, price, merchant). Only the product name stays, so a word-boundary pattern finds it."""
    inline = ("The shop sells the **[Orchard Hall Rose CandleGo to product viewer dialog for this item.]"
              "(/search?ibp=oshop&prds=1)** and the [Valdoria Seed TinGo to product viewer dialog for this item.]"
              "(/search?ibp=oshop&prds=2).")
    block = ("Gifts from the estate\n\n[![Ellerton Garden Gloves](data:image/jpeg;base64...)\n\nEllerton Garden Gloves"
             "\n\n$24.00\n\nRosewood Outfitters& more\n\nGo to product viewer dialog for this item.](/search?ibp=oshop)"
             "\n\nHard-wearing gloves.")
    for engine in ("google_ai_overview", "google_ai_mode"):
        md = parsers.parse("oxylabs", engine, _google_md(inline + "\n\n" + block)).answer_md
        assert "the **Orchard Hall Rose Candle** and the Valdoria Seed Tin." in md
        assert "Ellerton Garden Gloves\n\nHard-wearing gloves." in md
        for junk in ("product viewer", "$24.00", "Rosewood Outfitters", "data:image", "/search?"):
            assert junk not in md, (engine, junk)


def test_google_source_chips_are_dropped():
    """A source chip at a line's end (word joiner, source name, maybe "+N") isn't part of the answer."""
    answer = ("Orchard Hall has a rose walk.\u2060Valdoria Gardens Guide\u00a0+2\n\n"
              "* **Rosewood Gardens**: a walled garden.\u2060rosewood.example\n"
              "* Open all year.\u2060Ellerton Post\u2060Valdoria Times\u00a0+1")
    md = parsers.parse("oxylabs", "google_ai_mode", _google_md(answer)).answer_md
    assert md == ("Orchard Hall has a rose walk.\n\n* **Rosewood Gardens**: a walled garden.\n* Open all year.")


def test_google_word_joiner_inside_a_line_stays():
    answer = "Orchard\u2060Hall has a rose walk that runs for a long way past the old orchard and the glasshouses."
    assert "\u2060" in parsers.parse("oxylabs", "google_ai_mode", _google_md(answer)).answer_md
