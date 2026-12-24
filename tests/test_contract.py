"""What every parser guarantees (extraction/parsers/__init__.py, extraction/model.py), over one hand-written reply per
provider and engine and the stored fixtures. A new provider or engine adds its reply here."""
import json
from dataclasses import fields
from datetime import date
from pathlib import Path

import pytest

import config
import connectors
from card_replies import AI_MODE, CHATGPT, OVERVIEW
from chatgpt_reply import Cite, reply
from common.urls import url_key
from extraction import model, parsers, store

FIXTURES = Path(__file__).parent / "fixtures" / "answers"
A, B = "https://guidetovaldoria.example/x", "https://ellertonpost.example/spring"
C = "https://travelblog.example/gardens"
ORGANIC = "https://organic.example/gardens"
TEXT = "Orchard Hall is warm. [Site](https://www.orchardhall.com/)"


def oxy(j):
    return {"results": [{"json": j}]}


def stored(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


BRIGHT = {"answer_text_markdown": TEXT, "links_attached": [{"url": "https://www.orchardhall.com/", "text": "Site"}]}
REPLIES = [
    ("oxylabs", "chatgpt", reply([["Orchard Hall is warm.", Cite(A, B)]],
                                 [(A, "text"), (B, "text"), (C, "search"), (C, "images")], found=[A, C])),
    ("oxylabs", "chatgpt", reply([["Orchard Hall is warm.", Cite(A)]], [(B, "text"), (C, "search")])),   # disagrees
    ("oxylabs", "chatgpt", reply([["Orchard Hall is warm.", Cite(A)]], [(A, "text"), (C, "offers")],
                                 ads=[{"url": "https://ad.example/"}])),
    ("oxylabs", "gemini", oxy({"markdown_text": TEXT, "citations": [{"url": A, "text": "Orchard Hall is warm."}],
                               "additional_results": {"sources_results": [{"url": A}, {"url": C}]}})),
    ("oxylabs", "google_ai_overview", oxy({"results": {
        "ai_overviews": [{"answer_text": [{"fragments": [{"text": "Warm.", "references": [{"url": A}, {"url": A}]}]}]}],
        "organic": [{"url": ORGANIC, "title": "O"}]}})),
    ("oxylabs", "google_ai_mode", oxy({"response_text": "Orchard Hall is warm.",
                                       "citations": [{"text": "Orchard Hall is warm.", "urls": [A, B]}]})),
    ("oxylabs", "chatgpt", CHATGPT), ("oxylabs", "google_ai_mode", AI_MODE),
    ("oxylabs", "google_ai_overview", OVERVIEW),
    ("oxylabs", "google_ai_overview", stored("oxylabs_ai_overview_cards")),
    ("oxylabs", "google_ai_overview", stored("oxylabs_ai_overview_two_sections")),
    ("oxylabs", "google_ai_mode", stored("oxylabs_ai_mode_cards")),
    ("brightdata", "chatgpt", {**BRIGHT, "citations": [{"url": A}], "search_sources": [{"url": A}, {"url": C}]}),
    ("brightdata", "chatgpt", {**BRIGHT, "citations": [{"url": A}]}),            # no search_sources: listed not told
    ("brightdata", "gemini", {**BRIGHT, "citations": [{"url": A, "cited": True}, {"url": C, "cited": False}]}),
    ("brightdata", "gemini", {**BRIGHT, "citations": [{"url": A}]}),             # no `cited`: roles not told
    ("brightdata", "google_ai_overview", {"aio_markdown": "Warm.", "aio_citations": [{"url": A}],
                                          "organic": [{"link": ORGANIC, "title": "O"}]}),
    ("brightdata", "google_ai_mode", {**BRIGHT, "citations": [{"url": A}]}),
]
EMPTY = [(p, e, {} if p == "brightdata" else oxy({})) for p, mod in parsers.PARSERS.items() for e in mod.VERSION]
CARDS = {"products": model.Product, "ads": model.Ad, "places": model.Place, "search_queries": str}
every_reply = pytest.mark.parametrize("provider,engine,raw", REPLIES + EMPTY)


def returned(out):
    """The model.OBJECTS an Answer holds."""
    return {x.role for x in out.sources if x.role} | {o for o in ("organic", *CARDS) if getattr(out, o)}


def test_every_provider_and_engine_is_read_here():
    pairs = {(p, e) for p in config.PROVIDERS for e in connectors.PROVIDERS[p].ENGINES}
    assert {(p, e) for p, e, _ in REPLIES} == pairs == {(p, e) for p, m in parsers.PARSERS.items() for e in m.VERSION}


@every_reply
def test_a_parser_returns_typed_objects(provider, engine, raw):
    out = parsers.parse(provider, engine, raw)
    assert type(out) is model.Answer and isinstance(out.answer_md, str) and isinstance(out.answer_text, str)
    assert out.model is None or isinstance(out.model, str)
    assert all(type(x) is model.Source for x in out.sources) and all(type(x) is model.Organic for x in out.organic)
    for name, kind in CARDS.items():
        assert all(type(x) is kind for x in getattr(out, name))
    offers = [o for p in out.products for o in p.offers]
    for x in [*out.sources, *out.organic, *out.products, *offers, *out.ads, *out.places]:
        for f in fields(x):
            if f.type in (str, str | None, bool | None, int | None, float | None):
                assert isinstance(getattr(x, f.name), f.type), (f.name, x)
    assert set(out.not_told) <= set(model.OBJECTS)
    if (provider, engine, raw) in EMPTY:
        assert not out.has_answer and not returned(out)


@every_reply
def test_a_card_says_what_it_is(provider, engine, raw):
    out = parsers.parse(provider, engine, raw)
    assert all(x.placement in (model.ANSWER, model.RESULTS_PAGE) for x in [*out.products, *out.ads, *out.places])
    assert all(x.name for x in [*out.products, *out.places]) and all(a.title or a.advertiser for a in out.ads)
    assert all(o.merchant or o.price is not None for p in out.products for o in p.offers)
    for x in [*(o for p in out.products for o in p.offers), *out.ads]:   # an amount is one, or not there
        assert all(n is None or n >= 0 for n in (x.price, x.price_before))
    assert "" not in [v for x in [*out.products, *out.ads, *out.places] for v in vars(x).values()]


@every_reply
def test_a_source_has_a_role_that_fits_its_use(provider, engine, raw):
    out = parsers.parse(provider, engine, raw)
    for x in out.sources:
        if x.role == "cited":
            assert x.marked or x.linked or (x.marked, x.linked) == (None, None)
        elif x.role == "listed":
            assert (x.marked, x.linked) == (False, False)
        else:
            assert (x.role, x.marked, x.linked) == (None, None, None)
    assert (any(x.role is None for x in out.sources)) <= ("cited" in out.not_told)   # an unknown role is told as such
    assert not {x.role for x in out.sources} & set(out.not_told)   # nothing both returned and not told
    assert "https://ad.example/" not in {x.url for x in out.sources}


@every_reply
def test_an_answers_page_is_stored_once_and_ranked_within_its_role(provider, engine, raw):
    pages = store.by_page(parsers.parse(provider, engine, raw).sources)
    assert len({p["url_key"] for p in pages}) == len(pages)
    assert all(p["url_key"] == url_key(u) for p in pages for u in p["urls"])
    for role in ("cited", "listed", None):
        ranks = [p["rank"] for p in pages if p["role"] == role]
        assert ranks == list(range(1, len(ranks) + 1))


@every_reply
def test_a_parser_declares_what_it_returns(provider, engine, raw):
    out, covers = parsers.parse(provider, engine, raw), parsers.PARSERS[provider].COVERS[engine]
    assert returned(out) | set(out.not_told) <= set(covers)


def test_what_is_declared_is_known_and_seen():
    for provider, module in parsers.PARSERS.items():
        assert set(module.COVERS) == set(module.VERSION)
        for engine, covers in module.COVERS.items():
            assert set(covers) <= set(model.OBJECTS) and "cited" in covers
            assert all(since is None or date.fromisoformat(since) for since in covers.values())
            outs = [parsers.parse(p, e, raw) for p, e, raw in REPLIES if (p, e) == (provider, engine)]
            assert set(covers) <= set().union(*map(returned, outs)), (provider, engine)
