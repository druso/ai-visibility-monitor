"""URL normalisation (common/urls.py). Run with:  DATABASE_URL= .venv/bin/pytest

url_key() is the permanent link between rebuilt sources and kept pages (and the scraped content behind them).
If one of these cases has to change, bump common/urls.py's VERSION: the rebuild then remaps pages.url_key
(extraction/store.remap_pages(); docs/database.md, "Tables", after `pages`)."""
import pytest

from common import urls

URL_KEYS = [
    # tracking tags, www., scheme
    ("https://www.orchardhall.com/gatehouse?utm_source=chatgpt.com", "https://orchardhall.com/gatehouse"),
    ("http://WWW.OrchardHall.com/gatehouse/", "https://orchardhall.com/gatehouse"),
    ("https://www.orchardhall.com/?utm_source=chatgpt.com", "https://orchardhall.com/"),
    ("https://orchardhall.com", "https://orchardhall.com/"),
    # fragments, including text fragments
    ("https://www.valdoriabus.example/blog/walled-gardens-in-valdoria/#:~:text=Unlike%20a%20natural%20walled%20garden",
     "https://valdoriabus.example/blog/walled-gardens-in-valdoria"),
    ("https://example.com/page#section", "https://example.com/page"),
    # other parameters are kept, sorted
    ("https://www.tripadvisor.com/Attraction_Review-g189970-d207805-Reviews.html?m=69767&utm_source=chatgpt.com",
     "https://tripadvisor.com/Attraction_Review-g189970-d207805-Reviews.html?m=69767"),
    ("https://www.youtube.com/watch?v=nVUQqYKeDTw&t=10", "https://youtube.com/watch?t=10&v=nVUQqYKeDTw"),
    ("https://example.com/a?gclid=1&fbclid=2&srsltid=3&mc_cid=4&ref=5&ref_src=6&utm_campaign=7&id=8",
     "https://example.com/a?id=8"),
    # shop and AI-shopping parameters: tracking tags and the shop's state are dropped, product options kept
    ("https://shop.orchardhall.com/products/rose-candle?oppcref=1a2b&_gsid=X&variant=4711&country=VA&currency=VAL",
     "https://shop.orchardhall.com/products/rose-candle"),
    ("https://market.example/itm/42?chn=ps&mkcid=28&mkevt=1&mkrid=3&google_free_listing_action=view_item&id=9",
     "https://market.example/itm/42?id=9"),
    ("https://shop.example/p?smsclickid=a&smscode=b&cmpid=c&site_refer=d", "https://shop.example/p"),
    ("https://shop.example/p?sku=12&size=L&color=green&lang=fr",
     "https://shop.example/p?color=green&lang=fr&size=L&sku=12"),
    # ports, path case and percent-encoding
    ("https://example.com:443/a", "https://example.com/a"),
    ("https://example.com:8080/a", "https://example.com:8080/a"),
    ("https://example.com/Orchard_Hall", "https://example.com/Orchard_Hall"),
    ("https://en.wikipedia.org/wiki/Orchard_Hall_%28historic_garden%29",
     "https://en.wikipedia.org/wiki/Orchard_Hall_(historic_garden)"),
    ("https://example.eu/Café", "https://example.eu/Caf%C3%A9"),
]


@pytest.mark.parametrize("url, key", URL_KEYS)
def test_url_key(url, key):
    assert urls.url_key(url) == key


def test_url_key_keeps_distinct_pages_apart():
    assert urls.url_key("https://example.com/A") != urls.url_key("https://example.com/a")
    assert urls.url_key("https://example.com/?p=1") != urls.url_key("https://example.com/?p=2")
    assert urls.url_key("https://shop.example.com/") != urls.url_key("https://example.com/")


def test_clean_url():
    assert urls.clean_url("https://www.orchardhall.com/gatehouse?utm_source=chatgpt.com#top") == \
        "https://www.orchardhall.com/gatehouse"
    assert urls.clean_url("https://www.youtube.com/watch?v=x&utm_source=chatgpt.com&t=10") == \
        "https://www.youtube.com/watch?v=x&t=10"


@pytest.mark.parametrize("url, quotes", [
    ("https://a.eu/p#:~:text=Unlike%20a%20natural%20walled%20garden", ["Unlike a natural walled garden"]),
    ("https://a.eu/p#:~:text=You%20can%20visit%20Rosewood%20Gardens%20in%20any,Minimum%20age%20is%2012%20years.",
     ["You can visit Rosewood Gardens in any … Minimum age is 12 years."]),
    ("https://a.eu/p#:~:text=the-,linden%20blossom,-tea", ["linden blossom"]),
    ("https://a.eu/p#:~:text=one&text=two", ["one", "two"]),
    ("https://a.eu/p#intro:~:text=x%2C%20y", ["x, y"]),
    ("https://a.eu/p#intro", []),
    ("https://a.eu/p", []),
])
def test_text_fragment(url, quotes):
    assert urls.text_fragment(url) == quotes
