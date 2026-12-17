"""
Read news from an ordinary web page (e.g. https://www.arsenal.com/news/all/1) when
there's no working RSS feed.

How it finds articles, without depending on the exact page layout:
  1. Collect every link on the listing page (and article-looking URLs inside the page's
     embedded data, for sites that build the list with JavaScript).
  2. Keep links on the same site, under the same first path segment as the listing
     page (/news/...), whose last part looks like an article slug (words-with-hyphens).
     Section pages such as /news/all/1 or /news/men are left out.
  3. For each *new* article, open the article page and read its proper headline and
     publish time from standard tags (og:title, article:published_time, JSON-LD, <time>).
"""
from __future__ import annotations

import html as htmllib
import json
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests

HEADERS = {
    # A normal browser identity: many club sites turn away unknown robots.
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-GB,en;q=0.9",
}
SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+){2,}$")   # at least three words: "saka-signs-new-deal"
SPACE = re.compile(r"\s+")


class FetchError(Exception):
    pass


def get(url: str) -> requests.Response:
    try:
        r = requests.get(url, headers=HEADERS, timeout=30)
    except requests.RequestException as e:
        raise FetchError(f"couldn't reach {urlsplit(url).netloc} ({type(e).__name__})") from None
    if r.status_code in (401, 403, 429):
        raise FetchError(f"{urlsplit(url).netloc} refused the request (HTTP {r.status_code}). "
                         "The site may be blocking automated visits.")
    if r.status_code != 200:
        raise FetchError(f"{urlsplit(url).netloc} answered HTTP {r.status_code}")
    return r


def looks_like_html(content: bytes, content_type: str = "") -> bool:
    if "html" in content_type.lower():
        return True
    head = content[:600].lower()
    return b"<html" in head or b"<!doctype html" in head


class _Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []   # (href, text)
        self._stack: list[list] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            a = dict(attrs)
            self._stack.append([a.get("href") or "", [], a.get("title") or a.get("aria-label") or ""])
        elif self._stack:
            self._stack[-1][1].append(" ")  # keep text from separate elements apart

    def handle_data(self, data):
        if self._stack:
            self._stack[-1][1].append(data)

    def handle_endtag(self, tag):
        if tag != "a" and self._stack:
            self._stack[-1][1].append(" ")
        if tag == "a" and self._stack:
            href, parts, label = self._stack.pop()
            text = SPACE.sub(" ", "".join(parts)).strip() or label.strip()
            self.links.append((href, text))


def _normal(url: str) -> str:
    s = urlsplit(url)
    return urlunsplit((s.scheme or "https", s.netloc.lower(), s.path.rstrip("/"), "", ""))


def is_article(url: str, listing_url: str) -> bool:
    u, l = urlsplit(url), urlsplit(listing_url)
    if u.netloc.lower().removeprefix("www.") != l.netloc.lower().removeprefix("www."):
        return False
    useg = [p for p in u.path.split("/") if p]
    lseg = [p for p in l.path.split("/") if p]
    if len(useg) < 2 or (lseg and useg[0] != lseg[0]):
        return False
    return bool(SLUG.match(useg[-1])) and _normal(url) != _normal(listing_url)


def tidy_title(t: str) -> str:
    t = SPACE.sub(" ", htmllib.unescape(t or "")).strip()
    return re.sub(r"\s*[|–-]\s*(arsenal(\.com)?|arsenal fc)\s*$", "", t, flags=re.I).strip()


def parse_listing(html: str, listing_url: str) -> list[dict]:
    """Articles on a listing page, in page order (usually newest first)."""
    p = _Links()
    try:
        p.feed(html)
    except Exception:  # badly formed HTML: fall back to the URL scan below
        pass
    found: dict[str, str] = {}
    for href, text in p.links:
        url = _normal(urljoin(listing_url, href))
        if is_article(url, listing_url):
            if url not in found or (len(text) > len(found[url]) and len(text) < 220):
                found[url] = text
    # Links built by JavaScript: look for article paths inside the page's data
    first = ([s for s in urlsplit(listing_url).path.split("/") if s] or [""])[0]
    if first:
        for m in re.finditer(rf'(?:https?:\\?/\\?/[^"\'\s<>]+)?\\?/{re.escape(first)}\\?/[a-z0-9][a-z0-9-]+', html):
            url = _normal(urljoin(listing_url, m.group(0).replace("\\/", "/")))
            if is_article(url, listing_url) and url not in found:
                found[url] = ""
    return [{"id": url, "link": url, "title": tidy_title(text)} for url, text in found.items()]


META_TAG = re.compile(r"<meta\b[^>]*>", re.I)
META_ATTR = re.compile(r"""([a-z:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.I)


def _meta(html: str, *names: str) -> str | None:
    """content of the first <meta> tag whose property/name/itemprop is one of names.
    Reads tag by tag (no regex can run across the whole page), so big pages stay fast,
    and content may contain the other kind of quote (e.g. an apostrophe)."""
    found: dict[str, str] = {}
    wanted = {n.lower() for n in names}
    for tag in META_TAG.finditer(html):
        attrs = {m.group(1).lower(): m.group(2) if m.group(2) is not None else m.group(3)
                 for m in META_ATTR.finditer(tag.group(0))}
        key = (attrs.get("property") or attrs.get("name") or attrs.get("itemprop") or "").lower()
        if key in wanted and key not in found and (attrs.get("content") or "").strip():
            found[key] = htmllib.unescape(attrs["content"]).strip()
    for n in names:
        if n.lower() in found:
            return found[n.lower()]
    return None


def _parse_date(s: str | None) -> datetime | None:
    if not s:
        return None
    s = s.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def article_details(url: str) -> dict:
    """Headline, publish time and site name from an article page (best effort)."""
    html = get(url).text
    title = _meta(html, "og:title", "twitter:title")
    published = _parse_date(_meta(html, "article:published_time", "datePublished", "og:updated_time"))
    for block in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', html, re.S | re.I):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        for obj in data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []:
            if isinstance(obj, dict):
                title = title or obj.get("headline")
                published = published or _parse_date(obj.get("datePublished"))
    if not published:
        m = re.search(r'<time[^>]+datetime=["\']([^"\']+)', html, re.I)
        published = _parse_date(m.group(1)) if m else None
    if not title:
        m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
        title = m.group(1) if m else None
    site = _meta(html, "og:site_name")
    description = _meta(html, "og:description", "description", "twitter:description") or ""
    image = _meta(html, "og:image", "twitter:image") or ""
    return {"title": tidy_title(title or ""), "published": published, "site": site,
            "description": description.strip(), "image": image.strip()}


def site_label(url: str) -> str:
    host = urlsplit(url).netloc.lower().removeprefix("www.")
    return host[:1].upper() + host[1:]
