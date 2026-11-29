"""Ingredient parser: no line dropped, no overwrite of mid-run edits, previews
that don't change the next live run, and the text clean-up fixes."""
from __future__ import annotations

import json

import pytest

from cookdex import ingredient_parser
from test_ingredient_parser import _carry, _parsed, _raw_ing, _run_client, _run_config


def _recipe(slug, lines, **extra):
    return {
        "slug": slug,
        "name": slug,
        "hasParsedIngredients": False,
        "tags": [],
        "updatedAt": "t0",
        "recipeIngredient": [_raw_ing(line, ref=f"{slug}-{i}") for i, line in enumerate(lines)],
        **extra,
    }


# ── B3: short lines without a digit are kept, never dropped ─────────


@pytest.mark.parametrize(
    "line",
    ["To serve: lime wedges and cilantro", "For frying: vegetable oil", "to taste salt and pepper", "Salt and pepper:"],
)
def test_short_line_without_a_digit_is_kept_as_written(line):
    recipe = {"recipeIngredient": [_raw_ing("2 cups flour", ref="r1"), _raw_ing(line, ref="r2")]}
    lines, (merged, problems) = _carry(recipe, [_parsed("flour")])
    assert lines == ["2 cups flour"]
    assert problems == []
    assert len(merged) == 2
    assert merged[1] == recipe["recipeIngredient"][1]


def test_string_ingredient_line_is_kept_as_a_note():
    recipe = {"recipeIngredient": ["2 cups flour", "to taste salt and pepper"]}
    _, (merged, problems) = _carry(recipe, [_parsed("flour")])
    assert problems == []
    assert merged[1]["note"] == "to taste salt and pepper"
    assert merged[1]["food"] is None


def test_section_header_becomes_the_next_lines_title():
    recipe = {
        "recipeIngredient": [
            _raw_ing("2 cups flour", ref="r1"),
            _raw_ing("For the sauce:", ref="h1"),
            _raw_ing("1 cup milk", ref="r2"),
        ]
    }
    _, (merged, problems) = _carry(recipe, [_parsed("flour"), _parsed("milk")])
    assert problems == []
    assert [(i["referenceId"], i["title"]) for i in merged] == [("r1", None), ("r2", "For the sauce")]


def test_section_header_with_nothing_after_it_is_kept():
    recipe = {"recipeIngredient": [_raw_ing("2 cups flour", ref="r1"), _raw_ing("For the sauce:", ref="h1")]}
    _, (merged, _problems) = _carry(recipe, [_parsed("flour")])
    assert [i["referenceId"] for i in merged] == ["r1", "h1"]
    assert merged[1]["note"] == "For the sauce:"


def test_live_run_patches_every_line(tmp_path):
    recipe = _recipe("tacos", ["2 cups flour", "To serve: lime wedges and cilantro", "For frying: vegetable oil"])
    client = _run_client(recipe, [_parsed("flour")])
    summary = ingredient_parser.run_parser(client, _run_config(tmp_path))
    assert summary.parsed_successfully == 1
    _slug, patched = client.patch_recipe_ingredients.call_args[0]
    assert [i["referenceId"] for i in patched] == ["tacos-0", "tacos-1", "tacos-2"]
    assert patched[1:] == recipe["recipeIngredient"][1:]


# ── D10: a recipe edited in Mealie during the run isn't overwritten ──


def test_recipe_edited_during_the_run_is_left_alone(tmp_path, capsys):
    recipe = _recipe("cake", ["2 cups flour"])
    client = _run_client(recipe, [_parsed("flour")])
    client.get_recipe.return_value = {**recipe, "updatedAt": "t1"}
    summary = ingredient_parser.run_parser(client, _run_config(tmp_path))
    client.patch_recipe_ingredients.assert_not_called()
    client.patch_recipe.assert_not_called()
    assert summary.changed_during_run == 1
    assert summary.parsed_successfully == 0
    assert "changed in Mealie during the run" in capsys.readouterr().out


def test_review_tag_list_comes_from_the_fresh_copy(tmp_path):
    other = {"id": "t-new", "name": "Weeknight", "slug": "weeknight"}
    recipe = _recipe("odd", ["2 cups flour"])
    client = _run_client(recipe, [])  # no parse: the recipe goes to review
    client.get_recipe.return_value = {**recipe, "tags": [other]}
    ingredient_parser.run_parser(client, _run_config(tmp_path))
    _slug, payload = client.patch_recipe.call_args[0]
    assert [t["id"] for t in payload["tags"]] == ["t-new", "review-id"]


