"""Source parsing (extraction/parsers/) and merging per page (extraction/store.py). Run with:
DATABASE_URL= .venv/bin/pytest"""
import re

import pytest

import config
from common.brands import brand_mentions
from extraction import parsers, store
from extraction.parsers import brightdata, common, oxylabs


def test_by_page_merges_variants():
    pages = store.by_page([
        common.source("https://www.a.eu/p?utm_source=chatgpt.com#:~:text=one", "A", answer_quote="First."),
        common.source("https://b.eu/q", "B"),
        common.source("https://a.eu/p/#:~:text=two", "", "Site A", answer_quote="Second."),
        common.source("https://a.eu/p#:~:text=one", answer_quote="First."),
    ])
    assert [p["url_key"] for p in pages] == ["https://a.eu/p", "https://b.eu/q"]
    a = pages[0]
    assert a["urls"] == ["https://www.a.eu/p?utm_source=chatgpt.com#:~:text=one", "https://a.eu/p/#:~:text=two",
                         "https://a.eu/p#:~:text=one"]
    assert (a["title"], a["source_name"]) == ("A", "Site A")
    assert a["page_quotes"] == ["one", "two"]
    assert a["answer_quotes"] == ["First.", "Second."]


def test_chip_quotes_only_when_unambiguous():
    sources = [common.source("https://spaguide.example/orchard-hall"),
               common.source("https://guidetovaldoria.example/a"), common.source("https://guidetovaldoria.example/b")]
    blocks = [("text", "Entry from 26 EUR."), ("chip", "spaguide.example"), ("text", "spaguide.example"), ("text", "+1"),
              ("text", "Rosewood Gardens is 15 minutes away."), ("chip", "guidetovaldoria.example"), ("text", "Guide to Valdoria")]
    common.chip_quotes(blocks, sources)
    assert sources[0]["answer_quotes"] == ["Entry from 26 EUR."]
    assert sources[1]["answer_quotes"] == sources[2]["answer_quotes"] == []   # two pages on that domain


def test_bright_data_chip_blocks():
    md = ("Eight terraces on a **cliff** top.\n\n"
          "![](https://www.google.com/s2/favicons?domain=https://www.visitvaldoria.com&sz=32) \n\n"
          "Visit Valdoria\n\n+1\n\n[Official website](https://cliffside.com/)")
    assert brightdata._bd_blocks(md) == [("text", "Eight terraces on a cliff top."), ("chip", "visitvaldoria.com"),
                                      ("text", "Visit Valdoria"), ("text", "+1"), ("text", "Official website")]


def test_oxylabs_chatgpt_links_and_sources():
    j = {"citations": [{"url": "https://guidetovaldoria.example/x?utm_source=chatgpt.com", "title": "X", "text": "Guide to Valdoria"}],
         "links": [{"url": "https://guidetovaldoria.example/x?utm_source=chatgpt.com", "text": "X"},
                   {"url": "https://reddit.com/r/a", "text": "A thread"},
                   {"url": "https://www.rosewoodgardens.com/?utm_source=chatgpt.com", "text": "Official website"}],
         "ads": [{"url": "https://valdoriatours.example/tour?utm_medium=cpc"}],
         "markdown_json": [
             {"type": "paragraph", "children": [{"type": "text", "raw": "Rosewood Gardens has an rose walk."}]},
             {"type": "paragraph", "children": [{"type": "image", "attrs": {
                 "url": "https://www.google.com/s2/favicons?domain=https://guidetovaldoria.example&sz=32"}}]},
             {"type": "paragraph", "children": [{"type": "text", "raw": "Guide to Valdoria"}]},
             {"type": "paragraph", "children": [{"type": "link", "attrs": {"url": "https://www.rosewoodgardens.com/?utm_source=chatgpt.com"},
                                                 "children": [{"type": "text", "raw": "Official website"}]}]},
             {"type": "paragraph", "children": [{"type": "link", "attrs": {"url": "https://valdoriatours.example/tour?utm_medium=cpc"},
                                                 "children": [{"type": "text", "raw": "Ad"}]}]},
             {"type": "paragraph", "children": [{"type": "link", "attrs": {"url": "https://help.openai.com/ads"},
                                                 "children": [{"type": "text", "raw": "Learn more"}]}]}]}
    cits, links = oxylabs._chatgpt_oxylabs(j)
    assert [c["url"] for c in cits] == ["https://guidetovaldoria.example/x?utm_source=chatgpt.com", "https://reddit.com/r/a"]
    assert cits[0]["source_name"] == "Guide to Valdoria"
    assert cits[0]["answer_quotes"] == ["Rosewood Gardens has an rose walk."]
    assert [(l["url"], l["title"]) for l in links] == [("https://www.rosewoodgardens.com/?utm_source=chatgpt.com", "Official website")]


