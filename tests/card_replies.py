"""Hand-written Oxylabs replies with product cards, ads, places and search queries, one per engine that has them."""
from chatgpt_reply import Cite, reply

GUIDE = "https://guidetovaldoria.example/x"
SHOP = "https://www.potting-shed.example/seeds?utm_source=chatgpt.com"
ACLK = "https://www.google.com/aclk?sa=L&ai=token&adurl"   # where Google's ads lead: it doesn't say
VIEWER = "https://www.google.com/search?ibp=oshop&prds=1"
TEXT = "Three seed boxes suit a small garden."


def merchant(name, price, url=None, **fields):
    return {"merchant": name, "price": price, "price_str": f"€{price:.2f}", "currency": "EUR", "url": url, **fields}


CHATGPT_CARDS = {
    "shopping_products": [
        {"title": "Orchard Hall Seed Box", "description": "Gardener's choice\nOrchard Hall Seed Box\n€23.40",
         "rating": 3.7, "reviews_count": 2718, "badge": "Gardener's choice", "images": ["https://img.example/1"],
         # The card repeats its first offer, under the shop's name.
         **merchant("Potting Shed", 23.4, SHOP),
         "offers": [merchant("Orchard Hall", 23.4, SHOP, details="Two left on the shelf"),
                    merchant("Ellerton Supplies", 1187.3, "https://supplies.example/seeds?variant=2")]},
        {"title": "Meadow Mix", "rating": None, **merchant("Potting Shed", 11.7, SHOP)},   # no offers: the card is one
        {"title": "Herb Set", "price": 13.35, "price_str": "€13.35", "currency": "EUR"},   # a price, and nobody's
        {"title": "Rosewood Gardens Bulbs", "price": None, "price_str": None, "currency": None}],   # no price: no offer
    "ads": [
        {"ad_type": "product", "advertiser_info": {"name": "Potting Shed", "url": None},
         "title": "The Cliffside Trowel", "description": "Steel.", "price": 41.9, "price_str": "€41.90",
         "price_strikethrough": 57.6, "price_strikethrough_str": "€57.60", "currency": "EUR", "url": SHOP},
        {"ad_type": "text", "advertiser_info": {"name": "Orchard Hall", "url": None},
         "title": "Walk the orchard at dusk", "description": "Open all year.", "url": "https://www.orchardhall.com/visit"},
        {"advertiser_info": {"name": "Valdoria Tours", "url": None}, "title": "Every garden of Ellerton",
         "url": "https://tours.example/"}],   # an early reply: no ad_type
    "places": {"items": [
        {"pos": 1, "title": "Rosewood Gardens", "category": "Garden", "rating": 3.6, "rating_count": 6173,
         "price": "€€", "address": "1 Rose Walk, Ellerton",
         "website": "http://www.rosewoodgardens.com/visit?utm_medium=gmb",
         "url": "https://listings.example/rosewood", "description": {"text": "Roses."}},
        {"pos": 2, "title": "Old Mill Viewpoint", "address": "Ellerton", "url": "https://listings.example/mill"}]},
    "search_queries": ["best seed boxes Orchard Hall", "gardens near Ellerton"]}
CHATGPT = reply([[TEXT, Cite(GUIDE)]], [(GUIDE, "text"), (SHOP, "offers")], **CHATGPT_CARDS)

AI_MODE = {"results": [{"json": {
    "response_text": TEXT, "citations": [{"text": TEXT, "urls": [GUIDE]}],
    "products": {"items": [
        {"pos": 1, "title": "Orchard Hall Seed Box",
         "description": {"text": "Twelve  [Highlight start] herbs [Highlight end] ."},
         "rating": 3, "reviews_count": 1427, "price_old": 31.8, "price_old_str": "€31.80", "product_id": "1",
         **merchant("Potting Shed", 27.3, VIEWER)}]},
    "sponsored_results": [
        {"title": "Orchard Hall Tickets", "description": "Book today.",
         "source": {"title": "Valdoria Tours", "url": ACLK}, "sitelinks": [{"title": "By the mill road", "url": ACLK}]},
        {"title": "Garden seeds", "description": "Sown by hand.",
         "source": {"title": "Shed.example", "url": ACLK[len("https://www.google.com"):]}}],
    "places": {"items": [
        {"pos": 1, "title": "Hidden Garden", "category": "Garden", "rating": 3.3, "rating_count": 859,
         "price": "€310–640", "address": "2 Mill Lane, Ellerton", "cid": "1", "latitude": 1.5, "phone": "+000",
         "website": "https://hiddengarden.com/visit?utm_source=gmb", "description": {"text": "Quiet.", "urls": [ACLK]}},
        {"pos": 2, "title": "Mill Pond", "address": "Ellerton"}]}}}]}


def viewed(title, price, seller, old=None, **fields):
    """A card of a results page: its price only as text."""
    s = {"pos": 1, "price_str": price, "seller_name": seller, **({"price_old_str": old} if old else {})}
    return {"title": title, "currency": "EUR", "url": VIEWER, "sellers": [s], **fields}


OVERVIEW = {"results": [{"json": {"results": {
    "ai_overviews": [{"answer_text": [{"fragments": [{"text": TEXT, "references": [{"url": GUIDE}]}]}]}],
    "organic": [],
    "popular_products": [
        {"items": [viewed("Seed Box", "€1,187.30", "Potting Shed", "Was €1,342.60", rating="3.8",
                          rating_count=653, pos=1),
                   viewed("Bulb Box", "€46.70", "Potting Shed", "Usually €71.20", pos=2)]},
        {"items": [{"pos": 1, "title": "Herb Set", "currency": "EUR", "sellers": [
            {"pos": 1, "price_str": "€9.65", "seller_name": "Ellerton Supplies", "url": "/goto?url=token"}]}]}],
    "paid": [{"pos": 1, "title": "Orchard Hall | Official site", "desc": "Book now.",
              "url": "https://www.orchardhall.com/", "url_shown": "https://www.orchardhall.com"},
             {"pos": 2, "title": "Seeds", "desc": "Sown by hand.", "url": "https://www.google.com/goto?url=token",
              "url_shown": "https://www.potting-shed.example › seeds"}]}}}]}
