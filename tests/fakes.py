"""Fakes shared by test files. A file keeps its own fake when it behaves in a way only that file needs."""
from __future__ import annotations

import requests


class FakeResponse:
    """The parts of ``requests.Response`` the code reads. With no payload, ``.json()`` raises."""

    def __init__(self, status_code: int = 200, payload=None, text: str = "", headers=None) -> None:
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}
        self.url = ""
        self._payload = payload

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(response=self)

    def close(self) -> None:
        pass


class FakeMealie:
    """Recipes held by slug. Records every delete, and the last patch sent to each address."""

    base_url = "http://mealie.test/api"

    def __init__(self, recipes=()) -> None:
        self.recipes = {r["slug"]: r for r in recipes}
        self.deleted: list[str] = []
        self.patched: dict[str, dict] = {}

    def get_recipes(self, per_page: int = 1000):
        return [dict(r) for r in self.recipes.values()]

    def get_recipe(self, slug):
        return dict(self.recipes[slug])

    def recipe_exists(self, slug):
        return slug in self.recipes

    def delete_recipe(self, slug):
        self.deleted.append(slug)

    def patch_recipe(self, slug, payload):
        self.patched[slug] = payload

    def recipe_export_formats(self):
        return {}

    def get_recipe_image(self, recipe_id):
        return None