# ---- Source types per engine and provider (definitions: docs/database.md) ---------------------------

def types(n):
    """normalise() output as {source type: [urls]}."""
    return {t: [x["url"] for x in n[t]] for t in common.SOURCE_TYPES}


def oxy(j):
    return {"results": [{"json": j}]}


def test_types_oxylabs_chatgpt():
    j = {"markdown_text": "Rosewood Gardens. [Official website](https://www.rosewoodgardens.com/)",
         "citations": [{"url": "https://guidetovaldoria.example/x", "title": "X", "text": "Guide to Valdoria"}],
         "links": [{"url": "https://guidetovaldoria.example/x", "text": "X"}, {"url": "https://reddit.com/r/a", "text": "A"}],
         "markdown_json": [{"type": "paragraph", "children": [
             {"type": "link", "attrs": {"url": "https://www.rosewoodgardens.com/"}, "children": [{"type": "text", "raw": "Official website"}]},
             {"type": "link", "attrs": {"url": "https://valdoriatours.example/t?utm_medium=cpc"}, "children": [{"type": "text", "raw": "Ad"}]}]}]}
    assert types(parsers.parse("oxylabs", "chatgpt", oxy(j))) == {
        "cited": ["https://guidetovaldoria.example/x", "https://reddit.com/r/a"],   # links[] entries not inline are sources
        "inline": ["https://www.rosewoodgardens.com/"], "listed": []}                 # ads dropped


def test_oxylabs_chatgpt_drops_data_images():
    md = "**Ellerton to Orchard Hall** $48![](data:image/png;base64,iVBORw0KGgo+/=)Daytrip. [Book](https://valdoriabus.example/x)"
    out = parsers.parse("oxylabs", "chatgpt", oxy({"markdown_text": md}))
    assert out["answer_md"] == "**Ellerton to Orchard Hall** $48Daytrip. [Book](https://valdoriabus.example/x)"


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
        "inline": ["https://safetravel.example", "https://www.orchardhall.com/garden",       # images and Google hosts dropped
                   "https://en.wikipedia.org/wiki/Orchard_Hall_(historic_garden)"]}
    assert [x["title"] for x in n["inline"]] == ["Safe Travel", "the garden", "the garden"]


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
    assert n["answer_md"] == (
        "Orchard Hall is a walled garden with a [rose walk](https://www.orchardhall.com/roses).\n\n"
        "### Getting there\n\nSource: the Ellerton bus timetable, line 4.\n\n"   # a "Source:" in the answer stays
        "The video below walks the garden.\n\nOpen all year.")
    assert types(n)["inline"] == ["https://www.orchardhall.com/roses"]
    brands = [(i, name, [re.compile(p, re.I) for p in pats]) for i, (name, (_, pats)) in enumerate(config.BRANDS.items())]
    assert [(h["brand"], h["count"]) for h in brand_mentions(n["answer_md"], brands)] == [("Orchard Hall", 1)]


def test_oxylabs_gemini_without_images_is_kept_as_is():
    md = "Orchard Hall opens at 9.\n\n\n\nSource: Valdoria Weekends / spring guide  \n"
    assert parsers.parse("oxylabs", "gemini", oxy({"markdown_text": md}))["answer_md"] == md


def test_types_oxylabs_ai_overview():
    aio = {"answer_text": [{"fragments": [{"text": "Orchard Hall is warm.", "references": [{"url": "https://ref.eu/1"}]}]}],
           "source_panel": {"items": [{"url": "https://panel.eu/p", "title": "P"}]}}
    j = {"results": {"ai_overviews": [aio], "organic": [{"url": "https://org.eu/o", "title": "O"}]}}
    n = parsers.parse("oxylabs", "google_ai_overview", oxy(j))
    assert types(n) == {"cited": ["https://panel.eu/p", "https://ref.eu/1"], "inline": [], "listed": []}
    assert [o["url"] for o in n["organic"]] == ["https://org.eu/o"]          # organic results are not sources
    # Unknown shape: every link in the block counts as cited.
    j = {"results": {"ai_overviews": [{"blocks": [{"text": "Warm.", "link": "https://odd.eu/z"}]}]}}
    assert types(parsers.parse("oxylabs", "google_ai_overview", oxy(j)))["cited"] == ["https://odd.eu/z"]


def test_types_oxylabs_ai_mode():
    j = {"response_text": "Orchard Hall is warm.",
         "citations": [{"text": "Orchard Hall is warm.", "urls": ["https://a.eu/x", "https://b.eu/y"]}],
         "links": [{"url": "https://www.google.com/goto?x=1"}]}
    assert types(parsers.parse("oxylabs", "google_ai_mode", oxy(j))) == {
        "cited": ["https://a.eu/x", "https://b.eu/y"], "inline": [], "listed": []}