def test_edited_recipe_is_not_tagged_for_review(tmp_path):
    recipe = _recipe("odd", ["2 cups flour"])
    client = _run_client(recipe, [])
    client.get_recipe.return_value = {**recipe, "updatedAt": "t1"}
    summary = ingredient_parser.run_parser(client, _run_config(tmp_path))
    client.patch_recipe.assert_not_called()
    assert summary.changed_during_run == 1
    assert summary.requires_review == 0


def test_preview_reads_no_recipe_again(tmp_path):
    recipe = _recipe("cake", ["2 cups flour"])
    client = _run_client(recipe, [_parsed("flour")])
    ingredient_parser.run_parser(client, _run_config(tmp_path, dry_run=True))
    client.get_recipe.assert_not_called()


def test_live_run_reads_each_written_recipe_once(tmp_path):
    recipe = {**_recipe("cake", ["2 cups flour"]), "tags": [{"id": "review-id", "name": "Parser: Needs Review"}]}
    client = _run_client(recipe, [_parsed("flour")])
    ingredient_parser.run_parser(client, _run_config(tmp_path))
    client.get_recipe.assert_called_once_with("cake")
    client.patch_recipe_ingredients.assert_called_once()
    client.patch_recipe.assert_called_once()  # the review tag comes off


# ── B13: a preview doesn't cache "needs review" ─────────────────────


def test_preview_does_not_make_the_next_live_run_skip_review_tagging(tmp_path):
    recipe = {k: v for k, v in _recipe("odd", ["2 cups flour"]).items() if k != "hasParsedIngredients"}

    def config(dry_run):
        return ingredient_parser.ParserRunConfig(**{**_run_config(tmp_path, dry_run=dry_run).__dict__, "no_cache": False})

    preview = _run_client(recipe, [])
    ingredient_parser.run_parser(preview, config(True))
    cache = json.loads((tmp_path / "cache.json").read_text())
    # Another preview may skip it; a live run must not.
    assert cache["odd"]["status"] == "planned_review"

    live = _run_client(recipe, [])
    summary = ingredient_parser.run_parser(live, config(False))
    assert summary.tagged_for_review == 1
    assert json.loads((tmp_path / "cache.json").read_text())["odd"]["status"] == "needs_review"


# ── B21, B28, B30: text clean-up ────────────────────────────────────


def test_hand_entered_line_keeps_its_quantity_and_unit():
    item = {
        "quantity": 2.0,
        "unit": {"id": "u-cup", "name": "cup"},
        "food": None,
        "note": "flour",
        "display": "2 cups flour",
        "originalText": None,
    }
    entries = ingredient_parser.extract_raw_entries({"recipeIngredient": [item]})
    assert entries[0][0] == "2 cups flour"


def test_note_only_line_still_reads_the_note():
    item = {"quantity": 0, "unit": None, "food": None, "note": "salt", "display": "salt"}
    assert ingredient_parser.extract_raw_entries({"recipeIngredient": [item]})[0][0] == "salt"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ('2 "large" eggs', '2 "large" eggs'),
        ('1" piece ginger', "1 inch piece ginger"),
        ('2x1" strips', "2x1 inch strips"),
    ],
)
def test_quote_is_an_inch_mark_only_when_it_touches_the_number(line, expected):
    assert ingredient_parser.normalize_inch_marks(line) == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("½ cup milk", "1/2 cup milk"),
        ("1½ cups flour", "1 1/2 cups flour"),
        ("¼ tsp salt", "1/4 tsp salt"),
        ("¾ cup sugar", "3/4 cup sugar"),
        ("⅓ cup oil", "1/3 cup oil"),
        ("⅔ cup water", "2/3 cup water"),
        ("⅛ tsp nutmeg", "1/8 tsp nutmeg"),
        ("⅜ cup cream", "3/8 cup cream"),
        ("⅝ cup broth", "5/8 cup broth"),
        ("⅞ cup stock", "7/8 cup stock"),
    ],
)
def test_unicode_fractions_are_written_out(line, expected):
    assert ingredient_parser._normalize_line_text(line) == expected


def test_planned_review_is_skipped_by_previews_only():
    recipes = [{"slug": "odd", "updatedAt": "t0"}]
    cache = {"odd": {"updated_at": "t0", "status": "planned_review", "checked_at": "x"}}
    preview, *_ = ingredient_parser._build_candidate_slugs(recipes, cache=cache, recheck_review=False)
    live, *_ = ingredient_parser._build_candidate_slugs(recipes, cache=cache, recheck_review=False, skip_planned=False)
    assert (preview, live) == ([], ["odd"])
