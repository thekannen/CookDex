"""Discover: no import without the duplicate check, depth after known URLs, capped page reads."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from cookdex.providers import ImportOutcome
from cookdex.recipe_dredger import __main__ as dredger_main
from cookdex.recipe_dredger import verifier as verifier_module
from cookdex.recipe_dredger.crawler import RecipeCandidate
from cookdex.recipe_dredger.importer import SOURCE_LIST_RETRY_TIMEOUT, ImportManager
from cookdex.recipe_dredger.verifier import RecipeVerifier
from tests.test_dredger import (
    _dredger_args,
    _fake_getaddrinfo,
    _FakeResponse,
    _FakeSession,
    _NoopRateLimiter,
    _OneUrlCrawler,
    _patch_dredger_runtime,
    _RecipeVerifier,
    store,  # noqa: F401 - fixture
)


class _Provider:
    """Reads the source list with ``answers`` in turn; records imports."""

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.client = SimpleNamespace(timeout_seconds=20)
        self.timeouts: list[int] = []
        self.imported: list[str] = []

    def health(self):
        return None

    def recipe_source_urls(self):
        self.timeouts.append(self.client.timeout_seconds)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def import_recipe_url(self, url):
        self.imported.append(url)
        return ImportOutcome(imported=True)


def _manager(provider, store):  # noqa: F811
    return ImportManager(provider, store=store, rate_limiter=_NoopRateLimiter(), dry_run=False)


def test_the_source_list_is_read_again_with_a_longer_wait(store):  # noqa: F811
    provider = _Provider(TimeoutError("read timed out"), ["https://example.com/soup"])
    manager = _manager(provider, store)
    assert manager.import_recipe("https://example.com/soup") == (False, "duplicate", False)
    assert provider.timeouts == [20, SOURCE_LIST_RETRY_TIMEOUT]
    assert provider.client.timeout_seconds == 20
    assert provider.imported == []


def test_no_import_without_the_duplicate_check(store):  # noqa: F811
    provider = _Provider(TimeoutError("slow"), TimeoutError("still slow"))
    ok, error, transient = _manager(provider, store).import_recipe("https://example.com/soup")
    assert (ok, transient) == (False, True)
    assert "check for duplicates" in error
    assert provider.imported == []


def test_the_run_stops_when_it_cant_check_for_duplicates(store, monkeypatch):  # noqa: F811
    store.add_site("https://example.com")
    store.add_retry("https://example.com/queued", "Timeout")
    _patch_dredger_runtime(monkeypatch, store, _RecipeVerifier)
    provider = _Provider(TimeoutError("slow"), TimeoutError("still slow"))
    monkeypatch.setattr(dredger_main, "ImportManager", ImportManager)
    monkeypatch.setattr(dredger_main, "build_import_provider", lambda _env: provider)

    assert dredger_main.run(_dredger_args(dry_run=False)) == 1
    assert provider.imported == []
    assert store.retry_count() == 1


def test_depth_counts_only_urls_not_seen_before(store, monkeypatch):  # noqa: F811
    store.add_site("https://example.com")
    for n in range(3):
        store.add_imported(f"https://example.com/recipe-{n}")

    class Crawler:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def get_urls_for_site(self, site_url, force_refresh=False):
            return [RecipeCandidate(url=f"https://example.com/recipe-{n}") for n in range(6)]

    seen: list[str] = []

    class Importer:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def load_source_index(self, **_kwargs):
            pass

        def import_recipe(self, url):
            seen.append(url)
            return True, None, False

    _patch_dredger_runtime(monkeypatch, store, _RecipeVerifier)
    monkeypatch.setattr(dredger_main, "SitemapCrawler", Crawler)
    monkeypatch.setattr(dredger_main, "ImportManager", Importer)

    assert dredger_main.run(_dredger_args(dry_run=False, limit=10, depth=2)) == 0
    assert len(seen) == 2
    assert all(url.rsplit("-", 1)[1] in {"3", "4", "5"} for url in seen)


def test_a_page_too_big_is_not_read_whole(monkeypatch):
    monkeypatch.setattr("cookdex.url_security.socket.getaddrinfo", _fake_getaddrinfo)
    monkeypatch.setattr(verifier_module, "MAX_PAGE_BYTES", 1024)
    page = _FakeResponse(200, "<html>" + "x" * 4096 + "</html>", url="https://example.com/soup")
    ok, error, transient = RecipeVerifier(_FakeSession(page), language_filter_enabled=False).verify_recipe(
        "https://example.com/soup"
    )
    assert (ok, transient) == (False, False)
    assert error.startswith("Page larger than")



def _preview_found(store, monkeypatch, provider):  # noqa: F811
    """Run a preview over one site with one recipe page; return what it lists."""
    if not store.get_enabled_sites():
        store.add_site("https://example.com")
    _patch_dredger_runtime(monkeypatch, store, _RecipeVerifier)
    monkeypatch.setattr(dredger_main, "ImportManager", ImportManager)
    monkeypatch.setattr(dredger_main, "build_import_provider", lambda _env: provider)
    listed: list[dict] = []
    monkeypatch.setattr(dredger_main, "emit_items", lambda _kind, items: listed.extend(items))
    assert dredger_main.run(_dredger_args(dry_run=True)) == 0
    return [item["url"] for item in listed]


def test_a_preview_doesnt_list_recipes_already_in_mealie(store, monkeypatch):  # noqa: F811
    """#241: a live run skips them, so the preview must too."""
    assert _preview_found(store, monkeypatch, _Provider([])) == ["https://example.com/recipe"]
    provider = _Provider(["https://example.com/recipe"])
    assert _preview_found(store, monkeypatch, provider) == []
    assert provider.imported == []
    # A preview writes nothing to Discover's own records either.
    assert (store.imported_count(), store.rejected_count(), store.retry_count()) == (0, 0, 0)


