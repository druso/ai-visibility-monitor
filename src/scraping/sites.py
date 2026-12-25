"""Site methods: the sites read in a way of their own instead of through fetch.py's routes. A method knows the pages of
its site it can read (a video, a thread), how to ask for one, and how to read the stored reply into what extract()
returns. Which are on: SCRAPER["site_methods"] (docs/configuration.md, "Site methods"). Runs in worker threads: no
database. Another provider for a site is one more entry in METHODS, and its name in config.SITE_METHODS."""
import html
import json
import re
from collections import namedtuple
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

import config
from common.brands import brand_mentions
from common.urls import in_domains
from connectors import oxylabs
from scraping.extract import content_hash, safe_join

# route: recorded on the page and its versions, and what says how a stored reply is read. item(url): the id of the
# video or thread at this URL, or None. address: its one clean address. requests: what one read takes at most.
# located: whether it asks for SCRAPER["location"]. fetch(id, ask): the reply to store. read(reply): its fields.
Method = namedtuple("Method", "route hosts item address requests located fetch read")
Hit = namedtuple("Hit", "method item address")


class Unread(Exception):
    """The page has no content to store: `status` is gone, blocked or failed."""
    def __init__(self, status, error):
        super().__init__(error)
        self.status = status


def active():
    """The methods that are on: named in SCRAPER["site_methods"], with an Oxylabs key, a proxy setting and an allowance
    that let them ask. A page of a site whose method is off is treated like any other page."""
    s = config.SCRAPER
    if s["proxy"] == "never" or not config.secret(oxylabs.KEY):
        return []
    on = [METHODS[k] for k in s["site_methods"].items() if k in METHODS]
    return [m for m in on if m.requests <= s["max_oxylabs_per_run"]]


def find(url, methods):
    """The Hit of the method that reads this URL, or None: another site, or a page the method can't read (a channel,
    a subreddit)."""
    try:
        host = (urlsplit(url).hostname or "").lower()
        for m in methods:
            if in_domains(host, m.hosts) and (item := m.item(url)):
                return Hit(m, item, m.address.format(item))
    except ValueError:   # an unreadable URL
        pass
    return None


def fetch(hit, oxy, brands):
    """Read one video or thread, all its requests or none (oxy: fetch.OxylabsRoute). Returns the part of fetch_page()'s
    outcome a method decides; `deferred`: not asked, for want of allowance, so still to be read."""
    m, price = hit.method, config.PROVIDER_PRICES["oxylabs"]["page"]
    sent, cost, code = 0, 0.0, None
    out = {"route": m.route, "final_url": hit.address, "tried": [m.route],
           "location": config.SCRAPER["location"] if m.located else None}
    if not oxy.reserve(m.requests):
        return {**out, "tried": [], **({"status": "failed", "error": oxy.refused()} if oxy.rejected else
                                       {"status": "deferred", "error": "waits for a run with Oxylabs requests left"})}

    def ask(request):
        nonlocal sent, code, cost
        sent += 1
        reply, failure = oxy.call(m.route, hit.address, request, price)
        cost += failure["cost"] if failure else price
        if failure:
            raise Unread("failed", failure["error"])
        code = http_code(reply)
        return reply
    try:
        body = json.dumps(m.fetch(hit.item, ask), ensure_ascii=False).encode()
        found = {"status": "ok", "extracted": read(m, body, brands), "body": body}
    except Unread as e:
        found = {"status": e.status, "error": str(e)}
    except Exception as e:   # an untrusted reply must not stop the run: this page fails, the others go on
        found = {"status": "failed", "error": f"{m.route} reply: {type(e).__name__}: {e}"[:300]}
    oxy.give_back(m.requests - sent)
    return {**out, "http_status": code, "cost": cost, **found}


def by_route(route):
    """The method that wrote a page version with this route, on or off, or None: the version holds HTML."""
    return next((m for m in METHODS.values() if m.route == route), None)


def read(method, body, brands=()):
    """A stored reply read into what extract.extract() returns for an HTML page."""
    fields = method.read(json.loads(body))
    text = fields.pop("text")
    return {"title": None, "description": None, "lang": None, "published": None, "modified": None, "canonical": None,
            "meta_types": [], **fields, "text_md": text, "word_count": len(text.split()),
            "content_hash": content_hash(text), "mentions": brand_mentions(text, brands) if brands else []}


def http_code(reply):
    """The HTTP status the site gave Oxylabs."""
    return reply.get("status_code") or (statuses(reply).get("http_request") or {}).get("code")


def statuses(reply):
    return (reply.get("metadata") or {}).get("statuses") or {}


def paragraphs(*parts):
    return "\n\n".join(p.strip() for p in parts if p and p.strip())


LINK = re.compile(r"\[([^\]\n]*)\]\((https?://[^\s)]+)\)|(https?://[^\s<>()\[\]\"]+)")


