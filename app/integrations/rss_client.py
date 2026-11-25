"""Read bounded public RSS/Atom feeds and bounded article metadata."""
import asyncio
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
import logging
import socket
from urllib.parse import urljoin, urlsplit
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


class ImageParser(HTMLParser):
    def __init__(self, base, *, metadata=False):
        super().__init__()
        self.base = base
        self.metadata = metadata
        self.url = None

    def handle_starttag(self, tag, attrs):
        if self.url or tag != ("meta" if self.metadata else "img"):
            return
        attrs = dict(attrs)
        if self.metadata:
            key = attrs.get("property") or attrs.get("name") or ""
            if key.lower() not in {"og:image", "twitter:image"}:
                return
            src = attrs.get("content")
        else:
            src = attrs.get("src")
            for dimension in ("width", "height"):
                value = (attrs.get(dimension) or "").strip().lower().removesuffix("px")
                try:
                    if float(value) < 100:
                        return
                except ValueError:
                    pass
        if src and src.strip():
            try:
                url = safe_url(urljoin(self.base, src.strip()))
            except ValueError:
                return
            if url and not any(marker in urlsplit(url).path.lower()
                               for marker in ("pixel", "tracking", "1x1.gif", "/favicon.")):
                self.url = url


def image_fields(item, article_url):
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
    for tag in ("{http://purl.org/rss/1.0/modules/content/}encoded", "description", ATOM + "content", ATOM + "summary"):
        parser = ImageParser(article_url)
        parser.feed(item.findtext(tag) or "")
        parser.close()
        if parser.url:
            return parser.url, plain(item.findtext(MEDIA + "credit"), 160) or None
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
            image_url, image_credit = image_fields(item, url)
            summary = plain(description, 600)
        except (ValueError, TypeError, OverflowError, AssertionError):
            continue
        if title:
            articles.append(dict(title=title, description=summary, source_url=url, source_name=source,
                                 published_at=published, image_url=image_url, image_credit=image_credit))
    return articles


async def pinned_request(value, transport):
    url = httpx.URL(canonical_source_url(value))
    headers = {"Accept-Encoding": "identity", "Host": url.netloc.decode("ascii")}
    if transport is None:
        addresses = await asyncio.get_running_loop().getaddrinfo(url.host, 443, type=socket.SOCK_STREAM)
        if not addresses:
            raise ValueError("Sin direcciones públicas")
        for _, _, _, _, address in addresses:
            ip = address[0]
            canonical_source_url(f"https://[{ip}]/" if ":" in ip else f"https://{ip}/")
        selected = next((entry for entry in addresses if entry[0] == socket.AF_INET), addresses[0])
        url = url.copy_with(host=selected[4][0])
    return url, headers


async def fetch_og_image(article_url, transport=None):
    current = safe_url(article_url)
    if not current:
        return None
    host = httpx.URL(current).host
    try:
        async with asyncio.timeout(8), httpx.AsyncClient(
            trust_env=False, follow_redirects=False, transport=transport, timeout=httpx.Timeout(8, connect=4)
        ) as client:
            for hop in range(3):
                url, headers = await pinned_request(current, transport)
                async with client.stream("GET", url, headers=headers, extensions={"sni_hostname": host}) as response:
                    if response.status_code in (301, 302, 303, 307, 308):
                        location = response.headers.get("location")
                        current = safe_url(urljoin(current, location)) if location else None
                        if hop == 2 or not current or httpx.URL(current).host != host:
                            return None
                        continue
                    response.raise_for_status()
                    mime = response.headers.get("content-type", "").partition(";")[0].strip().lower()
                    if mime != "text/html" or response.headers.get("content-encoding", "identity") != "identity":
                        return None
                    data = bytearray()
                    limit = 256 * 1024
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk[:limit - len(data)])
                        if len(data) == limit:
                            break
                    parser = ImageParser(current, metadata=True)
                    parser.feed(data.decode(response.encoding or "utf-8", errors="replace"))
                    if parser.url:
                        # Check CDN addresses too, without contacting the image server.
                        await pinned_request(parser.url, transport)
                    return parser.url
    except (httpx.HTTPError, OSError, ValueError, LookupError, AssertionError):
        return None


async def fetch_feed(feed, transport=None):
    try:
        async with asyncio.timeout(10):
            url, headers = await pinned_request(feed, transport)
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
