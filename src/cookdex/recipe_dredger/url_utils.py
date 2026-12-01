from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from w3lib.url import canonicalize_url as _w3lib_canonicalize_url

TRACKING_QUERY_KEYS = {
    "fbclid",
    "gclid",
    "igshid",
    "mc_cid",
    "mc_eid",
    "ref",
    "ref_src",
    "ref_url",
    "s",
    "spm",
}


# Keys that can name the recipe itself (a WordPress search page, ?s=lasagna),
# so recipe dedup keeps them even though Discover treats them as noise.
_CONTENT_QUERY_KEYS = {"s"}


def host_key(url: str) -> str:
    """A URL's host in lower case without ``www.``, or "" when it names none."""
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def with_scheme(url: str) -> str:
    """A site address as typed, given ``https://`` when it names no scheme."""
    return url if "://" in url else f"https://{url}"


def canonicalize_url(url: str | None, *, for_dedup: bool = False) -> str:
    """One key per page, for Discover's known-URL checks and recipe dedup.

    With *for_dedup*, only http(s) URLs with a host get a key ("" otherwise,
    so free text like "Grandma" never groups), and the fragment and ``s``
    query key are kept: ``post#chili`` and ``post#cornbread`` are different
    recipes on one page.
    """
    raw = (url or "").strip()
    if not raw:
        return ""

    try:
        parts = urlsplit(raw)
    except Exception:
        return "" if for_dedup else raw.lower()

    if not parts.scheme or not parts.netloc:
        return "" if for_dedup else raw.lower()
    if for_dedup and parts.scheme.lower() not in ("http", "https"):
        return ""

    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]

    path = parts.path or "/"
    path = re.sub(r"/+", "/", path)
    if path != "/" and path.endswith("/"):
        path = path[:-1]

    filtered_query: list[tuple[str, str]] = []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        lowered = key.lower()
        if lowered.startswith("utm_") or lowered in TRACKING_QUERY_KEYS:
            if not (for_dedup and lowered in _CONTENT_QUERY_KEYS):
                continue
        filtered_query.append((key, value))
    filtered_query.sort()
    query = urlencode(filtered_query, doseq=True)
    fragment = parts.fragment if for_dedup else ""
    normalized = urlunsplit((scheme, netloc, path, query, fragment))
    return _w3lib_canonicalize_url(normalized, keep_blank_values=True, keep_fragments=for_dedup)
