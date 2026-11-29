"""Re-import must not wipe or shrink a recipe on a bad scrape, and must honour the kept list (B7, D13, B31)."""
from __future__ import annotations

import json
import threading
from typing import Any

import pytest

from cookdex.recipe_reimporter import RecipeReimporter

ORIGINAL = {
    "id": "r1",
    "name": "Cake",
    "recipeIngredient": [{"note": f"ingredient {i}"} for i in range(6)],
    "recipeInstructions": [{"text": f"step {i}"} for i in range(4)],
}


class _Client:
    def __init__(self, scrape: Any, recipes=None) -> None:
        self.scrape = scrape
        self.recipes = recipes or [{"slug": "cake", "name": "Cake", "orgURL": "https://ex.com/cake"}]
        self.patches: dict[str, dict] = {}

    def get_recipes(self):
        return list(self.recipes)

    def request_json(self, *_args, **_kwargs):
        return self.scrape

    def get_recipe(self, _slug):
        return dict(ORIGINAL)

    def patch_recipe(self, slug, patch):
        self.patches[slug] = patch


def _run(tmp_path, client, **kwargs):
    reimporter = RecipeReimporter(client, dry_run=False, delay=0, report_file=tmp_path / "r.json", **kwargs)
    return reimporter, reimporter.run()


@pytest.mark.parametrize("scrape", [None, [], "oops", {}, {"description": "Just a page", "ingredients": [], "instructions": ""}])
def test_empty_scrape_is_not_patched_or_checkpointed(tmp_path, scrape):
    client = _Client(scrape)
    reimporter, report = _run(tmp_path, client)
    assert client.patches == {}
    assert report["summary"]["reimported"] == 0
    assert report["summary"]["skipped"] == 1
    assert "no ingredients or steps" in report["actions"][0]["reason"]
    assert json.loads(reimporter.checkpoint_file.read_text())["completed_slugs"] == []


def test_ingredients_without_steps_keeps_the_steps(tmp_path):
    client = _Client({"ingredients": [f"new {i}" for i in range(6)]})
    _, report = _run(tmp_path, client)
    assert report["summary"]["reimported"] == 1
    assert "recipeInstructions" not in client.patches["cake"]
    assert len(client.patches["cake"]["recipeIngredient"]) == 6


def test_steps_without_ingredients_keeps_the_ingredients(tmp_path):
    client = _Client({"instructions_list": ["a", "b", "c"]})
    _run(tmp_path, client)
    assert "recipeIngredient" not in client.patches["cake"]


@pytest.mark.parametrize("scrape", [
    {"ingredients": ["only one", "and two"], "instructions_list": ["a", "b", "c", "d"]},
    {"ingredients": [f"i{i}" for i in range(6)], "instructions_list": ["one step"]},
])
def test_collapsed_scrape_is_left_for_review(tmp_path, scrape):
    client = _Client(scrape)
    _, report = _run(tmp_path, client)
    assert client.patches == {}
    assert report["summary"]["skipped"] == 1
    assert "for review" in report["actions"][0]["reason"]


def test_kept_recipes_are_not_reimported(tmp_path, monkeypatch):
    monkeypatch.setenv("COOKDEX_KEPT_RECIPES", json.dumps({"cake": ""}))
    client = _Client({"ingredients": [f"i{i}" for i in range(6)], "instructions_list": ["a", "b", "c", "d"]})
    _, report = _run(tmp_path, client)
    assert client.patches == {}
    assert report["summary"]["candidates"] == 0


def test_slug_repairs_from_two_workers_do_not_share_the_connection_at_once(tmp_path):
    reimporter = RecipeReimporter(_Client(None), dry_run=False, report_file=tmp_path / "r.json")
    active = 0
    overlap = []
    gate = threading.Barrier(2, timeout=0.2)

    def locked(_slug, _original):
        nonlocal active
        active += 1
        overlap.append(active)
        try:
            gate.wait()
        except threading.BrokenBarrierError:
            pass
        active -= 1
        return None

    if not hasattr(reimporter, "_repair_slug_locked"):
        pytest.fail("slug repair isn't guarded by a lock")
    reimporter._repair_slug_locked = locked  # type: ignore[method-assign]
    threads = [threading.Thread(target=reimporter._repair_slug, args=(s, {})) for s in ("a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert max(overlap) == 1
