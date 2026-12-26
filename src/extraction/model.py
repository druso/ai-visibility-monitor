"""What a parser returns for one reply, whatever the provider: an Answer holding typed objects. extraction/store.py
writes what is here and nothing else. Each object is defined in docs/database.md ("Concepts")."""
from dataclasses import dataclass, field

CITED, LISTED = "cited", "listed"      # sources.role; None = the reply doesn't tell
ANSWER, RESULTS_PAGE = "answer", "results_page"   # placement: in the AI's answer, or on Google's page around it
# What a parser declares in COVERS, and Answer.not_told names. Offers are part of products.
OBJECTS = (CITED, LISTED, "organic", "products", "ads", "places", "search_queries")


class Unreadable(ValueError):
    """A reply that was delivered and holds no answer we can read; the message says why."""


@dataclass
class Source:
    """One use of a page, as the reply gives it; the store merges those of one page. A cited page is `marked` (a source
    mark in the text), `linked` (a link in the text) or both; both None when the provider says cited but not how."""
    url: str
    role: str | None
    marked: bool | None = None
    linked: bool | None = None
    title: str = ""
    source_name: str = ""
    description: str = ""
    page_quotes: list[str] = field(default_factory=list)     # passages of the page the engine pointed at
    answer_quotes: list[str] = field(default_factory=list)   # answer text the page backs


@dataclass
class Organic:
    """One Google organic result, in Google's order."""
    url: str
    title: str
    domain: str


@dataclass
class Offer:
    """One merchant's price for a product; `merchant` None when the card shows a price and doesn't say whose. Amounts
    and `currency`: extraction/parsers/common.py, price()."""
    merchant: str | None
    price: float | None = None
    price_before: float | None = None
    currency: str | None = None
    url: str | None = None


@dataclass
class Product:
    """One product card."""
    name: str
    placement: str
    description: str | None = None
    rating: float | None = None
    reviews: int | None = None
    badge: str | None = None
    offers: list[Offer] = field(default_factory=list)


@dataclass
class Ad:
    """One ad that was shown: a parser drops those a reply gives as served and not displayed."""
    placement: str
    kind: str | None = None        # product or text, as the engine says
    advertiser: str | None = None
    title: str | None = None
    description: str | None = None
    price: float | None = None
    price_before: float | None = None
    currency: str | None = None
    url: str | None = None
    site: str | None = None        # the domain the ad shows, where its link can be a redirect; stored as `domain`


@dataclass
class Place:
    """One place on the answer's map. `website` is the place's own, `url` the listing the engine took it from; `price`
    a level ("$$") or a range, as shown, not an amount."""
    name: str
    placement: str
    category: str | None = None
    rating: float | None = None
    reviews: int | None = None
    price: str | None = None
    address: str | None = None
    website: str | None = None
    url: str | None = None


@dataclass
class Answer:
    """One reply, read. Every list is in the reply's own order, `sources` by first appearance; `not_told`: the OBJECTS this
    reply couldn't tell, so that "none" and "not told" stay apart."""
    answer_md: str
    model: str | None = None
    sources: list[Source] = field(default_factory=list)
    organic: list[Organic] = field(default_factory=list)
    products: list[Product] = field(default_factory=list)
    ads: list[Ad] = field(default_factory=list)
    places: list[Place] = field(default_factory=list)
    search_queries: list[str] = field(default_factory=list)
    not_told: list[str] = field(default_factory=list)

    @property
    def has_answer(self):
        return bool(self.answer_md.strip())
