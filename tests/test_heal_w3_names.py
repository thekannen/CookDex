"""Name cleanup must not cut real words or numbers off titles (B5, B22)."""
from __future__ import annotations

import pytest

from cookdex.recipe_name_normalizer import RecipeNameNormalizer, normalize_recipe_name


@pytest.mark.parametrize(("raw", "expected"), [
    ("Make-Ahead Mashed Potatoes", "Make Ahead Mashed Potatoes"),
    ("make-ahead-mashed-potatoes", "Make Ahead Mashed Potatoes"),
    ("Cook Out Burgers", "Cook Out Burgers"),
    ("cook-out-burgers", "Cook Out Burgers"),
    # A typed title is the cook's choice; only a slug's "recipe for" is noise.
    ("recipe for disaster cake", "Recipe for Disaster Cake"),
    ("recipe-for-banana-bread", "Banana Bread"),
    ("how-to-make-chicken-pasta-recipe", "Chicken Pasta"),
])
def test_leading_words_that_belong_to_the_title_stay(raw, expected):
    assert normalize_recipe_name(raw) == expected


def test_trailing_number_stays_unless_the_base_slug_is_taken():
    assert normalize_recipe_name("french-75") == "French 75"
    assert normalize_recipe_name("french-75", taken_slugs={"french-75"}) == "French 75"
    assert normalize_recipe_name("banana-bread-2") == "Banana Bread 2"
    assert normalize_recipe_name("banana-bread-2", taken_slugs={"banana-bread"}) == "Banana Bread"


class _Client:
    def __init__(self, recipes):
        self.recipes = recipes
        self.patched = {}

    def get_recipes(self):
        return list(self.recipes)

    def patch_recipe(self, slug, payload):
        self.patched[slug] = payload


def test_run_uses_the_library_slugs_for_the_collision_check(tmp_path):
    client = _Client([
        {"slug": "french-75", "name": "french-75"},
        {"slug": "banana-bread", "name": "Banana Loaf"},
        {"slug": "banana-bread-2", "name": "banana-bread-2"},
    ])
    RecipeNameNormalizer(client, dry_run=False, apply=True, report_file=tmp_path / "r.json").run()
    assert client.patched["french-75"]["name"] == "French 75"
    assert client.patched["banana-bread-2"]["name"] == "Banana Bread"