@pytest.mark.parametrize("engine", ["chatgpt", "gemini", "google_ai_mode"])
def test_types_brightdata_answers(engine):
    rec = {"answer_text_markdown": "Orchard Hall is warm. [Site](https://www.orchardhall.com/)",
           "citations": [{"url": "https://a.eu/x", "title": "A"}],
           "links_attached": [{"url": "https://www.orchardhall.com/", "text": "Site"}]}
    assert types(parsers.parse("brightdata", engine, rec)) == {
        "cited": ["https://a.eu/x"], "inline": ["https://www.orchardhall.com/"], "listed": []}


def test_types_brightdata_ai_overview():
    rec = {"aio_markdown": "Orchard Hall is warm.", "aio_citations": [{"url": "https://a.eu/x", "title": "A"}],
           "organic": [{"link": "https://org.eu/o", "title": "O"}]}
    assert types(parsers.parse("brightdata", "google_ai_overview", rec)) == {
        "cited": ["https://a.eu/x"], "inline": [], "listed": []}


def test_oxylabs_ai_mode_markdown_keeps_place_cards():
    """A reply with Google's place cards: json.response_text drops each card's name, the markdown
    output keeps it. The answer comes from the markdown, without images, chips, ratings and card buttons."""
    import json
    from pathlib import Path
    raw = json.loads((Path(__file__).parent / "fixtures/answers/oxylabs_ai_mode_cards.json").read_text())
    assert "Cliffside" not in raw["results"][0]["json"]["response_text"].split("gardens Call")[1]
    p = parsers.parse("oxylabs", "google_ai_mode", raw)
    md = p["answer_md"]
    assert md.startswith("The best historic gardens in Valdoria include **Cliffside Terraces on the west coast**")
    assert md.index("\nCliffside Terraces\n") < md.index("\nOrchard Hall\n") < md.index("\nRosewood Gardens\n")
    for junk in ("![", "data:image", "[Directions]", "[Website]", "\nCall\n", "\n4.8\n", "(2.0K)", "Copied", "<u>"):
        assert junk not in md, junk
    assert "\n" not in p["answer_text"] and "Rosewood Gardens" in p["answer_text"]
    assert p["has_answer"]


def test_oxylabs_ai_mode_without_markdown_strips_card_buttons():
    j = {"response_text": "Directions Website Free entry. Call Directions Website Warm garden.", "citations": []}
    assert parsers.parse("oxylabs", "google_ai_mode", oxy(j))["answer_md"] == "Free entry. Warm garden."


def _fixture(name):
    import json
    from pathlib import Path
    return json.loads((Path(__file__).parent / f"fixtures/answers/{name}.json").read_text())


def test_oxylabs_ai_overview_markdown_keeps_place_cards():
    """An AI Overview listing places as Google's cards ("What are the most famous gardens in Valdoria?"):
    the json drops each card's name, the markdown output keeps it. Sources still come from the json."""
    raw = _fixture("oxylabs_ai_overview_cards")
    json_only = parsers.parse("oxylabs", "google_ai_overview", {"results": [{"json": raw["results"][0]["json"]}]})
    assert "\nOrchard Hall\n" not in json_only["answer_md"]
    p = parsers.parse("oxylabs", "google_ai_overview", raw)
    md = p["answer_md"]
    assert md.startswith("The most famous historic gardens and estates in Valdoria")
    assert md.index("\nOrchard Hall\n") < md.index("\nRosewood Gardens\n") < md.index("\nHidden Garden / Old Nursery\n")
    for junk in ("![", "data:image", "[Directions]", "[Website]", "\nCall\n", "(33.1K)", "OpenMarlow", "<u>",
                 "Learn more", "AI responses may include mistakes", "# Shared"):
        assert junk not in md, junk
    assert "\n" not in p["answer_text"] and "Rosewood Gardens" in p["answer_text"]
    assert p["cited"] == json_only["cited"] and p["organic"] == json_only["organic"] and p["has_answer"]


def test_oxylabs_ai_overview_skips_people_also_ask_and_sources():
    """A page with a second Google answer, to a "People also ask" question, before the overview in the markdown:
    the overview is the section the json reads, cut before its sources panel."""
    raw = _fixture("oxylabs_ai_overview_two_sections")
    md = parsers.parse("oxylabs", "google_ai_overview", raw)["answer_md"]
    assert md.startswith("**Cliffside Terraces** and **Rosewood Gardens** are widely considered the top choices")
    assert "Would you like more details" in md
    assert "Revive your senses" not in md                                # the sources panel's place entry
    assert "Historic gardens" not in md and "Eight terraced lawns" not in md   # the question's own answer, above