def test_a_preview_still_runs_when_mealie_cant_be_read(store, monkeypatch, capsys):  # noqa: F811
    provider = _Provider(TimeoutError("slow"), TimeoutError("still slow"))
    assert _preview_found(store, monkeypatch, provider) == ["https://example.com/recipe"]
    assert "may list recipes that are already in Mealie" in capsys.readouterr().out
    assert provider.timeouts == [20]  # a preview doesn't wait out the slow retry
    assert provider.imported == []


class _StallingPage(_FakeResponse):
    """A page whose body stops arriving partway, as urllib3 reports it."""

    @property
    def raw(self):
        import urllib3

        class _Raw:
            def read(self, amount=None, decode_content=False):
                raise urllib3.exceptions.ReadTimeoutError(None, "https://example.com/soup", "Read timed out.")

        return _Raw()


def test_a_stalled_download_is_tried_again_not_rejected(monkeypatch):
    """R5: the urllib3 error reached the catch-all and the page was rejected for good."""
    monkeypatch.setattr("cookdex.url_security.socket.getaddrinfo", _fake_getaddrinfo)
    page = _StallingPage(200, "", url="https://example.com/soup")
    ok, error, transient = RecipeVerifier(_FakeSession(page), language_filter_enabled=False).verify_recipe(
        "https://example.com/soup"
    )
    assert (ok, transient) == (False, True)
    assert "stopped arriving" in error


def test_an_unknown_charset_still_reads_the_page(monkeypatch):
    monkeypatch.setattr("cookdex.url_security.socket.getaddrinfo", _fake_getaddrinfo)
    page = _FakeResponse(200, "<html><body><div class='wprm-recipe'>Soup</div></body></html>", url="https://example.com/soup")
    page.encoding = "x-made-up-charset"
    _ok, error, _transient = RecipeVerifier(_FakeSession(page), language_filter_enabled=False).verify_recipe(
        "https://example.com/soup"
    )
    assert not str(error or "").startswith("Exception:")


@pytest.mark.parametrize("live", [False, True])
def test_a_preview_finds_recipes_but_imports_and_records_nothing(store, monkeypatch, capsys, live):  # noqa: F811
    """The whole command, as the web UI runs it: found, rejected and failing pages, new and queued for retry."""
    site = "https://example.com"
    answers = {"soup": (True, None, False), "about": (False, "Not a recipe", False), "slow": (False, "Timeout", True)}

    class Crawler(_OneUrlCrawler):
        def get_urls_for_site(self, _site, force_refresh=False):
            return [RecipeCandidate(url=f"{site}/{page}") for page in answers]

    class Verifier(_RecipeVerifier):
        def verify_recipe(self, url):
            return answers[url.rsplit("/", 1)[1].removeprefix("queued-")]

    def recorded():
        return store.known_urls(), store.get_retry_queue(), store.imported_count(), store.rejected_count()

    store.add_site(site)
    for page in answers:
        store.add_retry(f"{site}/queued-{page}", "Timeout")
    before = recorded()
    _patch_dredger_runtime(monkeypatch, store, Verifier)
    provider = _Provider([])
    monkeypatch.setattr(dredger_main, "SitemapCrawler", Crawler)
    monkeypatch.setattr(dredger_main, "ImportManager", ImportManager)
    monkeypatch.setattr(dredger_main, "build_import_provider", lambda _env: provider)
    monkeypatch.setenv("DRY_RUN", "false" if live else "true")
    monkeypatch.setattr("sys.argv", ["recipe_dredger", "--workers", "1"])

    with pytest.raises(SystemExit) as done:
        dredger_main.main()

    assert done.value.code == 0
    assert f"Dredge complete — 2 {'imported' if live else 'found'}, 1 rejected" in capsys.readouterr().out
    assert sorted(provider.imported) == ([f"{site}/queued-soup", f"{site}/soup"] if live else [])
    assert (recorded() == before) is not live
