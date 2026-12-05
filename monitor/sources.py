"""Fetch and parse the free sources.

Each fetch_* function returns a list of mention dicts:
  {id, source, title, text, url, published, author}
The parse_* functions take the raw response so tests can run on saved fixtures.

Reddit: in November 2026 Reddit switched off its RSS feeds and its anonymous
JSON search, and stopped giving out new API access. The Reddit code is kept
(it still parses both formats) but the live calls are refused today, so the
source is off in the sample config. When it is on and refused, the run says so
once and carries on with the other sources.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus
from xml.etree.ElementTree import Element, ParseError  # names only: the parsing is done by defusedxml

import requests
from defusedxml import ElementTree as safe_xml
from defusedxml.common import DefusedXmlException

USER_AGENT = "brand-mention-monitor/0.2 (+https://github.com/Nikkk2312/brand-mention-monitor)"
TIMEOUT = 20
MAX_BYTES = 5_000_000  # no feed or search reply is anywhere near this size
REFUSED = (401, 403, 404, 429)  # what Reddit answers now that its public feeds are closed


class SourceError(Exception):
    """A source could not be read. The message is one short reason, safe to print."""

    def __init__(self, reason: str, status: int | None = None, closed: bool = False):
        super().__init__(reason)
        self.status = status
        self.closed = closed


def _get(url: str, retries: int = 1, headers: dict | None = None) -> str:
    """GET the text of a page, with one retry on a network error or a 5xx. Raises SourceError after the last try."""
    merged = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    merged.update(headers or {})
    reason, status = "no answer", None
    for attempt in range(retries + 1):
        try:
            with requests.get(url, headers=merged, timeout=TIMEOUT, stream=True) as response:
                status = response.status_code
                if status >= 400:
                    reason = f"HTTP {status}" + (" (too many requests)" if status == 429 else "")
                    if status < 500:
                        break  # asking again will not change a 4xx
                else:
                    body = b""
                    for piece in response.iter_content(65536):
                        body += piece
                        if len(body) > MAX_BYTES:
                            raise SourceError("the reply was too large to be a feed", status)
                    return body.decode(response.encoding or "utf-8", errors="replace")
        except requests.Timeout:
            reason, status = "timed out", None
        except requests.ConnectionError:
            reason, status = "could not connect", None
        except requests.RequestException as error:
            reason, status = f"request failed ({type(error).__name__})", None
        if attempt < retries:
            time.sleep(2)
    raise SourceError(reason, status)


def _feed(text: str) -> Element:
    """Parse an RSS or Atom reply with the hardened parser.

    A reply that carries a document type, its own entities or a link to an
    outside file is turned down, not parsed. Real feeds have none of these.
    """
    try:
        return safe_xml.fromstring(text, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except DefusedXmlException:
        raise SourceError("the reply was not a plain feed") from None
    except ParseError:
        raise SourceError("the reply was not a feed") from None


def _json(text: str) -> dict:
    try:
        data = json.loads(text)
    except ValueError:
        raise SourceError("the reply was not JSON") from None
    if not isinstance(data, dict):
        raise SourceError("the reply was not in the expected shape")
    return data


def _iso(dt: datetime | None) -> str:
    if dt is None:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def search_phrase(term: str, exact: bool) -> str:
    """The term as it is sent to a source. With exact, a phrase of several words goes in quotes.

    Without the quotes the sources return anything that holds any of the
    words, and the real mentions can be pushed out of the results we look at.
    """
    term = " ".join(str(term).split())
    return f'"{term}"' if exact and " " in term and '"' not in term else term


def _newest_first(mentions: list[dict], limit: int) -> list[dict]:
    """The newest `limit` mentions. Ones without a date go last. Equal dates keep the order the source gave."""
    return sorted(mentions, key=lambda m: m["published"] or "", reverse=True)[:limit]


# Google News RSS

def google_news_url(term: str, exact: bool = False) -> str:
    return f"https://news.google.com/rss/search?q={quote_plus(search_phrase(term, exact))}&hl=en-US&gl=US&ceid=US:en"


def parse_google_news(xml_text: str, limit: int = 25) -> list[dict]:
    """Google News sends up to 100 items in order of relevance, not date. Read them all and keep the newest."""
    root = _feed(xml_text)
    out = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        if not link:
            continue
        pub = item.findtext("pubDate") or ""
        source = item.find("source")
        source_name = (source.text or "").strip() if source is not None else ""
        try:
            published = parsedate_to_datetime(pub) if pub else None
        except (TypeError, ValueError):
            published = None
        digest = hashlib.sha1(link.encode("utf-8")).hexdigest()[:16]
        out.append(
            {
                "id": f"news:{digest}",
                "source": f"Google News, {source_name}" if source_name else "Google News",
                "title": title,
                "text": "",
                "url": link,
                "published": _iso(published),
                "author": source_name,
            }
        )
    return _newest_first(out, limit)


def fetch_google_news(term: str, limit: int = 25, exact: bool = False) -> list[dict]:
    return parse_google_news(_get(google_news_url(term, exact)), limit)


# Reddit search (refused since November 2026, see the note at the top)

def reddit_url(term: str, limit: int = 25, exact: bool = False) -> str:
    return f"https://www.reddit.com/search.json?q={quote_plus(search_phrase(term, exact))}&sort=new&limit={limit}&raw_json=1"


def parse_reddit(data: dict, limit: int = 25) -> list[dict]:
    out = []
    listing = data.get("data") if isinstance(data.get("data"), dict) else {}
    for child in listing.get("children") or []:
        post = (child.get("data") if isinstance(child, dict) else None) or {}
        if not post.get("id"):
            continue
        created = post.get("created_utc")
        try:
            published = datetime.fromtimestamp(float(created), tz=timezone.utc) if created else None
        except (TypeError, ValueError, OverflowError, OSError):
            published = None
        out.append(
            {
                "id": f"reddit:{post['id']}",
                "source": f"Reddit r/{post.get('subreddit', '')}",
                "title": (post.get("title") or "").strip(),
                "text": (post.get("selftext") or "").strip(),
                "url": "https://www.reddit.com" + (post.get("permalink") or ""),
                "published": _iso(published),
                "author": post.get("author", ""),
            }
        )
        if len(out) >= limit:
            break
    return out


def reddit_rss_url(term: str, limit: int = 25, exact: bool = False) -> str:
    return f"https://www.reddit.com/search.rss?q={quote_plus(search_phrase(term, exact))}&sort=new&limit={limit}"


ATOM = "{http://www.w3.org/2005/Atom}"


def parse_reddit_rss(xml_text: str, limit: int = 25) -> list[dict]:
    """Reddit's search.rss is an Atom feed. Used when search.json is refused."""
    root = _feed(xml_text)
    out = []
    for entry in root.iter(f"{ATOM}entry"):
        raw_id = (entry.findtext(f"{ATOM}id") or "").strip()  # looks like t3_ab12cd
        post_id = raw_id.split("_", 1)[1] if "_" in raw_id else raw_id
        if not post_id:
            continue
        link = entry.find(f"{ATOM}link")
        url = link.get("href", "") if link is not None else ""
        category = entry.find(f"{ATOM}category")
        subreddit = category.get("label", category.get("term", "")) if category is not None else ""
        subreddit = subreddit.replace("r/", "")
        author = entry.find(f"{ATOM}author/{ATOM}name")
        updated = (entry.findtext(f"{ATOM}updated") or "").replace("Z", "+00:00")
        try:
            published = datetime.fromisoformat(updated) if updated else None
        except ValueError:
            published = None
        out.append(
            {
                "id": f"reddit:{post_id}",
                "source": f"Reddit r/{subreddit}" if subreddit else "Reddit",
                "title": (entry.findtext(f"{ATOM}title") or "").strip(),
                "text": _strip_tags(entry.findtext(f"{ATOM}content") or ""),
                "url": url,
                "published": _iso(published),
                "author": (author.text or "").replace("/u/", "") if author is not None else "",
            }
        )
        if len(out) >= limit:
            break
    return out


