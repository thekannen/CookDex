"""Recipe importer — sends verified URLs to the recipe manager for scraping."""

from __future__ import annotations

import logging
import threading
from typing import Optional, Set, Tuple

from ..providers import RecipeProvider
from .rate_limiter import RateLimiter
from .storage import DredgerStore
from .url_utils import canonicalize_url

logger = logging.getLogger("dredger")

# A big library's recipe list can take longer than one import is given.
SOURCE_LIST_RETRY_TIMEOUT = 180


class DuplicateCheckUnavailable(RuntimeError):
    """The library's recipe list couldn't be read, so an import could make a duplicate."""


class ImportManager:
    def __init__(
        self,
        provider: RecipeProvider,
        store: DredgerStore,
        rate_limiter: RateLimiter,
        dry_run: bool = True,
        precheck_duplicates: bool = True,
    ) -> None:
        # The provider's client should not retry by itself: a failed import
        # goes to the dredger's own retry queue, which spaces attempts out
        # across runs (see build_import_provider).
        self.provider = provider
        self.store = store
        self.rate_limiter = rate_limiter
        self.dry_run = dry_run
        self.precheck_duplicates = precheck_duplicates

        self._known_source_urls: Set[str] = set()
        self._source_index_loaded = False
        self._source_lock = threading.Lock()

    def _read_sources_slowly(self) -> list[str]:
        """The source list again, with more time to answer than an import gets."""
        client = getattr(self.provider, "client", None)
        before = getattr(client, "timeout_seconds", None)
        if before is None:
            return self.provider.recipe_source_urls()
        # Only read while the source lock is held, before any import uses the client.
        client.timeout_seconds = max(before, SOURCE_LIST_RETRY_TIMEOUT)
        try:
            return self.provider.recipe_source_urls()
        finally:
            client.timeout_seconds = before

    def load_source_index(self) -> None:
        """Read the source URL of every recipe in the library, once.

        Tried a second time with a longer wait; raises DuplicateCheckUnavailable
        when that fails too, since importing without it can make duplicates.
        """
        if not self.precheck_duplicates:
            return
        with self._source_lock:
            if self._source_index_loaded:
                return
            try:
                sources = self.provider.recipe_source_urls()
            except Exception as exc:
                logger.warning(f"Couldn't read the recipe list to check for duplicates ({exc}); trying once more")
                try:
                    sources = self._read_sources_slowly()
                except Exception as again:
                    raise DuplicateCheckUnavailable(
                        f"Couldn't read Mealie's recipe list to check for duplicates: {again}"
                    ) from again
            self._known_source_urls = {canonical for canonical in map(canonicalize_url, sources) if canonical}
            self._source_index_loaded = True
        logger.debug(f"Duplicate precheck index loaded: {len(self._known_source_urls)} entries")

    def _is_duplicate_source(self, url: str) -> bool:
        self.load_source_index()  # nothing to load when the precheck is off
        canonical = canonicalize_url(url)
        with self._source_lock:
            if canonical and canonical in self._known_source_urls:
                logger.debug(f"Duplicate source URL, skipping: {url}")
                return True
        return False

    def _remember(self, url: str) -> None:
        canonical = canonicalize_url(url)
        if canonical:
            with self._source_lock:
                self._known_source_urls.add(canonical)

    def import_recipe(self, url: str) -> Tuple[bool, Optional[str], bool]:
        """Import a recipe URL.

        Returns (success, error_message, is_transient_error).
        """
        if self.dry_run:
            # The run read the source list before starting, or turned the
            # check off when it couldn't; a preview never stops over it.
            try:
                if self._is_duplicate_source(url):
                    return False, "duplicate", False
            except DuplicateCheckUnavailable:
                pass
            logger.debug(f"[DRY RUN] Would import: {url}")
            return True, None, False

        try:
            if self._is_duplicate_source(url):
                return False, "duplicate", False
            outcome = self.provider.import_recipe_url(url)
        except DuplicateCheckUnavailable as exc:
            return False, str(exc), True  # never imported unchecked; tried again later
        except Exception as exc:
            return False, str(exc), False

        if outcome.imported:
            self._remember(url)
            logger.debug(f"Imported: {url}")
            return True, None, False
        if outcome.duplicate:
            self._remember(url)
            logger.debug(f"Duplicate (already in the library): {url}")
            return False, "duplicate", False
        return False, outcome.error, outcome.retry_later


def build_import_provider(env: dict[str, str], import_timeout: int = 20) -> RecipeProvider:
    """The configured backend, with a client that doesn't retry on its own."""
    from ..providers import get_provider

    return get_provider(env, retries=0, timeout_seconds=import_timeout)