def links_in(text, first=None):
    """The links of a Markdown or plain text, as extract() lists a page's: without repeats, at most 1000."""
    seen = {first: ""} if first else {}
    for label, target, bare in LINK.findall(text):
        seen.setdefault(target or bare.rstrip(".,;:!?'*_"), label)
    return [{"url": u, "text": t[:200]} for u, t in list(seen.items())[:1000]]


# ---- YouTube ------------------------------------------------------------------------------------------------------

VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
NOT_VIDEOS = {"videoseries", "live_stream"}   # /embed/ addresses of a playlist and of a channel's live video
GONE = {11201, 11202, 11203}                  # Oxylabs: the video is deleted, unavailable, private


def video_id(url):
    """The id in a video's usual addresses, or in the address a consent wall goes on to."""
    s = urlsplit(url)
    host, parts, query = (s.hostname or "").lower(), s.path.strip("/").split("/"), parse_qs(s.query)
    if host == "consent.youtube.com":
        onward = query.get("continue", [""])[0]
        there = (urlsplit(onward).hostname or "").lower()
        return video_id(onward) if there != host and in_domains(there, ("youtube.com", "youtu.be")) else None
    if in_domains(host, ("youtu.be",)):
        found = parts[0]
    elif parts == ["watch"]:
        found = query.get("v", [""])[0]
    else:
        found = parts[1] if len(parts) > 1 and parts[0] in ("shorts", "embed", "live", "v") else ""
    return found if VIDEO_ID.fullmatch(found) and found not in NOT_VIDEOS else None


def fetch_video(video, ask):
    """Both replies, or none: a video without its subtitles reply is read again later."""
    def get(kind):
        reply = ask(lambda: oxylabs.youtube(kind, video, config.SCRAPER["oxylabs_timeout_s"]))
        failed = statuses(reply).get("video_download") or {}
        if failed.get("code") in GONE:
            raise Unread("gone", f"Oxylabs {failed['code']}: {failed.get('details') or failed.get('tag')}")
        return reply
    metadata = get("metadata")
    if not ((metadata.get("json") or {}).get("results") or {}).get("title"):
        raise Unread("failed", f"no metadata in Oxylabs' reply: {json.dumps(statuses(metadata))[:200]}")
    subtitles = get("subtitles")
    if not subtitles.get("json") and http_code(subtitles) != 200:   # 200 and nothing: the video has none
        raise Unread("failed", f"no subtitles reply from Oxylabs: {json.dumps(statuses(subtitles))[:200]}")
    return {"metadata": metadata, "subtitles": subtitles}


def read_video(reply):
    """Title, description, then transcript: captions misspell names that the first two spell right."""
    about = reply["metadata"]["json"]["results"]
    lang, transcript = track(reply["subtitles"].get("json") or {}, about.get("generated_subtitle_languages") or [])
    description, day = about.get("description") or "", str(about.get("upload_date") or "")
    return {"title": about["title"], "description": description or None, "site_name": "YouTube", "lang": lang,
            "published": f"{day[:4]}-{day[4:6]}-{day[6:]}" if re.fullmatch(r"\d{8}", day) else None,
            "text": paragraphs(f"# {about['title']}", description, transcript), "links": links_in(description)}


def track(tracks, spoken):
    """(language, text) of the transcript to keep: the uploader's subtitles before the automatic ones, in a spoken
    language first, so the uploader's translation is used only when nothing is in the language of the video.
    spoken: the languages YouTube heard; unknown, those of the automatic tracks."""
    own, automatic = (tracks.get(origin) or {} for origin in ("uploader_provided", "auto_generated"))
    heard = {lang.split("-")[0] for lang in spoken or automatic}
    choices = [(lang, t) for found in (own, automatic) for lang, t in found.items()]
    for lang, t in sorted(choices, key=lambda c: c[0].split("-")[0] not in heard):
        text = " ".join("".join(seg.get("utf8") or "" for seg in event.get("segs") or [])
                        for event in t.get("events") or [])
        if text.strip():
            return lang, " ".join(text.split())
    return None, ""


# ---- Reddit -------------------------------------------------------------------------------------------------------

THREAD = re.compile(r"(?:(?:/(?:r|u|user)/[^/]+)?/comments|/gallery)/([a-z0-9]+)(?:/|$)", re.I)
LEFT_OUT = {"[deleted]", "[removed]", "[ removed by reddit ]"}

# Fields that name a user, besides every author*: blanked in the stored reply.
USER_FIELDS = {"approved_by", "awarders", "banned_by", "link_author", "mod_reason_by", "mod_reports", "removed_by",
               "user_reports"}
