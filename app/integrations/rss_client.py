"""Read bounded public RSS/Atom feeds without opening article or image links."""
import asyncio
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
import logging
import socket
from xml.etree import ElementTree as ET

import httpx

from app.core.news_urls import canonical_source_url

logger = logging.getLogger(__name__)
MAX_BYTES = 1024 * 1024
ATOM = "{http://www.w3.org/2005/Atom}"
MEDIA = "{http://search.yahoo.com/mrss/}"
MIME_TYPES = {"application/rss+xml", "application/atom+xml", "text/xml", "application/xml"}


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def plain(value, limit):
    parser = PlainText()
    parser.feed(value or "")
    parser.close()
    return " ".join(" ".join(parser.parts).split())[:limit].strip()


def safe_url(value):
    try:
        url = canonical_source_url(value or "")
        return url if len(url) <= 2048 else None
    except ValueError:
        return None


def image_fields(item):
    for tag in (MEDIA + "content", MEDIA + "thumbnail", "enclosure", ATOM + "link"):
        for node in item.iter(tag):
            mime = node.get("type", "")
            if tag in ("enclosure", ATOM + "link") and not mime.startswith("image/"):
                continue
            if tag == MEDIA + "content" and (node.get("medium", "image") != "image"
                                              or (mime and not mime.startswith("image/"))):
                continue
            url = safe_url(node.get("url") or node.get("href"))
            if url:
                credit = node.findtext(MEDIA + "credit") or item.findtext(MEDIA + "credit")
                return url, plain(credit, 160) or None
    return None, None


def parse_feed(data, feed):
    # A single accepted encoding makes the declaration check unambiguous.
    xml = data.decode("utf-8-sig")
    if "\x00" in xml or "<!DOCTYPE" in xml.upper() or "<!ENTITY" in xml.upper():
        return []
    root = ET.fromstring(xml)
    host = httpx.URL(feed).host
    now = datetime.now(timezone.utc)
    articles = []
    atom = root.tag == ATOM + "feed"
    channel = root if atom else root.find("channel")
    if channel is None:
        return []
    ns = ATOM if atom else ""
    source = plain(channel.findtext(ns + "title"), 120) or host
    for item in channel.findall(ATOM + "entry" if atom else "item"):
        if atom:
            link = next((node.get("href") for node in item.findall(ATOM + "link")
                         if node.get("rel", "alternate") == "alternate"), None)
            date = item.findtext(ATOM + "published") or item.findtext(ATOM + "updated")
            description = item.findtext(ATOM + "summary") or item.findtext(ATOM + "content")
        else:
            link, date = item.findtext("link"), item.findtext("pubDate")
            description = item.findtext("description")
        url = safe_url(link.strip() if link else "")
        if not url or httpx.URL(url).host != host:
            continue
        try:
            published = datetime.fromisoformat(date) if atom else parsedate_to_datetime(date or "")
            if published.tzinfo is None or not now - timedelta(days=14) <= published <= now:
                continue
            title = plain(item.findtext(ns + "title"), 300)
            summary = plain(description, 600)
            image_url, image_credit = image_fields(item)
        except (ValueError, TypeError, OverflowError, AssertionError):
            continue
        if title:
            articles.append(dict(title=title, description=summary, source_url=url, source_name=source,
                                 published_at=published, image_url=image_url, image_credit=image_credit))
    return articles


async def fetch_feed(feed, transport=None):
    try:
        async with asyncio.timeout(10):
            url = httpx.URL(feed)
            headers = {"Accept-Encoding": "identity", "Host": url.netloc.decode("ascii")}
            if transport is None:
                # Pin the checked IP while verifying TLS against the original hostname.
                addresses = await asyncio.get_running_loop().getaddrinfo(url.host, 443, type=socket.SOCK_STREAM)
                for _, _, _, _, address in addresses:
                    ip = address[0]
                    canonical_source_url(f"https://[{ip}]/" if ":" in ip else f"https://{ip}/")
                selected = next((entry for entry in addresses if entry[0] == socket.AF_INET), addresses[0])
                url = url.copy_with(host=selected[4][0])
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False, transport=transport,
                                         timeout=httpx.Timeout(10, connect=4)) as client:
                async with client.stream("GET", url, headers=headers,
                                         extensions={"sni_hostname": httpx.URL(feed).host}) as response:
                    response.raise_for_status()
                    mime = response.headers.get("content-type", "").partition(";")[0].strip().lower()
                    if mime not in MIME_TYPES or response.headers.get("content-encoding", "identity") != "identity":
                        return []
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(data) + len(chunk) > MAX_BYTES:
                            return []
                        data.extend(chunk)
        return parse_feed(data, feed)
    except (httpx.HTTPError, OSError, ValueError, ET.ParseError, LookupError, AssertionError):
        logger.warning("Fuente RSS no disponible o inválida")
        return []
