"""Recipe dedup must not delete or rename on false positives (B1, D2, B6)."""
from __future__ import annotations

import pytest

from cookdex.recipe_deduplicator import RecipeDeduplicator, _group_duplicates, best_name
from cookdex.recipe_dredger.url_utils import canonicalize_url


class _Client:
    def __init__(self, recipes):
        self.recipes = recipes
        self.deleted: list[str] = []
        self.patched: list[tuple[str, dict]] = []

    def get_recipes(self):
        return list(self.recipes)

    def delete_recipe(self, slug):
        self.deleted.append(slug)

    def patch_recipe(self, slug, payload):
        self.patched.append((slug, payload))


class _Archive:
    def save(self, slug, **_):
        return {"id": f"copy-{slug}"}

    def forget(self, _id):
        pass


def _run(tmp_path, recipes):
    client = _Client(recipes)
    RecipeDeduplicator(
        client, dry_run=False, apply=True, report_file=tmp_path / "r.json", archive=_Archive(),
    ).run()
    return client


@pytest.mark.parametrize("sources", [
    ["Grandma", "grandma", "Grandma "],
    ["https://ex.com/post#chili", "https://ex.com/post#cornbread"],
    ["https://ex.com/?s=lasagna", "https://ex.com/?s=tacos"],
    ["ftp://ex.com/r", "FTP://ex.com/r"],
    ["ex.com/r", "ex.com/r"],
])
def test_different_recipes_are_not_grouped_or_deleted(tmp_path, sources):
    recipes = [{"id": str(i), "slug": f"r{i}", "name": f"Recipe {i}", "orgURL": src} for i, src in enumerate(sources)]
    assert _group_duplicates(recipes) == []
    assert _run(tmp_path, recipes).deleted == []


def test_real_duplicates_still_group():
    recipes = [
        {"id": "1", "slug": "a", "name": "Chili", "orgURL": "https://www.ex.com/chili/?utm_source=x"},
        {"id": "2", "slug": "b", "name": "Chili (1)", "orgURL": "https://ex.com/chili"},
    ]
    [group] = _group_duplicates(recipes)
    assert group.keeper["slug"] == "a"
    assert [d["slug"] for d in group.duplicates] == ["b"]


def test_dedup_key_keeps_fragment_and_search_but_discover_key_does_not():
    assert canonicalize_url("https://ex.com/post?s=x#a", for_dedup=True) == "https://ex.com/post?s=x#a"
    assert canonicalize_url("https://ex.com/post?s=x#a") == "https://ex.com/post"
    assert canonicalize_url("Grandma", for_dedup=True) == ""


def test_repeated_list_row_is_not_its_own_duplicate(tmp_path):
    row = {"id": "1", "slug": "chili", "name": "Chili", "orgURL": "https://ex.com/chili"}
    recipes = [row, dict(row)]
    assert _group_duplicates(recipes) == []
    assert _run(tmp_path, recipes).deleted == []


def test_same_slug_as_keeper_is_never_a_duplicate(tmp_path):
    keeper = {"id": "1", "slug": "chili", "name": "Chili", "orgURL": "https://ex.com/chili", "image": "x"}
    same_slug = {"id": "", "slug": "chili", "name": "Chili", "orgURL": "https://ex.com/chili"}
    other = {"id": "3", "slug": "chili-1", "name": "Chili (1)", "orgURL": "https://ex.com/chili"}
    client = _run(tmp_path, [keeper, same_slug, other])
    assert client.deleted == ["chili-1"]


@pytest.mark.parametrize("name", ["Slow-Cooker Chili", "Mom's NYC-Style Cheesecake"])
def test_deliberate_keeper_name_is_not_rewritten(tmp_path, name):
    url = "https://ex.com/r"
    recipes = [
        {"id": "1", "slug": "keeper", "name": name, "orgURL": url, "image": "x", "tags": [{"name": "t"}]},
        {"id": "2", "slug": "dupe", "name": name.lower().replace(" ", "-"), "orgURL": url},
    ]
    [group] = _group_duplicates(recipes)
    assert group.rename_to == ""
    client = _run(tmp_path, recipes)
    assert client.deleted == ["dupe"]
    assert client.patched == []


def test_copy_suffix_is_dropped_without_other_cleanup():
    keeper = {"slug": "k", "name": "Slow-Cooker Chili (1)"}
    assert best_name([keeper], keeper) == "Slow-Cooker Chili"


def test_lowercase_keeper_takes_a_better_name_only_when_one_exists():
    keeper = {"slug": "k", "name": "slow-cooker-chili"}
    assert best_name([keeper], keeper) == "slow-cooker-chili"
    other = {"slug": "o", "name": "Slow-Cooker Chili"}
    assert best_name([keeper, other], keeper) == "Slow-Cooker Chili"
