"""What the tools take in common: the window, whose view it is and the filters, as inputs with their descriptions, and as
the Filters every figure is read with (figures/basis.py). A value that isn't there is answered with those that are."""
import difflib
import re
from dataclasses import replace
from datetime import date
from typing import Annotated, Literal

from pydantic import Field

import config
from figures import basis, fields as fields_, windows
from mcpserver.reply import Invalid
from storage import config_tables

BRANDED = {"non-branded": 0, "branded": 1, "both": None}
MAX_WEEKS = 12

Weeks = Annotated[int, Field(ge=1, le=MAX_WEEKS, description="window length in weeks")]
End = Annotated[str | None, Field(description="ISO date: the window ends with its week. Default: the latest collection")]
Provider = Annotated[str | None, Field(description="data source; default: the main one")]
Perspective = Annotated[str | None, Field(description="one of our brands, read as 'us'; or 'Our brands' for all as one. "
                                                      "Default: the project's")]
Engines = Annotated[list[str] | None, Field(description=f"keep these engines, of {', '.join(config.ENGINES)}")]
Groups = Annotated[list[str] | None, Field(description="keep these prompt groups (codes)")]
Prompts = Annotated[list[int] | None, Field(description="keep these prompts (numbers)")]
Branded = Annotated[Literal["non-branded", "branded", "both"], Field(
    description="answers to prompts that don't name us (default), or to those that do. Two different figures: ask for each, "
                "never pool or compare them. both: for ai_answer_rate only")]
BrandedList = Annotated[Literal["non-branded", "branded", "both"], Field(
    description="answers to prompts that don't name us, to those that do, or both (default)")]
WhoseBrand = Annotated[list[str] | None, Field(description="visibility, first_mention, share_of_voice: whose figure. "
                                                           "Otherwise: only answers naming one of these brands")]
Brand = Annotated[list[str] | None, Field(description="only answers naming one of these brands")]
Site = Annotated[list[str] | None, Field(description="only answers citing one of these sites, e.g. reddit.com")]
Page = Annotated[list[int] | None, Field(description="only answers citing one of these pages (ids)")]
Fields = Annotated[list[str] | None, Field(
    description="only answers where an analysis found this, written <analysis>.<field>=<value>, or "
                "<analysis>.<field>.<item>=<value> for a stance. Of one field any value, of different fields all")]
Limit = Annotated[int, Field(ge=1, le=500, description="rows to return")]
FromRow = Annotated[int, Field(ge=0, description="skip this many rows (next_from of the last reply)")]
FromChar = Annotated[int, Field(ge=0, description="start here (next_from_char of the last reply)")]
MaxChars = Annotated[int, Field(ge=100, le=12_000, description="characters of the text to return")]


def filters(con, weeks=4, end=None, provider=None, perspective=None, engines=None, groups=None, prompts=None,
            branded="non-branded", brand=None, site=None, page=None, fields=None):
    """The Filters of these inputs, defaults filled as on the pages."""
    have = [r[0] for r in con.execute("SELECT DISTINCT provider FROM collections WHERE ended_at IS NOT NULL")]
    if not have:
        raise Invalid("no figures yet: no collection has ended. get_health says how far the first one is")
    providers = [p for p in config.PROVIDERS if p in have] + sorted(p for p in have if p not in config.PROVIDERS)
    provider = provider or providers[0]
    _known("provider", [provider], providers)
    if end is None:
        end = windows.latest_week(con, provider)
    elif not _is_date(end):
        raise Invalid(f"end is a date written YYYY-MM-DD, not {end!r}")
    if engines:
        _known("engine", engines, config.ENGINES)
    if groups:
        _known("prompt group", groups, [r[0] for r in con.execute("SELECT DISTINCT group_code FROM prompts ORDER BY 1")])
    f = seen_from(con, basis.Filters(provider, end, int(weeks), tuple(engines) if engines else None,
                                     tuple(groups) if groups else None, branded=BRANDED[branded]), perspective)
    if brand:
        known_brands(con, f, brand)
    if site:
        _known_sites(con, site)
    if page:
        _known_pages(con, page)
    return replace(f, prompts=prompt_ids(con, prompts) if prompts else None, brands=tuple(brand) if brand else None,
                   sites=tuple(site) if site else None, pages=tuple(page) if page else None,
                   fields=fields_.conditions(con, fields) if fields else None)