# Addresses on Reddit that name a user: their page, their page as a subreddit (r/u_name) and a message to them, plain or
# percent-encoded in another address. Markdown escapes _.
SLASH = r"(?:/|%(?:25)*2F)"
PROFILE = (rf"{SLASH}u(?:ser)?{SLASH}[\w\\-]+|{SLASH}r{SLASH}u\\?_[\w\\-]+"
           rf"|{SLASH}message{SLASH}compose(?:(?!&(?:quot|[lg]t);)[^\s<>()\[\]\"])*")
REDDIT_PROFILE = re.compile(rf"(?<=reddit\.com)(?:{PROFILE})", re.I)
# The same without the site, u/name in a text, and the subreddit and domain of a post on a user's page (u_name,
# self.u_name). Another site's URL is matched first, and only the Reddit addresses in it are cut.
USER = re.compile(rf"(https?://(?!(?:[\w-]+\.)*reddit\.com)[^\s<>()\[\]\"&]+)|{PROFILE}"
                  r"|(?<![A-Za-z0-9])(?:u/[\w\\-]{3,}|r/u\\?_[\w\\-]+)|\A(?:self\.)?u\\?_[\w\\-]+\Z", re.I)


def thread_id(url):
    s = urlsplit(url)
    host = (s.hostname or "").lower()
    if in_domains(host, ("redd.it",)):   # the short address; i.redd.it and v.redd.it serve files
        m = re.fullmatch(r"/([a-z0-9]+)/?", s.path, re.I) if host.removeprefix("www.") == "redd.it" else None
    else:
        m = THREAD.match(s.path)
    return m.group(1).lower() if m else None


def fetch_thread(thread, ask):
    """The thread's JSON address: the page itself has only part of the comments."""
    reply = ask(lambda: oxylabs.scrape(f"https://www.reddit.com/comments/{thread}.json?limit=500", False,
                                       config.SCRAPER["location"], config.SCRAPER["oxylabs_timeout_s"]))
    code = http_code(reply)
    try:
        listings = json.loads(reply.get("html") or reply.get("content") or "")
    except (ValueError, TypeError):
        listings = None
    if isinstance(listings, dict):   # Reddit's own error
        code = listings.get("error") or code
    if code in (404, 410):
        raise Unread("gone", f"Reddit HTTP {code}")
    if not (isinstance(listings, list) and len(listings) > 1 and listings[0]["data"]["children"]):
        raise Unread("blocked" if code in (401, 403, 429) else "failed", f"no thread in the reply (HTTP {code})")
    return without_users(listings)


def without_users(node):
    """The reply with nothing that names a user: their fields blanked, their mentions cut out of every text."""
    if isinstance(node, list):
        return [without_users(x) for x in node]
    if isinstance(node, dict):
        profile = str(node.get("subreddit") or "").lower().startswith("u_")
        return {k: None if k.startswith("author") or k in USER_FIELDS or (profile and k == "subreddit_id")
                else without_users(v) for k, v in node.items()}
    return USER.sub(lambda m: REDDIT_PROFILE.sub("", m.group(1) or ""), node) if isinstance(node, str) else node


def read_thread(listings):
    """Title, post (a crosspost has no text of its own: the original's), then the comments, each with its replies."""
    post = listings[0]["data"]["children"][0]["data"]
    original = (post.get("crosspost_parent_list") or [{}])[0]
    title, texts = html.unescape(post.get("title") or ""), [written(post.get("selftext") or original.get("selftext"))]

    def walk(listing):
        for child in listing["data"]["children"]:
            if child["kind"] == "t1":   # not `more`, which only counts comments left out
                texts.append(written(child["data"].get("body")))
                if child["data"].get("replies"):
                    walk(child["data"]["replies"])
    walk(listings[1])
    text = paragraphs(f"# {title}", *texts)
    linked = safe_join("https://www.reddit.com/", post.get("url") or "") if post.get("is_self") is False else None
    return {"title": title, "site_name": "Reddit", "published": utc_day(post.get("created_utc")),
            "modified": utc_day(post.get("edited")), "text": text, "links": links_in(text, first=linked)}


def written(body):
    """A post's or comment's Markdown, "" when it was removed or deleted. Reddit escapes &, < and > in it."""
    text = html.unescape(body or "").strip()
    return "" if text.lower() in LEFT_OUT else text


def utc_day(seconds):
    """The UTC date of a Reddit time; None for `edited`'s true and false."""
    return None if not seconds or seconds is True else datetime.fromtimestamp(seconds, timezone.utc).date().isoformat()


METHODS = {   # (site, provider), as in SCRAPER["site_methods"]
    ("youtube", "oxylabs"): Method("oxylabs_youtube", ("youtube.com", "youtu.be"), video_id,
                                   "https://www.youtube.com/watch?v={}", 2, False, fetch_video, read_video),
    ("reddit", "oxylabs"): Method("oxylabs_reddit", ("reddit.com", "redd.it"), thread_id,
                                  "https://www.reddit.com/comments/{}", 1, True, fetch_thread, read_thread),
}
