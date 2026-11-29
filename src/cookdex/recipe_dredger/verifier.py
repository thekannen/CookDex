"""Recipe verification — checks whether a URL contains a real recipe."""

from __future__ import annotations

import json
import re
from typing import Any, Optional, Sequence, Tuple
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

try:
    from recipe_scrapers import scrape_html
except Exception:
    scrape_html = None  # type: ignore[assignment]

from ..url_security import request_with_url_validation, validate_service_url
from .language import detect_language_from_html
from .rate_limiter import read_capped
from .patterns import (
    BAD_KEYWORDS,
    HOW_TO_COOK_REGEX,
    LISTICLE_REGEX,
    LISTICLE_TITLE_REGEX,
    NON_RECIPE_DIGEST_REGEX,
    NON_RECIPE_EXTENSIONS,
    NON_RECIPE_PATH_HINTS,
    NUMBERED_COLLECTION_REGEX,
    RECIPE_CLASS_PATTERN,
    TRANSIENT_HTTP_CODES,
)


# A page the tag filter skipped. The run loop doesn't record these as
# rejects, since a later run with other tags may want the page.
TAG_FILTER_PREFIX = "Not tagged"
# A recipe page is well under this; anything bigger isn't read whole.
MAX_PAGE_BYTES = 5 * 1024 * 1024

# Fields of a Recipe's JSON-LD where sites say what kind of recipe it is.
_TAG_FIELDS = ("suitableForDiet", "recipeCategory", "recipeCuisine", "keywords")


def normalize_tag(value: Any) -> str:
    """Plain lowercase words for a tag: "GlutenFreeDiet" and the schema.org URL
    for it both become "gluten free", like "Gluten-Free" does."""
    text = str(value or "").strip()
    text = text.rsplit("/", 1)[-1]
    if text.endswith("Diet") and len(text) > len("Diet") and " " not in text:
        text = text[: -len("Diet")]
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)
    return " ".join(re.sub(r"[-_]+", " ", text).lower().split())