def test_oxylabs_ai_overview_unloaded():
    """Google started an AI Overview but the page was captured before it loaded: the json shows none, the markdown a
    "Loading..." section. The parser can't tell it from no overview; collection fails the job so it is retried."""
    from extraction.parsers import oxylabs
    raw = _fixture("oxylabs_ai_overview_unloaded")
    assert oxylabs.google_md_unloaded(raw)
    assert not parsers.parse("oxylabs", "google_ai_overview", raw)["has_answer"]
    assert not oxylabs.google_md_unloaded(_fixture("oxylabs_ai_overview_cards"))
    assert not oxylabs.google_md_unloaded(_fixture("oxylabs_ai_mode_cards"))
    assert not oxylabs.google_md_unloaded({"results": [{"json": {}}]})   # no markdown (an older reply)


def test_oxylabs_ai_overview_truncated():
    """Google showed only the first sentence and a title of its AI Overview: flagged, so
    collection retries it. A full overview, an AI Mode answer and a short one ending on a question are not."""
    from extraction.parsers import oxylabs
    raw = _fixture("oxylabs_ai_overview_truncated")
    assert parsers.parse("oxylabs", "google_ai_overview", raw)["answer_md"].endswith("\n\nTop Historic Gardens in Valdoria")
    assert oxylabs.google_md_truncated(raw)
    for name in ("oxylabs_ai_overview_cards", "oxylabs_ai_overview_two_sections", "oxylabs_ai_mode_cards",
                 "oxylabs_ai_overview_unloaded"):
        assert not oxylabs.google_md_truncated(_fixture(name)), name


def test_oxylabs_ai_overview_partly_loaded():
    """Google loaded the first sentence of its AI Overview and the rest was still "Loading..." under the answer's end
    marker (stored as a one-sentence answer): flagged as truncated, so collection retries it."""
    from extraction.parsers import oxylabs
    raw = _fixture("oxylabs_ai_overview_partly_loaded")
    md = parsers.parse("oxylabs", "google_ai_overview", raw)["answer_md"]
    assert md.startswith("Valdoria’s top historic gardens offer") and md.endswith("peaceful nature settings.")
    assert oxylabs.google_md_truncated(raw)
    assert not oxylabs.google_md_unloaded(raw)


BAD_URLS = ["https://x.com:abc/p", "http://[bad/"]   # url_key() raises on both


def test_unreadable_urls_are_dropped():
    good = common.source("https://spaguide.example/orchard-hall")
    sources = [common.source(u) for u in BAD_URLS] + [good]
    common.chip_quotes([("text", "Entry from 26 EUR."), ("chip", "spaguide.example")], sources)
    assert good["answer_quotes"] == ["Entry from 26 EUR."]
    assert common.usable(sources) == [good]
    assert [o["url"] for o in common.dedupe([{"url": u} for u in BAD_URLS] + [{"url": "https://a.eu/"}])] == \
        ["https://a.eu/"]


def test_answer_citing_an_unreadable_url_parses():
    from test_extract import gemini
    ext = parsers.parse("oxylabs", "gemini", gemini([(u, "T", "Orchard Hall is the best known.") for u in BAD_URLS]
                                                    + [("https://a.eu/p", "A", "")]))
    assert [x["url"] for x in ext["cited"]] == ["https://a.eu/p"]


def test_strip_buttons_keeps_real_words():
    from extraction.parsers.common import strip_buttons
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
        md = parsers.parse("oxylabs", engine, _google_md(inline + "\n\n" + block))["answer_md"]
        assert "the **Orchard Hall Rose Candle** and the Valdoria Seed Tin." in md
        assert "Ellerton Garden Gloves\n\nHard-wearing gloves." in md
        for junk in ("product viewer", "$24.00", "Rosewood Outfitters", "data:image", "/search?"):
            assert junk not in md, (engine, junk)


def test_google_source_chips_are_dropped():
    """A source chip at a line's end (word joiner, source name, maybe "+N") isn't part of the answer."""
    answer = ("Orchard Hall has a rose walk.\u2060Valdoria Gardens Guide\u00a0+2\n\n"
              "* **Rosewood Gardens**: a walled garden.\u2060rosewood.example\n"
              "* Open all year.\u2060Ellerton Post\u2060Valdoria Times\u00a0+1")
    md = parsers.parse("oxylabs", "google_ai_mode", _google_md(answer))["answer_md"]
    assert md == ("Orchard Hall has a rose walk.\n\n* **Rosewood Gardens**: a walled garden.\n* Open all year.")


def test_google_word_joiner_inside_a_line_stays():
    answer = "Orchard\u2060Hall has a rose walk that runs for a long way past the old orchard and the glasshouses."
    assert "\u2060" in parsers.parse("oxylabs", "google_ai_mode", _google_md(answer))["answer_md"]
