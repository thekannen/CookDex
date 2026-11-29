"""Mealie client hardening: no replayed POSTs, de-duplicated pages, next links."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests

from cookdex.api_client import MealieApiClient, collect_pages


class _FakeMealie:
    """A tiny HTTP server on 127.0.0.1 that answers 502 to the first request of each method."""

    def __init__(self) -> None:
        self.seen: list[str] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                return None

            def _answer(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                fake.seen.append(self.command)
                status = 502 if fake.seen.count(self.command) == 1 else 200
                body = json.dumps({"id": "r1", "slug": "soup"}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = do_PATCH = _answer

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/api"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> "_FakeMealie":
        self.thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self.server.shutdown()
        self.server.server_close()


def test_a_post_answered_502_is_not_replayed() -> None:
    """T12 / D7: Mealie may have done the POST already; sending it again duplicates it."""
    with _FakeMealie() as mealie:
        client = MealieApiClient(mealie.url, "token", retries=3, backoff_seconds=0)
        with pytest.raises(requests.HTTPError) as exc_info:
            client.request_json("POST", "/recipes", json={"name": "Soup"})
        assert exc_info.value.response.status_code == 502
    assert mealie.seen.count("POST") == 1


def test_idempotent_methods_are_still_retried_on_502() -> None:
    with _FakeMealie() as mealie:
        client = MealieApiClient(mealie.url, "token", retries=3, backoff_seconds=0)
        assert client.get_recipe("soup")["slug"] == "soup"
        client.patch_recipe("soup", {"name": "Soup"})
    assert mealie.seen.count("GET") == 2
    assert mealie.seen.count("PATCH") == 2


def test_post_is_still_retried_when_the_connection_never_opened() -> None:
    retry = MealieApiClient("http://127.0.0.1:1/api", "token", retries=3)._build_retry_policy()
    assert "POST" not in retry.allowed_methods
    assert retry.connect >= 1  # urllib3 retries a failed connect for any method


def test_a_row_repeated_across_pages_is_listed_once() -> None:
    """D2: Mealie's recipe order has no tiebreaker, so a row can show up on two pages."""
    pages = {
        "http://m/api/recipes?page=1": {"items": [{"id": "a", "slug": "a"}, {"id": "b", "slug": "b"}], "next": "/recipes?page=2"},
        "http://m/api/recipes?page=2": {"items": [{"id": "b", "slug": "b"}, {"id": "c", "slug": "c"}], "next": None},
    }
    items = collect_pages(pages.__getitem__, "http://m/api/recipes?page=1")
    assert [item["id"] for item in items] == ["a", "b", "c"]


def test_items_without_an_id_are_matched_by_slug_and_others_kept() -> None:
    pages = {
        "http://m/api/x?page=1": {"items": [{"slug": "s"}, {"name": "no key"}], "next": "/x?page=2"},
        "http://m/api/x?page=2": {"items": [{"slug": "s"}, {"name": "no key"}], "next": None},
    }
    items = collect_pages(pages.__getitem__, "http://m/api/x?page=1")
    assert items == [{"slug": "s"}, {"name": "no key"}, {"name": "no key"}]


def test_a_next_link_on_another_host_is_asked_of_this_host() -> None:
    """S4: every page carries the bearer token, so it must not go to a host Mealie names."""
    resolved = MealieApiClient._resolve_next_url(
        "http://mealie:9000/api/recipes?page=1&perPage=50",
        "http://evil.example/api/recipes?page=2&perPage=50",
    )
    assert resolved == "http://mealie:9000/api/recipes?page=2&perPage=50"


def test_a_next_link_keeps_the_scheme_in_use() -> None:
    """An http:// link from an https Mealie must not send the token in clear."""
    resolved = MealieApiClient._resolve_next_url(
        "https://mealie.example/mealie/api/recipes?page=1",
        "http://mealie.example/mealie/api/recipes?page=2",
    )
    assert resolved == "https://mealie.example/mealie/api/recipes?page=2"