def fetch_reddit(term: str, limit: int = 25, exact: bool = False) -> list[dict]:
    """Try the JSON search, then the RSS search. Both are refused since Reddit closed its public feeds."""
    try:
        return parse_reddit(_json(_get(reddit_url(term, limit, exact), retries=0, headers={"Accept": "application/json"})), limit)
    except SourceError as error:
        if error.status not in REFUSED:
            raise
    try:
        return parse_reddit_rss(_get(reddit_rss_url(term, limit, exact), retries=0), limit)
    except SourceError as error:
        if error.status in REFUSED:
            raise SourceError(f"refused (HTTP {error.status})", error.status, closed=True) from None
        raise


# Hacker News via Algolia

def hn_url(term: str, limit: int = 25, exact: bool = False) -> str:
    return f"https://hn.algolia.com/api/v1/search_by_date?query={quote_plus(search_phrase(term, exact))}&tags=(story,comment)&hitsPerPage={limit}"


def parse_hn(data: dict, limit: int = 25) -> list[dict]:
    out = []
    for hit in data.get("hits") or []:
        if not isinstance(hit, dict) or not hit.get("objectID"):
            continue
        object_id = str(hit["objectID"])
        is_comment = bool(hit.get("comment_text"))
        title = hit.get("title") or hit.get("story_title") or ""
        text = hit.get("comment_text") or hit.get("story_text") or ""
        url = hit.get("url") or hit.get("story_url") or f"https://news.ycombinator.com/item?id={object_id}"
        if is_comment:
            url = f"https://news.ycombinator.com/item?id={object_id}"
        try:
            published = datetime.fromisoformat(str(hit.get("created_at") or "").replace("Z", "+00:00"))
        except ValueError:
            published = None
        out.append(
            {
                "id": f"hn:{object_id}",
                "source": "Hacker News comment" if is_comment else "Hacker News",
                "title": str(title).strip(),
                "text": _strip_tags(str(text)),
                "url": url,
                "published": _iso(published),
                "author": hit.get("author", ""),
            }
        )
        if len(out) >= limit:
            break
    return out


def fetch_hacker_news(term: str, limit: int = 25, exact: bool = False) -> list[dict]:
    return parse_hn(_json(_get(hn_url(term, limit, exact))), limit)


TAG = re.compile(r"<[^>]*>")


def _strip_tags(text: str) -> str:
    """Plain text from a scrap of HTML. A tag becomes a space, so words either side of a paragraph break stay apart."""
    return " ".join(html.unescape(TAG.sub(" ", text)).split())


FETCHERS = {
    "google_news": fetch_google_news,
    "reddit": fetch_reddit,
    "hacker_news": fetch_hacker_news,
}
