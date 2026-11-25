"""Offline boundary tests for RSS collection."""
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import asyncio
import socket
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx
from pydantic import ValidationError

from app.core.config import DEFAULT_NEWS_FEEDS, Settings
from app.integrations.rss_client import fetch_feed, fetch_og_image, MAX_BYTES

FEED = "https://example.com/rss"
NOW = datetime.now(timezone.utc)
DATE = format_datetime(NOW - timedelta(hours=2))


def article(date=DATE, link="https://example.com/news", image="https://example.org/image.jpg"):
    return f"""<rss xmlns:media="http://search.yahoo.com/mrss/"><channel><title>Diario</title><item>
        <title>Biblioteca</title><link>{link}</link><pubDate>{date}</pubDate>
        <description><![CDATA[<p>Libros <b>nuevos</b></p><script>privado()</script>]]></description>
        <media:content url="{image}" type="image/jpeg"><media:credit>Ana</media:credit></media:content>
        </item></channel></rss>"""


async def collect(xml, mime="application/rss+xml"):
    transport = httpx.MockTransport(lambda req: httpx.Response(200, content=xml, headers={"content-type": mime}))
    return await fetch_feed(FEED, transport)


class FeedTests(IsolatedAsyncioTestCase):
    async def test_html_images_and_origin(self):
        item, = await collect(article())
        self.assertEqual(item["description"], "Libros nuevos")
        self.assertEqual((item["image_url"], item["image_credit"]), ("https://example.org/image.jpg", "Ana"))
        item, = await collect(article(image="http://example.com/image"))
        self.assertIsNone(item["image_url"])
        self.assertIsNone(item["image_credit"])
        self.assertEqual(await collect(article(link="https://example.com.evil.org/story")), [])

    async def test_content_encoded_and_description_skip_tracking(self):
        markup = ('<img src="data:image/png,abc"><img src="/icon.gif" width="1" height="1">'
                  '<img src="/tracking/banner.jpg"><img src="/pixel.gif"><img src="/1x1.gif">'
                  '<IMG SRC="/photos/shark.jpg" width="640"><img src="/later.jpg">')
        for tag in ("content:encoded", "description"):
            xml = article(image="").replace("<rss ", '<rss xmlns:content="http://purl.org/rss/1.0/modules/content/" ')
            start, end = xml.index("<description>"), xml.index("</description>") + len("</description>")
            xml = xml[:start] + f"<{tag}><![CDATA[{markup}]]></{tag}>" + xml[end:]
            item, = await collect(xml)
            self.assertEqual(item["image_url"], "https://example.com/photos/shark.jpg")

    async def test_article_metadata_and_redirect_policy(self):
        for image, expected in (("https://cdn.example.org/a.jpg", "https://cdn.example.org/a.jpg"),
                                ("http://cdn.example.org/a", None), ("https://10.0.0.1/a", None)):
            calls = []
            def handle(req):
                calls.append(req.url.path)
                if req.url.path == "/rss":
                    return httpx.Response(302, headers={"location": "/article"})
                return httpx.Response(200, text=f'<meta content="{image}" property="og:image">',
                                      headers={"content-type": "text/html"})
            self.assertEqual(await fetch_og_image(FEED, httpx.MockTransport(handle)), expected)
            self.assertEqual(calls, ["/rss", "/article"])
        for target, expected_count in (("https://another.example.org/story", 1), ("/loop", 3)):
            requests = []
            def redirect(req):
                requests.append(req)
                return httpx.Response(302, headers={"Location": target})
            self.assertIsNone(await fetch_og_image(FEED, httpx.MockTransport(redirect)))
            self.assertEqual(len(requests), expected_count)

    async def test_article_redirect_revalidates_dns_and_cdn_is_never_fetched(self):
        public = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        private = (*public[:4], ("10.0.0.1", 443))
        for redirect in (True, False):
            requested = []
            def handle(req):
                requested.append((req.url.host, req.headers["host"], req.extensions["sni_hostname"]))
                if redirect:
                    return httpx.Response(302, headers={"Location": "/new"})
                return httpx.Response(200, headers={"content-type": "text/html"},
                                      text='<meta property="og:image" content="https://cdn.example.org/a">')
            client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
            with patch.object(asyncio.get_running_loop(), "getaddrinfo",
                              side_effect=[[public], [public, private]]) as resolve, patch(
                "app.integrations.rss_client.httpx.AsyncClient", return_value=client
            ):
                self.assertIsNone(await fetch_og_image(FEED))
            self.assertEqual(requested, [("93.184.216.34", "example.com", "example.com")])
            self.assertEqual(resolve.await_args_list[-1].args[0], "example.com" if redirect else "cdn.example.org")

    async def test_article_read_stops_at_limit(self):
        class Page(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'<meta name="twitter:image" content="/photo.jpg">'.ljust(256 * 1024)
                raise RuntimeError("read beyond limit")
        response = httpx.Response(200, stream=Page(), headers={"content-type": "text/html"})
        self.assertEqual(await fetch_og_image(FEED, httpx.MockTransport(lambda _: response)),
                         "https://example.com/photo.jpg")
        self.assertTrue(response.is_closed)

    async def test_missing_old_future_and_naive_date(self):
        for date in ("", format_datetime(NOW - timedelta(days=15)), format_datetime(NOW + timedelta(days=1)),
                     "Mon, 23 Nov 2026 12:00:00"):
            self.assertEqual(await collect(article(date=date)), [])

    async def test_xml_declarations_type_and_encoding(self):
        for xml in ("<!DOCTYPE rss>" + article(), '<!DOCTYPE rss [<!ENTITY abc "texto">]>' + article(),
                    ("<!DOCTYPE rss>" + article()).encode("utf-16"), "<rss>"):
            self.assertEqual(await collect(xml), [])
        self.assertEqual(await collect(article(), "text/html"), [])

    async def test_oversize_stops_reading(self):
        reads = []
        class Oversize(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"x" * MAX_BYTES
                yield b"x"
                reads.append("exceso")
        response = httpx.Response(200, stream=Oversize(), headers={"content-type": "application/xml"})
        self.assertEqual(await fetch_feed(FEED, httpx.MockTransport(lambda req: response)), [])
        self.assertTrue(response.is_closed)
        self.assertEqual(reads, [])

    async def test_dns_pinning_and_mixed_private_addresses(self):
        requested = []
        def handle(request):
            requested.append((request.url.host, request.headers["host"], request.extensions["sni_hostname"]))
            return httpx.Response(200, content=article(), headers={"content-type": "application/rss+xml"})
        client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        address = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        resolver = asyncio.get_running_loop()
        with patch.object(resolver, "getaddrinfo", return_value=[address]), patch(
            "app.integrations.rss_client.httpx.AsyncClient", return_value=client
        ):
            self.assertEqual(len(await fetch_feed(FEED)), 1)
        self.assertEqual(requested, [("93.184.216.34", "example.com", "example.com")])
        private = (*address[:4], ("10.0.0.1", 443))
        with patch.object(resolver, "getaddrinfo", return_value=[address, private]), patch(
            "app.integrations.rss_client.httpx.AsyncClient"
        ) as blocked:
            self.assertEqual(await fetch_feed(FEED), [])
            blocked.assert_not_called()

    async def test_atom(self):
        xml = f"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Parque</title>
            <link href="https://example.com/parque"/><published>{NOW.isoformat()}</published>
            <summary>Vecinos plantan árboles</summary></entry></feed>"""
        item, = await collect(xml, "application/atom+xml")
        self.assertEqual(item["source_url"], "https://example.com/parque")

    def test_feed_configuration(self):
        self.assertEqual(Settings(_env_file=None, news_rss_feeds=" ").news_rss_feeds, DEFAULT_NEWS_FEEDS)
        for value in ("http://example.com", "https://127.0.0.1", "https://user:pass@example.com",
                      ",".join([FEED] * 11)):
            with self.assertRaises(ValidationError):
                Settings(_env_file=None, news_rss_feeds=value)