class RecipeVerifier:
    def __init__(
        self,
        session: requests.Session,
        target_language: str = "en",
        language_filter_enabled: bool = True,
        language_detection_strict: bool = True,
        language_min_confidence: float = 0.70,
        only_tags: Sequence[str] = (),
    ) -> None:
        self.session = session
        # Lowercased words a page's own recipe tags must include one of.
        self.only_tags = tuple(t for t in (normalize_tag(x) for x in only_tags) if t)
        self.target_language = target_language
        self.language_filter_enabled = language_filter_enabled
        self.language_detection_strict = language_detection_strict
        self.language_min_confidence = language_min_confidence

    def pre_filter_candidate(self, url: str) -> Optional[str]:
        try:
            parsed = urlparse(url)
            path = parsed.path.lower()

            if path.endswith(NON_RECIPE_EXTENSIONS):
                return "Non-HTML media URL"
            if any(marker in path for marker in NON_RECIPE_PATH_HINTS):
                return "Non-recipe path"
            if path in ("/blog", "/blog/"):
                return "Blog index path"
        except Exception:
            pass
        return None

    def is_paranoid_skip(self, url: str, soup: Optional[BeautifulSoup] = None) -> Optional[str]:
        try:
            path = urlparse(url).path
            slug = path.strip("/").split("/")[-1].lower()
            normalized_slug = re.sub(r"[-_]+", " ", slug)

            if HOW_TO_COOK_REGEX.search(normalized_slug):
                return "How-to article"
            if NON_RECIPE_DIGEST_REGEX.search(normalized_slug):
                return "Digest/non-recipe post"
            if LISTICLE_REGEX.search(normalized_slug) or NUMBERED_COLLECTION_REGEX.search(normalized_slug):
                return f"Listicle detected: {slug}"
            for keyword in BAD_KEYWORDS:
                if keyword in normalized_slug:
                    return f"Bad keyword: {keyword}"

            if soup:
                title = soup.title.string.lower() if soup.title and soup.title.string else ""
                if HOW_TO_COOK_REGEX.search(title):
                    return "How-to title"
                if NON_RECIPE_DIGEST_REGEX.search(title):
                    return "Digest/non-recipe title"
                if (
                    LISTICLE_TITLE_REGEX.search(title)
                    or NUMBERED_COLLECTION_REGEX.search(title)
                    or "best recipes" in title
                    or "top 10" in title
                ):
                    return "Listicle title"
        except Exception:
            pass
        return None

    def _is_recipe_type(self, value: Any) -> bool:
        if isinstance(value, str):
            return value.strip().lower() == "recipe"
        if isinstance(value, list):
            return any(self._is_recipe_type(item) for item in value)
        return False

    def _iter_json_ld_items(self, value: Any):
        if isinstance(value, dict):
            graph = value.get("@graph")
            if isinstance(graph, list):
                for entry in graph:
                    yield from self._iter_json_ld_items(entry)
            else:
                yield value
            return
        if isinstance(value, list):
            for entry in value:
                yield from self._iter_json_ld_items(entry)

    def _has_ingredients(self, value: Any) -> bool:
        if isinstance(value, str):
            return bool(value.strip())
        if isinstance(value, list):
            return any(isinstance(item, str) and item.strip() for item in value)
        return False

    def _has_instructions(self, value: Any) -> bool:
        if isinstance(value, str):
            return bool(value.strip())
        if isinstance(value, list):
            for item in value:
                if isinstance(item, str) and item.strip():
                    return True
                if isinstance(item, dict):
                    text = item.get("text")
                    if isinstance(text, str) and text.strip():
                        return True
                    nested = item.get("itemListElement")
                    if self._has_instructions(nested):
                        return True
        if isinstance(value, dict):
            text = value.get("text")
            if isinstance(text, str) and text.strip():
                return True
            nested = value.get("itemListElement")
            if self._has_instructions(nested):
                return True
        return False

    def _recipe_schema_signal(self, soup: BeautifulSoup) -> Tuple[bool, bool]:
        """Return (has_recipe_type, has_strong_recipe_payload)."""
        has_recipe_type = False
        strong_payload = False

        for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
            raw = script.string or script.get_text() or ""
            raw = raw.strip()
            if not raw:
                continue
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                continue

            for item in self._iter_json_ld_items(payload):
                if not isinstance(item, dict):
                    continue
                if not self._is_recipe_type(item.get("@type")):
                    continue
                has_recipe_type = True
                if self._has_ingredients(item.get("recipeIngredient")) or self._has_instructions(item.get("recipeInstructions")):
                    strong_payload = True
                    return has_recipe_type, strong_payload

        return has_recipe_type, strong_payload

    def page_tags(self, soup: BeautifulSoup) -> set[str]:
        """The tags a page's Recipe JSON-LD gives itself, normalized."""
        tags: set[str] = set()
        for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
            try:
                payload = json.loads((script.string or script.get_text() or "").strip())
            except json.JSONDecodeError:
                continue
            for item in self._iter_json_ld_items(payload):
                if not isinstance(item, dict) or not self._is_recipe_type(item.get("@type")):
                    continue
                for field in _TAG_FIELDS:
                    value = item.get(field)
                    values = value if isinstance(value, list) else [value]
                    for entry in values:
                        if isinstance(entry, dict):
                            entry = entry.get("name") or entry.get("@id")
                        if not isinstance(entry, str):
                            continue
                        # keywords is often one comma-separated string.
                        for part in entry.split(","):
                            tag = normalize_tag(part)
                            if tag:
                                tags.add(tag)
        return tags

    def tag_filter_skip(self, soup: BeautifulSoup) -> Optional[str]:
        """Why the tag filter skips this page, or None when it matches."""
        if not self.only_tags:
            return None
        tags = self.page_tags(soup)
        # Whole words, so "vegan" matches "vegan desserts" but not "veganish".
        if any(re.search(rf"\b{re.escape(wanted)}\b", tag) for wanted in self.only_tags for tag in tags):
            return None
        return f"{TAG_FILTER_PREFIX} {', '.join(self.only_tags)}"

    def _has_scraper_payload(self, value: Any) -> bool:
        if isinstance(value, str):
            return bool(value.strip())
        if isinstance(value, dict):
            return any(self._has_scraper_payload(item) for item in value.values())
        if isinstance(value, list):
            return any(self._has_scraper_payload(item) for item in value)
        return value is not None

    def _safe_scraper_method(self, scraper: Any, method_name: str) -> Any:
        method = getattr(scraper, method_name, None)
        if not callable(method):
            return None
        try:
            return method()
        except Exception:
            return None

    def _recipe_scraper_signal(self, html: str, url: str) -> bool:
        """Return True when recipe-scrapers finds usable recipe content."""
        if scrape_html is None:
            return False

        try:
            scraper = scrape_html(html, org_url=url, supported_only=False)
        except Exception:
            return False

        data: dict[str, Any] = {}
        to_json = getattr(scraper, "to_json", None)
        if callable(to_json):
            try:
                payload = to_json()
                if isinstance(payload, dict):
                    data = payload
            except Exception:
                data = {}

        for key in ("ingredients", "instructions", "instructions_list", "ingredient_groups"):
            if self._has_scraper_payload(data.get(key)):
                return True

        for method_name in ("ingredients", "instructions_list", "instructions"):
            if self._has_scraper_payload(self._safe_scraper_method(scraper, method_name)):
                return True

        return False

    def verify_recipe(self, url: str) -> Tuple[bool, Optional[str], bool]:
        """Verify whether a URL contains a real recipe.

        Returns (is_recipe, error_reason, is_transient_error).
        """
        pre_filtered_reason = self.pre_filter_candidate(url)
        if pre_filtered_reason:
            return False, pre_filtered_reason, False

        try:
            validate_service_url(url)
            response = request_with_url_validation(self.session, "GET", url, timeout=10, stream=True)
            if response.status_code != 200:
                response.close()
                # A 403 is usually the site blocking the crawler, not a verdict
                # on the page, so it isn't treated as a permanent rejection.
                is_transient = response.status_code in TRANSIENT_HTTP_CODES or response.status_code == 403
                return False, f"HTTP {response.status_code}", is_transient

            try:
                body = read_capped(response, MAX_PAGE_BYTES)
            except ValueError:
                return False, f"Page larger than {MAX_PAGE_BYTES // (1024 * 1024)} MB", False
            text = body.decode(response.encoding or "utf-8", errors="replace")
            soup = BeautifulSoup(body, "lxml")
            scraper_recipe_payload = self._recipe_scraper_signal(text, response.url or url)
            has_recipe_card = bool(soup.find(class_=RECIPE_CLASS_PATTERN))

            if not scraper_recipe_payload and not has_recipe_card:
                has_recipe_type, strong_recipe_payload = self._recipe_schema_signal(soup)
                if strong_recipe_payload:
                    scraper_recipe_payload = True

            if not scraper_recipe_payload and not has_recipe_card:
                if has_recipe_type:
                    return False, "Weak recipe schema", False
                return False, "No recipe detected", False

            if self.language_filter_enabled and self.target_language:
                detected_language, _source, _confidence = detect_language_from_html(
                    soup,
                    response_text=text,
                    min_confidence=self.language_min_confidence,
                )
                if detected_language and detected_language != self.target_language:
                    return False, f"Language mismatch: {detected_language}", False
                if self.language_detection_strict and not detected_language:
                    return False, "Language unknown", False

            skip_reason = self.is_paranoid_skip(url, soup) or self.tag_filter_skip(soup)
            if skip_reason:
                return False, skip_reason, False

            return True, None, False

        except requests.exceptions.Timeout as exc:
            return False, f"Timeout: {exc}", True
        except requests.exceptions.ConnectionError as exc:
            return False, f"Connection error: {exc}", True
        except (
            requests.exceptions.InvalidURL,
            requests.exceptions.MissingSchema,
            requests.exceptions.InvalidSchema,
            requests.exceptions.TooManyRedirects,
        ) as exc:
            # The URL itself is bad; asking again won't change that.
            return False, f"Request error: {exc}", False
        except requests.exceptions.RequestException as exc:
            return False, f"Request error: {exc}", True
        except ValueError as exc:
            return False, str(exc), False
        except Exception as exc:
            return False, f"Exception: {exc}", False
