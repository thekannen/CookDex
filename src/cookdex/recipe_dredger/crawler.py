"""Sitemap crawler — discovers recipe URLs from site sitemaps."""

from __future__ import annotations

import logging
import re
import zlib
from typing import List, Optional
from urllib import robotparser
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

from ..url_security import request_with_url_validation, validate_service_url
from .rate_limiter import read_capped, read_robots_txt
from .models import RecipeCandidate
from .storage import DredgerStore

logger = logging.getLogger("dredger")

# Sitemaps are capped at 50 MB uncompressed by the sitemaps protocol.
MAX_SITEMAP_BYTES = 50 * 1024 * 1024
# Sub-sitemaps read per index: a few for a whole site, more for a section,
# whose pages may be spread through the site's sitemaps.
SUB_SITEMAPS = 3
SECTION_SUB_SITEMAPS = 10


def _site_root(site_url: str) -> str:
    """The scheme and host of a source address: where robots.txt lives."""
    parts = urlsplit(site_url)
    return f"{parts.scheme}://{parts.netloc}"


def _site_path(site_url: str) -> str:
    """The section a source points at, such as ``/recipes``, or "" for a whole site."""
    return urlsplit(site_url).path.rstrip("/")


def _host(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _in_section(url: str, site_url: str) -> bool:
    """Whether ``url`` sits under the section of the site that ``site_url`` names."""
    section = _site_path(site_url)
    if _host(url) != _host(site_url):
        return False
    path = urlsplit(url).path
    return path == section or path.startswith(f"{section}/")


def _sitemap_body(content: bytes) -> bytes:
    """The sitemap's XML, gunzipped when it was served as .xml.gz."""
    if not content.startswith(b"\x1f\x8b"):
        return content
    inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
    body = inflater.decompress(content, MAX_SITEMAP_BYTES)
    if inflater.unconsumed_tail:
        raise ValueError(f"gzip sitemap is larger than {MAX_SITEMAP_BYTES} bytes uncompressed")
    return body


class SitemapCrawler:
    def __init__(self, session: requests.Session, store: Optional[DredgerStore],
                 cache_expiry_days: int = 7) -> None:
        self.session = session
        self.store = store
        self.cache_expiry_days = cache_expiry_days
        self.last_error = ""

    def _sitemaps_from_robots(self, base_url: str) -> List[str]:
        robots_url = f"{base_url.rstrip('/')}/robots.txt"
        try:
            text = read_robots_txt(self.session, robots_url)
            if text is None:
                return []

            parser = robotparser.RobotFileParser(robots_url)
            parser.parse(text.splitlines())
            return parser.site_maps() or []
        except Exception:
            return []

    def find_sitemap(self, base_url: str) -> Optional[str]:
        normalized_base = base_url.rstrip("/")
        # robots.txt only ever lives at the root of a host, even when the
        # source points at a section such as /recipes.
        root = _site_root(normalized_base)
        # A Google News sitemap only lists the last few days of posts, so it
        # is tried after the site's full sitemaps.
        robots_sitemaps = sorted(self._sitemaps_from_robots(root), key=lambda url: "news" in url.lower())
        for sitemap in robots_sitemaps:
            try:
                sitemap_url = urljoin(f"{root}/", sitemap.strip())
                return validate_service_url(sitemap_url)
            except Exception:
                continue

        names = ["sitemap_index.xml", "sitemap.xml", "wp-sitemap.xml", "post-sitemap.xml", "recipe-sitemap.xml"]
        bases = [normalized_base] if normalized_base == root else [normalized_base, root]
        candidates = [f"{base}/{name}" for base in bases for name in names]

        for url in candidates:
            try:
                response = request_with_url_validation(self.session, "HEAD", url, timeout=5)
                if response.status_code == 200:
                    return response.url
                if response.status_code in [405, 501]:
                    fallback = request_with_url_validation(self.session, "GET", url, timeout=5, stream=True)
                    fallback.close()
                    if fallback.status_code == 200:
                        return fallback.url
            except Exception:
                pass

        return None

    def fetch_sitemap_urls(self, url: str, depth: int = 0) -> List[str]:
        return self._collect_sitemap_urls(url, depth, failures=[])

    def _collect_sitemap_urls(self, url: str, depth: int, failures: List[str], section: str = "") -> List[str]:
        """URLs from a sitemap or sitemap index. Sitemaps that couldn't be
        fetched or read are added to ``failures``, so a partial or empty
        result from a bad fetch isn't mistaken for the site's real list."""
        if depth > 2:
            return []

        try:
            response = request_with_url_validation(self.session, "GET", url, timeout=10, stream=True)
            if response.status_code != 200:
                response.close()
                failures.append(url)
                return []

            soup = BeautifulSoup(_sitemap_body(read_capped(response, MAX_SITEMAP_BYTES)), "xml")
            all_urls: List[str] = []

            if soup.find("sitemap"):
                sub_maps: list[str] = []
                for sitemap_tag in soup.find_all("sitemap"):
                    loc_tag = sitemap_tag.find("loc", recursive=False)
                    if loc_tag and loc_tag.text:
                        sub_maps.append(loc_tag.text.strip())

                # Sub-sitemaps named for the section first: /the-nosher -> nosher-sitemap.xml.
                words = [w for w in re.split(r"[^a-z0-9]+", section.rsplit("/", 1)[-1].lower()) if len(w) > 3]
                targets = [s for s in sub_maps if any(w in s.rsplit("/", 1)[-1].lower() for w in words)]
                if not targets:
                    targets = [s for s in sub_maps if "post" in s or "recipe" in s]
                if not targets:
                    targets = sub_maps

                limit = SECTION_SUB_SITEMAPS if section else SUB_SITEMAPS
                for sub_map in targets[:limit]:
                    all_urls.extend(self._collect_sitemap_urls(sub_map, depth + 1, failures, section))
                return all_urls

            if soup.find("url"):
                for url_tag in soup.find_all("url"):
                    loc_tag = url_tag.find("loc", recursive=False)
                    if not loc_tag or not loc_tag.text:
                        continue
                    loc = loc_tag.text.strip()
                    if loc.startswith("http://") or loc.startswith("https://"):
                        try:
                            all_urls.append(validate_service_url(loc))
                        except ValueError:
                            continue
                return all_urls

            return []

        except Exception as exc:
            logger.warning(f"Sitemap parse error {url}: {exc}")
            failures.append(url)
            return []

    def get_urls_for_site(self, site_url: str, force_refresh: bool = False) -> List[RecipeCandidate]:
        self.last_error = ""
        if not force_refresh:
            cached = self.store.get_cached_sitemap(site_url, self.cache_expiry_days)
            if cached:
                return [RecipeCandidate(url=url) for url in cached["urls"]]

        sitemap_url = self.find_sitemap(site_url)
        if not sitemap_url:
            self.last_error = "Couldn't find an accessible sitemap. Check the source address and whether the site allows crawling."
            return []

        failures: List[str] = []
        section = _site_path(site_url)
        urls = self._collect_sitemap_urls(sitemap_url, 0, failures, section)
        if section:
            # A source like example.com/recipes means just that section, but
            # the site's sitemap usually lists every page it has. Only the
            # section is visited, even if that leaves nothing.
            urls = [url for url in urls if _in_section(url, site_url)]
            if not urls and not failures:
                self.last_error = (
                    f"None of the pages in this site's sitemap are under {section}. "
                    "Check the source address, or add the whole site instead."
                )
                return []
        if failures:
            self.last_error = "One or more sitemaps couldn't be read. This source was only partly checked; try again later."
        # Only a complete, non-empty list is cached: caching a failed fetch
        # would hide the site's recipes until the cache expires.
        if urls and not failures:
            self.store.cache_sitemap(site_url, sitemap_url, urls)
        return [RecipeCandidate(url=url) for url in urls]