def field_names(fields):
    """The analysis fields that the `fields` input filters on, without their values."""
    return [x.split("=")[0].rstrip("<>") for x in fields or []]


def seen_from(con, f, perspective=None):
    """The filters as this brand of ours sees them, basis.US for ours as one, or None for the project's default."""
    if perspective is None:
        try:
            perspective = config_tables.default_perspective(con)
        except config_tables.ConfigError as e:
            raise Invalid(str(e)) from None
    elif perspective != basis.US:
        own = [b["name"] for b in config_tables.brands(con) if b["kind"] in config_tables.OWN_KINDS]
        if perspective not in own:
            raise Invalid(f"perspective is one of our brands ({', '.join(own)}), or {basis.US!r} for all as one, not "
                          f"{perspective!r}")
    return basis.with_perspective(con, f, perspective) if perspective and perspective != basis.US else f


def no_window(con, perspective=None):
    """Filters that only say whose view it is, for the tools without a window: they answer before any collection too."""
    return seen_from(con, basis.Filters(config.PROVIDERS[0], date.today().isoformat(), branded=None), perspective)


def prompt_ids(con, numbers):
    """The ids of these prompt numbers."""
    ids = dict(con.execute("SELECT number, id FROM prompts").fetchall())
    if bad := [n for n in numbers if n not in ids]:
        raise Invalid(f"no prompt {', '.join(map(str, bad))}: the numbers go from {min(ids, default=0)} to "
                      f"{max(ids, default=0)} (get_config, section prompts)")
    return tuple(ids[n] for n in numbers)


def prompt_names(con):
    """{prompt id: "number: text"}: how a row names a prompt."""
    return {i: f"{n}: {text}" for i, n, text in con.execute("SELECT id, number, text FROM prompts")}


def known_brands(con, f, brands):
    """Refuses a brand that isn't tracked, and our brands as one from the view of one of them, where no figure has them."""
    names = config_tables.brand_names(con)
    _known("brand", brands, [*names, basis.US])
    if f.perspective and basis.US in brands:
        raise Invalid(f"these figures are read as {f.perspective}'s, and have no {basis.US!r}: pass perspective "
                      f"{basis.US!r} for all ours as one")


def _known(what, given, accepted):
    if bad := [g for g in given if g not in accepted]:
        raise Invalid(f"unknown {what} {', '.join(map(repr, bad))}: {', '.join(map(str, sorted(accepted)))}")


def _known_sites(con, sites):
    """Refuses a site no answer cites; a site counts as it is cited, its subdomains apart, so these are named."""
    every = [r[0] for r in con.execute("SELECT DISTINCT p.domain FROM pages p JOIN sources s ON s.page_id = p.id")]
    for site in sites:
        if site in every:
            continue
        near = [d for d in every if d.endswith("." + site) or site.endswith("." + d)][:5] \
            or difflib.get_close_matches(site, every, 5, 0.75)
        raise Invalid(f"no answer has {site!r} among its sources" + (f"; it has {', '.join(near)}" if near else
                                                                     ". get_sources lists the sites"))


def _known_pages(con, pages):
    for p in pages:
        if not con.execute("SELECT 1 FROM pages WHERE id = ?", (int(p),)).fetchone():
            raise Invalid(f"no page {p}: find_pages and get_sources (view pages) give the ids")


def is_since(text):
    """Refuses a `since` that isn't a day."""
    if text and not _is_date(text):
        raise Invalid(f"since is a date written YYYY-MM-DD, not {text!r}")


def _is_date(text):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return False
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True
