from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
import requests

from cookdex import ingredient_parser
from cookdex.ingredient_parser import ReviewTagManager


def test_build_candidate_slugs_prefers_has_parsed_flag_when_present():
    recipes = [
        {"slug": "already", "hasParsedIngredients": True, "updatedAt": "2026-01-01T00:00:00Z"},
        {"slug": "todo", "hasParsedIngredients": False, "updatedAt": "2026-01-02T00:00:00Z"},
    ]

    slugs, skipped_cached, missing_flag, updated = ingredient_parser._build_candidate_slugs(
        recipes,
        cache={},
        recheck_review=False,
    )

    assert slugs == ["todo"]
    assert skipped_cached == 0
    assert missing_flag == 0
    assert updated["already"] == "2026-01-01T00:00:00Z"
    assert updated["todo"] == "2026-01-02T00:00:00Z"


def test_build_candidate_slugs_skips_unchanged_cached_recipe_when_flag_missing():
    recipes = [{"slug": "cached", "updatedAt": "2026-01-03T00:00:00Z"}]
    cache = {"cached": {"updated_at": "2026-01-03T00:00:00Z", "status": "already_parsed", "checked_at": "x"}}

    slugs, skipped_cached, missing_flag, _ = ingredient_parser._build_candidate_slugs(
        recipes,
        cache=cache,
        recheck_review=False,
    )

    assert slugs == []
    assert skipped_cached == 1
    assert missing_flag == 1


def test_build_candidate_slugs_recheck_review_overrides_cache_skip():
    recipes = [{"slug": "reviewed", "updatedAt": "2026-01-04T00:00:00Z"}]
    cache = {"reviewed": {"updated_at": "2026-01-04T00:00:00Z", "status": "needs_review", "checked_at": "x"}}

    slugs_default, skipped_default, _, _ = ingredient_parser._build_candidate_slugs(
        recipes,
        cache=cache,
        recheck_review=False,
    )
    slugs_recheck, skipped_recheck, _, _ = ingredient_parser._build_candidate_slugs(
        recipes,
        cache=cache,
        recheck_review=True,
    )

    assert slugs_default == []
    assert skipped_default == 1
    assert slugs_recheck == ["reviewed"]
    assert skipped_recheck == 0


def test_build_candidate_slugs_skips_planned_parse_from_dry_run():
    recipes = [{"slug": "dry-ran", "updatedAt": "2026-01-06T00:00:00Z"}]
    cache = {"dry-ran": {"updated_at": "2026-01-06T00:00:00Z", "status": "planned_parse", "checked_at": "x"}}

    slugs, skipped_cached, missing_flag, _ = ingredient_parser._build_candidate_slugs(
        recipes,
        cache=cache,
        recheck_review=False,
    )

    assert slugs == []
    assert skipped_cached == 1
    assert missing_flag == 1

    # Applying for real parses what the preview planned.
    slugs, skipped_cached, _, _ = ingredient_parser._build_candidate_slugs(
        recipes, cache=cache, recheck_review=False, skip_planned=False
    )
    assert slugs == ["dry-ran"]
    assert skipped_cached == 0


def test_build_candidate_slugs_requeues_when_recipe_was_updated():
    recipes = [{"slug": "changed", "updatedAt": "2026-01-05T00:00:00Z"}]
    cache = {"changed": {"updated_at": "2026-01-01T00:00:00Z", "status": "already_parsed", "checked_at": "x"}}

    slugs, skipped_cached, missing_flag, _ = ingredient_parser._build_candidate_slugs(
        recipes,
        cache=cache,
        recheck_review=False,
    )

    assert slugs == ["changed"]
    assert skipped_cached == 0
    assert missing_flag == 1


# ── ReviewTagManager tests ───────────────────────────────────────────


def _mock_client(existing_tags=None, patch_side_effect=None):
    client = MagicMock()
    client.get_organizer_items.return_value = existing_tags or []
    client.create_organizer_item.return_value = {"id": "new-tag-id", "name": "Parser: Needs Review"}
    if patch_side_effect:
        client.patch_recipe.side_effect = patch_side_effect
    else:
        client.patch_recipe.return_value = {}
    return client


def test_review_tag_manager_creates_tag_when_not_found():
    client = _mock_client(existing_tags=[])
    mgr = ReviewTagManager(client, "Parser: Needs Review", dry_run=False)
    result = mgr.ensure_tagged("my-recipe", [])
    assert result is True
    client.create_organizer_item.assert_called_once_with("tags", {"name": "Parser: Needs Review"})
    client.patch_recipe.assert_called_once()
    call_args = client.patch_recipe.call_args
    assert call_args[0][0] == "my-recipe"
    tags_payload = call_args[0][1]["tags"]
    assert any(t["id"] == "new-tag-id" for t in tags_payload)


def test_review_tag_manager_reuses_existing_tag():
    client = _mock_client(existing_tags=[{"id": "existing-id", "name": "Parser: Needs Review"}])
    mgr = ReviewTagManager(client, "Parser: Needs Review", dry_run=False)
    result = mgr.ensure_tagged("my-recipe", [])
    assert result is True
    client.create_organizer_item.assert_not_called()
    call_args = client.patch_recipe.call_args
    tags_payload = call_args[0][1]["tags"]
    assert any(t["id"] == "existing-id" for t in tags_payload)


def test_ensure_tagged_preserves_existing_tags():
    client = _mock_client(existing_tags=[{"id": "review-id", "name": "Parser: Needs Review"}])
    mgr = ReviewTagManager(client, "Parser: Needs Review", dry_run=False)
    existing_recipe_tags = [{"id": "aaa", "name": "Dinner"}, {"id": "bbb", "name": "Quick"}]
    mgr.ensure_tagged("my-recipe", existing_recipe_tags)
    call_args = client.patch_recipe.call_args
    tags_payload = call_args[0][1]["tags"]
    tag_ids = {t["id"] for t in tags_payload}
    assert tag_ids == {"aaa", "bbb", "review-id"}


def test_ensure_tagged_noop_when_already_present():
    client = _mock_client(existing_tags=[{"id": "review-id", "name": "Parser: Needs Review"}])
    mgr = ReviewTagManager(client, "Parser: Needs Review", dry_run=False)
    existing_recipe_tags = [{"id": "review-id", "name": "Parser: Needs Review"}, {"id": "aaa", "name": "Dinner"}]
    result = mgr.ensure_tagged("my-recipe", existing_recipe_tags)
    assert result is False
    client.patch_recipe.assert_not_called()


def test_ensure_untagged_removes_review_tag():
    client = _mock_client(existing_tags=[{"id": "review-id", "name": "Parser: Needs Review"}])
    mgr = ReviewTagManager(client, "Parser: Needs Review", dry_run=False)
    existing_recipe_tags = [{"id": "review-id", "name": "Parser: Needs Review"}, {"id": "aaa", "name": "Dinner"}]
    result = mgr.ensure_untagged("my-recipe", existing_recipe_tags)
    assert result is True
    call_args = client.patch_recipe.call_args
    tags_payload = call_args[0][1]["tags"]
    tag_ids = {t["id"] for t in tags_payload}
    assert tag_ids == {"aaa"}


def test_ensure_untagged_noop_when_not_present():
    client = _mock_client(existing_tags=[{"id": "review-id", "name": "Parser: Needs Review"}])
    mgr = ReviewTagManager(client, "Parser: Needs Review", dry_run=False)
    existing_recipe_tags = [{"id": "aaa", "name": "Dinner"}]
    result = mgr.ensure_untagged("my-recipe", existing_recipe_tags)
    assert result is False
    client.patch_recipe.assert_not_called()


def test_dry_run_skips_patch():
    client = _mock_client(existing_tags=[{"id": "review-id", "name": "Parser: Needs Review"}])
    mgr = ReviewTagManager(client, "Parser: Needs Review", dry_run=True)
    result = mgr.ensure_tagged("my-recipe", [])
    assert result is True
    client.patch_recipe.assert_not_called()


def test_review_tag_name_case_insensitive_match():
    client = _mock_client(existing_tags=[{"id": "review-id", "name": "parser: needs review"}])
    mgr = ReviewTagManager(client, "Parser: Needs Review", dry_run=False)
    mgr.ensure_tagged("my-recipe", [])
    client.create_organizer_item.assert_not_called()
    call_args = client.patch_recipe.call_args
    tags_payload = call_args[0][1]["tags"]
    assert any(t["id"] == "review-id" for t in tags_payload)


# ── Ingredient metadata carry-over (issue #47) ──────────────────────


def _raw_ing(text, ref=None, title=None, substitutions=None):
    return {
        "referenceId": ref,
        "title": title,
        "note": text,
        "originalText": text,
        "food": None,
        "unit": None,
        "quantity": 0,
        "substitutions": substitutions or [],
    }


def _parsed(food_name, qty=1.0):
    return {
        "input": food_name,
        "confidence": {"average": 0.95},
        "ingredient": {
            "quantity": qty,
            "unit": None,
            "food": {"id": f"food-{food_name}", "name": food_name},
            "note": "",
            "referenceId": f"parser-ref-{food_name}",
            "title": None,
            "display": food_name,
        },
    }


_SUB = {
    "substituteFoodId": "sub-food-id",
    "note": "or oat milk",
    "substituteFood": {"id": "sub-food-id", "name": "oat milk", "pluralName": None},
}


def _carry(recipe, parsed_block):
    entries = ingredient_parser.extract_raw_entries(recipe)
    lines, line_idx, _ = ingredient_parser.sanitize_raw_entries(entries)
    normalized, _, _, positions = ingredient_parser.normalize_parsed_block_indexed(MagicMock(), parsed_block)
    return lines, ingredient_parser.carry_ingredient_metadata(
        entries, line_idx, len(parsed_block), positions, normalized, recipe
    )


def test_extract_raw_entries_keeps_titles():
    recipe = {"recipeIngredient": [_raw_ing("1 cup milk"), _raw_ing("", title="Topping"), _raw_ing("2 eggs")]}
    entries = ingredient_parser.extract_raw_entries(recipe)
    assert [text for text, _ in entries] == ["1 cup milk", "", "2 eggs"]
    assert entries[1][1]["title"] == "Topping"


def test_sanitize_raw_entries_holds_back_headers_and_tracks_entries():
    entries = [("For the dough:", {}), ("", {}), ("2 cups flour", {}), ("1  cup milk", {})]
    lines, indices, dropped = ingredient_parser.sanitize_raw_entries(entries)
    assert (lines, dropped) == (["2 cups flour", "1 cup milk"], 1)
    assert indices == [2, 3]


def test_carry_metadata_aligned_one_to_one():
    recipe = {
        "recipeIngredient": [
            _raw_ing("2 cups flour", ref="r1", title="Dough"),
            _raw_ing("1 cup milk", ref="r2", substitutions=[_SUB]),
        ],
        "recipeInstructions": [{"text": "Mix", "ingredientReferences": [{"referenceId": "r2"}]}],
    }
    _, (merged, problems) = _carry(recipe, [_parsed("flour"), _parsed("milk")])
    assert problems == []
    assert [i["referenceId"] for i in merged] == ["r1", "r2"]
    assert merged[0]["title"] == "Dough"
    assert merged[1]["title"] is None
    assert merged[1]["substitutions"] == [{"substituteFoodId": "sub-food-id", "note": "or oat milk"}]
    assert "substitutions" not in merged[0]


def test_carry_metadata_keeps_titled_header_line_and_moves_blank_title():
    recipe = {
        "recipeIngredient": [
            _raw_ing("For the dough:", ref="h1", title="Dough"),
            _raw_ing("2 cups flour", ref="r1"),
            _raw_ing("", ref="h2", title="Topping"),
            _raw_ing("1 tsp salt", ref="r2"),
        ],
    }
    lines, (merged, problems) = _carry(recipe, [_parsed("flour"), _parsed("salt")])
    assert lines == ["2 cups flour", "1 tsp salt"]
    assert problems == []
    # The header already names its section, so it stays as written.
    assert [(i["referenceId"], i["title"]) for i in merged] == [("h1", "Dough"), ("r1", None), ("r2", "Topping")]
    assert merged[0] == recipe["recipeIngredient"][0]


def test_carry_metadata_survivor_title_wins_over_dropped_title():
    recipe = {
        "recipeIngredient": [
            _raw_ing("For the dough:", ref="h1", title="Dough"),
            _raw_ing("2 cups flour", ref="r1", title="Filling"),
        ],
    }
    _, (merged, problems) = _carry(recipe, [_parsed("flour")])
    assert problems == []
    assert [(i["referenceId"], i["title"]) for i in merged] == [("h1", "Dough"), ("r1", "Filling")]


def test_carry_metadata_moves_title_past_blank_parse_result():
    recipe = {"recipeIngredient": [_raw_ing("some garnish", ref="r1", title="Garnish"), _raw_ing("1 lemon", ref="r2")]}
    blank = {"confidence": {"average": 1.0}, "ingredient": {"quantity": 0, "note": "", "food": None, "unit": None}}
    _, (merged, problems) = _carry(recipe, [blank, _parsed("lemon")])
    assert problems == []
    assert len(merged) == 1
    assert (merged[0]["referenceId"], merged[0]["title"]) == ("r2", "Garnish")


def test_carry_metadata_keeps_linked_header_line_as_written():
    recipe = {
        "recipeIngredient": [
            _raw_ing("For serving:", ref="h1", substitutions=[_SUB]),
            _raw_ing("2 cups flour", ref="r1"),
        ],
        "recipeInstructions": [{"text": "Serve", "ingredientReferences": [{"referenceId": "h1"}]}],
    }
    _, (merged, problems) = _carry(recipe, [_parsed("flour")])
    assert problems == []
    assert merged[0] == recipe["recipeIngredient"][0]
    assert merged[1]["referenceId"] == "r1"


def test_carry_metadata_flags_blank_parse_of_linked_line():
    recipe = {
        "recipeIngredient": [_raw_ing("some garnish", ref="r1", substitutions=[_SUB]), _raw_ing("1 lemon", ref="r2")],
        "recipeInstructions": [{"text": "Serve", "ingredientReferences": [{"referenceId": "r1"}]}],
    }
    blank = {"confidence": {"average": 1.0}, "ingredient": {"quantity": 0, "note": "", "food": None, "unit": None}}
    _, (_, problems) = _carry(recipe, [blank, _parsed("lemon")])
    assert len(problems) == 2
    assert "linked from a step" in problems[0]
    assert "substitutions" in problems[1]


def test_carry_metadata_ignores_dropped_unreferenced_reference_id():
    recipe = {
        "recipeIngredient": [_raw_ing("For the dough:", ref="h1"), _raw_ing("2 cups flour", ref="r1")],
        "recipeInstructions": [{"text": "Mix", "ingredientReferences": [{"referenceId": "r1"}]}],
    }
    _, (merged, problems) = _carry(recipe, [_parsed("flour")])
    assert problems == []
    # A bare header becomes the next line's title.
    assert [(i["referenceId"], i["title"]) for i in merged] == [("r1", "For the dough")]


def test_carry_metadata_flags_misaligned_parser_output_even_without_metadata():
    plain = {"recipeIngredient": [_raw_ing("2 cups flour", ref="r1"), _raw_ing("1 cup milk", ref="r2")]}
    _, (_, problems) = _carry(plain, [_parsed("flour")])
    assert len(problems) == 1 and "cannot align" in problems[0]

    strings = {"recipeIngredient": ["2 cups flour", "1 cup milk"]}
    _, (_, problems) = _carry(strings, [_parsed("flour")])
    assert len(problems) == 1 and "cannot align" in problems[0]

    titled = {"recipeIngredient": [_raw_ing("2 cups flour", ref="r1", title="Dough"), _raw_ing("1 cup milk", ref="r2")]}
    _, (_, problems) = _carry(titled, [_parsed("flour")])
    assert problems and "cannot align" in problems[0]
    assert "section title" in problems[1]


def test_carry_metadata_noop_for_string_ingredients():
    recipe = {"recipeIngredient": ["2 cups flour", "1 cup milk"]}
    _, (merged, problems) = _carry(recipe, [_parsed("flour"), _parsed("milk")])
    assert problems == []
    assert [i["referenceId"] for i in merged] == ["parser-ref-flour", "parser-ref-milk"]


def test_substitutions_payload_falls_back_to_substitute_food_id():
    source = {"substitutions": [{"note": "n", "substituteFood": {"id": "fid"}}, {"note": None}, "junk"]}
    assert ingredient_parser._substitutions_payload(source) == [{"substituteFoodId": "fid", "note": "n"}]


def _run_config(tmp_path, dry_run=False):
    return ingredient_parser.ParserRunConfig(
        confidence_threshold=0.7,
        parser_strategies=("nlp",),
        force_parser=None,
        page_size=50,
        delay_seconds=0,
        timeout_seconds=5,
        request_retries=0,
        request_backoff_seconds=0,
        max_recipes=None,
        after_slug=None,
        dry_run=dry_run,
        output_dir=tmp_path,
        low_confidence_filename="review.json",
        success_log_filename="success.log",
        scan_cache_filename="cache.json",
        recheck_review=False,
        no_cache=True,
        review_tag_name="Parser: Needs Review",
    )


def _run_client(recipe, parsed_block):
    client = _mock_client(existing_tags=[{"id": "review-id", "name": "Parser: Needs Review"}])
    client.get_recipes.return_value = [recipe]
    # Read again just before saving; unchanged unless a test says otherwise.
    client.get_recipe.return_value = recipe
    client.parse_ingredients.return_value = parsed_block
    return client


def test_run_parser_patches_with_carried_metadata(tmp_path):
    recipe = {
        "slug": "m47",
        "name": "M47",
        "hasParsedIngredients": False,
        "recipeIngredient": [
            _raw_ing("For the dough:", ref="h1", title="Dough"),
            _raw_ing("2 cups flour", ref="r1"),
            _raw_ing("1 cup milk", ref="r2", substitutions=[_SUB]),
        ],
        "recipeInstructions": [{"text": "Mix", "ingredientReferences": [{"referenceId": "r2"}]}],
    }
    client = _run_client(recipe, [_parsed("flour"), _parsed("milk")])
    summary = ingredient_parser.run_parser(client, _run_config(tmp_path))
    assert summary.parsed_successfully == 1
    client.parse_ingredients.assert_called_once_with(["2 cups flour", "1 cup milk"], strategy="nlp")
    slug, patched = client.patch_recipe_ingredients.call_args[0]
    assert slug == "m47"
    assert [(i["referenceId"], i["title"]) for i in patched] == [("h1", "Dough"), ("r1", None), ("r2", None)]
    assert patched[2]["substitutions"] == [{"substituteFoodId": "sub-food-id", "note": "or oat milk"}]


def test_run_parser_keeps_linked_header_line(tmp_path):
    recipe = {
        "slug": "m47-drop",
        "name": "M47 drop",
        "hasParsedIngredients": False,
        "tags": [],
        "recipeIngredient": [_raw_ing("For serving:", ref="h1"), _raw_ing("2 cups flour", ref="r1")],
        "recipeInstructions": [{"text": "Serve", "ingredientReferences": [{"referenceId": "h1"}]}],
    }
    client = _run_client(recipe, [_parsed("flour")])
    summary = ingredient_parser.run_parser(client, _run_config(tmp_path))
    assert summary.parsed_successfully == 1
    _slug, patched = client.patch_recipe_ingredients.call_args[0]
    assert patched[0] == recipe["recipeIngredient"][0]
    assert patched[1]["referenceId"] == "r1"


def _new_food_parsed(food_name):
    parsed = _parsed(food_name)
    parsed["ingredient"]["food"] = {"id": None, "name": food_name}
    return parsed


def _new_food_recipe(slug):
    return {
        "slug": slug,
        "name": slug,
        "hasParsedIngredients": False,
        "tags": [],
        "recipeIngredient": [_raw_ing("1 cup oat milk"), _raw_ing("2 cups flour")],
    }


def test_run_parser_dry_run_plans_new_foods_without_creating_them(tmp_path, capsys):
    client = _run_client(_new_food_recipe("r1"), [_new_food_parsed("oat milk"), _parsed("flour")])
    summary = ingredient_parser.run_parser(client, _run_config(tmp_path, dry_run=True))
    client.create_food.assert_not_called()
    client.patch_recipe_ingredients.assert_not_called()
    assert summary.parsed_successfully == 1
    assert summary.foods_planned == 1
    assert "would create food 'oat milk'" in capsys.readouterr().out


def test_run_parser_creates_each_new_food_once_right_before_patching(tmp_path):
    client = _run_client(_new_food_recipe("r1"), [_new_food_parsed("oat milk"), _parsed("flour")])
    client.get_recipes.return_value = [_new_food_recipe("r1"), _new_food_recipe("r2")]
    client.create_food.return_value = {"id": "oat-id", "name": "oat milk", "groupId": "g"}
    summary = ingredient_parser.run_parser(client, _run_config(tmp_path))
    client.create_food.assert_called_once_with("oat milk", group_id=None)
    assert summary.foods_created == 1
    assert summary.parsed_successfully == 2
    for call in client.patch_recipe_ingredients.call_args_list:
        assert call[0][1][0]["food"] == {"id": "oat-id", "name": "oat milk"}


def test_run_parser_reviews_recipe_when_food_cannot_be_created(tmp_path):
    client = _run_client(_new_food_recipe("r1"), [_new_food_parsed("oat milk"), _parsed("flour")])
    client.create_food.side_effect = requests.HTTPError("500 boom")
    summary = ingredient_parser.run_parser(client, _run_config(tmp_path))
    client.patch_recipe_ingredients.assert_not_called()
    assert summary.requires_review == 1
    review = json.loads((tmp_path / "review.json").read_text())[0]
    assert review["reason"] == "food_create_failed"
    assert review["foods"] == ["oat milk"]


def test_run_parser_does_not_create_foods_for_recipes_sent_to_review(tmp_path):
    recipe = _new_food_recipe("r1")
    recipe["recipeIngredient"] = [_raw_ing("1 cup oat milk", ref="r1")]
    # Two results for one line: the recipe goes to review.
    client = _run_client(recipe, [_new_food_parsed("oat milk"), _parsed("flour")])
    ingredient_parser.run_parser(client, _run_config(tmp_path))
    client.create_food.assert_not_called()


def _plain_recipe(slug="plain"):
    return {
        "slug": slug,
        "name": slug,
        "hasParsedIngredients": False,
        "tags": [],
        "recipeIngredient": [_raw_ing("2 cups flour"), _raw_ing("1 cup milk")],
    }


def _review(tmp_path):
    return json.loads((tmp_path / "review.json").read_text())


def test_run_parser_reviews_instead_of_deleting_lines_on_count_mismatch(tmp_path):
    for parsed_block in ([_parsed("flour")], [_parsed("flour"), _parsed("milk"), _parsed("eggs")]):
        client = _run_client(_plain_recipe(), parsed_block)
        summary = ingredient_parser.run_parser(client, _run_config(tmp_path))
        client.patch_recipe_ingredients.assert_not_called()
        assert summary.parsed_successfully == 0
        assert summary.requires_review == 1
        assert _review(tmp_path)[0]["reason"] == "parser_count_mismatch"


def test_run_parser_reviews_blank_result_for_non_blank_line(tmp_path):
    blank = {"confidence": {"average": 1.0}, "ingredient": {"quantity": 0, "note": "", "food": None, "unit": None}}
    client = _run_client(_plain_recipe(), [_parsed("flour"), blank])
    summary = ingredient_parser.run_parser(client, _run_config(tmp_path))
    client.patch_recipe_ingredients.assert_not_called()
    assert summary.dropped_blank_ingredients == 1
    review = _review(tmp_path)[0]
    assert review["reason"] == "suspicious_result"
    assert review["suspicious_reasons"] == {"blank_parse_result": 1}


def test_run_parser_records_malformed_parser_item_and_finishes(tmp_path):
    bad = {"confidence": {"average": 1.0}, "ingredient": ["bad"]}
    client = _run_client(_plain_recipe("bad"), [_parsed("flour"), bad])
    client.get_recipes.return_value = [_plain_recipe("bad"), _plain_recipe("good")]
    client.parse_ingredients.side_effect = [[_parsed("flour"), bad], [_parsed("flour"), _parsed("milk")]]
    summary = ingredient_parser.run_parser(client, _run_config(tmp_path))
    assert summary.parsed_successfully == 1
    assert summary.failed == 1
    review = _review(tmp_path)[0]
    assert (review["slug"], review["reason"]) == ("bad", "unexpected_error")
    assert (tmp_path / "success.log").read_text() == "good"


def test_run_parser_preview_does_not_double_count_reparsed_planned_recipe(tmp_path):
    recipe = _plain_recipe()
    recipe["updatedAt"] = "2026-01-01T00:00:00Z"
    cache = {"plain": {"updated_at": "2026-01-01T00:00:00Z", "status": "planned_parse", "checked_at": "x"}}
    (tmp_path / "cache.json").write_text(json.dumps(cache))
    config = ingredient_parser.ParserRunConfig(**{**_run_config(tmp_path, dry_run=True).__dict__, "no_cache": False})
    client = _run_client(recipe, [_parsed("flour"), _parsed("milk")])
    summary = ingredient_parser.run_parser(client, config)
    assert summary.parsed_successfully == 1
    assert summary.planned_earlier == 0


def test_run_parser_counts_failures_but_not_reviews(tmp_path):
    client = _run_client(_plain_recipe(), [_parsed("flour"), _parsed("milk")])
    client.patch_recipe_ingredients.side_effect = requests.HTTPError("500 boom")
    summary = ingredient_parser.run_parser(client, _run_config(tmp_path))
    assert summary.failed == 1

    client = _run_client(_plain_recipe(), [_parsed("flour")])
    summary = ingredient_parser.run_parser(client, _run_config(tmp_path))
    assert (summary.requires_review, summary.failed) == (1, 0)


def test_main_exit_code_reflects_failures(tmp_path, monkeypatch):
    monkeypatch.setattr("sys.argv", ["ingredient_parser"])
    monkeypatch.setattr(ingredient_parser, "parser_run_config", lambda: _run_config(tmp_path))
    monkeypatch.setattr(ingredient_parser, "resolve_mealie_url", lambda: "http://mealie.test")
    monkeypatch.setattr(ingredient_parser, "resolve_mealie_api_key", lambda required: "key")
    monkeypatch.setattr(ingredient_parser, "emit_summary", lambda payload: None)
    for failed, code in ((0, 0), (1, 1)):
        summary = ingredient_parser.ParserRunSummary(requires_review=1, failed=failed)
        monkeypatch.setattr(ingredient_parser, "run_parser", lambda client, config, s=summary: s)
        assert ingredient_parser.main() == code


def _one_line_recipe(slug):
    return {"slug": slug, "name": slug, "hasParsedIngredients": False, "tags": [], "recipeIngredient": [_raw_ing("2 cups flour")]}


def _http_error(status):
    response = MagicMock()
    response.status_code = status
    return requests.HTTPError(f"HTTP {status}", response=response)


def _outage_config(tmp_path, strategies=("nlp",)):
    from dataclasses import replace

    return replace(_run_config(tmp_path), parser_strategies=strategies, no_cache=False)


def test_mealie_not_answering_is_a_failure_to_retry_not_a_review(tmp_path):
    client = _run_client(_one_line_recipe("slow"), [])
    client.parse_ingredients.side_effect = requests.exceptions.ReadTimeout("read timed out")
    summary = ingredient_parser.run_parser(client, _outage_config(tmp_path))

    assert summary.failed == 1
    assert summary.tagged_for_review == 0
    client.patch_recipe.assert_not_called()  # no "Parser: Needs Review" tag
    review = json.loads((tmp_path / "review.json").read_text())[0]
    assert review["reason"] == "mealie_unreachable"
    # Not remembered, so the next run tries it again.
    cache = json.loads((tmp_path / "cache.json").read_text()) if (tmp_path / "cache.json").exists() else {}
    assert "slow" not in json.dumps(cache)


def test_a_timeout_wrapped_by_the_client_counts_as_not_answering():
    wrapped = requests.RequestException("POST /parser/ingredients failed")
    wrapped.__cause__ = requests.exceptions.ConnectionError("refused")
    assert ingredient_parser._mealie_unreachable(wrapped)
    assert ingredient_parser._mealie_unreachable(_http_error(503))
    assert not ingredient_parser._mealie_unreachable(_http_error(400))


def test_strategy_error_plus_timeout_without_a_judgement_is_retried(tmp_path):
    client = _run_client(_one_line_recipe("mixed"), [])
    client.parse_ingredients.side_effect = [requests.exceptions.ReadTimeout("slow"), _http_error(400)]
    ingredient_parser.run_parser(client, _outage_config(tmp_path, strategies=("nlp", "openai")))

    review = json.loads((tmp_path / "review.json").read_text())[0]
    assert review["reason"] == "mealie_unreachable"
    client.patch_recipe.assert_not_called()


def test_a_low_confidence_parse_still_goes_to_review(tmp_path):
    weak = _parsed("flour")
    weak["confidence"] = {"average": 0.2}
    client = _run_client(_one_line_recipe("weak"), [weak])
    summary = ingredient_parser.run_parser(client, _outage_config(tmp_path))

    review = json.loads((tmp_path / "review.json").read_text())[0]
    assert review["reason"] == "parser_failed_threshold"
    assert summary.tagged_for_review == 1
    assert summary.failed == 0


def test_run_stops_after_five_recipes_in_a_row_without_an_answer(tmp_path, capsys):
    client = _run_client(_one_line_recipe("r0"), [])
    client.get_recipes.return_value = [_one_line_recipe(f"r{i}") for i in range(8)]
    client.parse_ingredients.side_effect = requests.exceptions.ConnectTimeout("no answer")
    summary = ingredient_parser.run_parser(client, _outage_config(tmp_path))

    assert client.parse_ingredients.call_count == ingredient_parser.UNREACHABLE_STOP_AFTER
    assert summary.failed == ingredient_parser.UNREACHABLE_STOP_AFTER
    assert "the run stopped after 5 of 8" in capsys.readouterr().out


# The AI step: Mealie answers a bare 500 both when no AI is set up and when the
# provider fails, so what a failure means depends on whether the AI is on.
_ALL_PARSERS = ("nlp", "brute", "openai")


def _unsure_then_ai(ai_result, *, ai_settings):
    weak = _parsed("flour")
    weak["confidence"] = {"average": 0.2}

    def parse(lines, strategy):
        if strategy != "openai":
            return [weak]
        if isinstance(ai_result, Exception):
            raise ai_result
        return ai_result

    def request_json(method, path, **kwargs):
        if path == "/groups/ai-providers/settings":
            if isinstance(ai_settings, Exception):
                raise ai_settings
            return ai_settings
        raise _http_error(404)

    client = _run_client(_one_line_recipe("cake"), [])
    client.parse_ingredients.side_effect = parse
    client.request_json.side_effect = request_json
    return client


_AI_ON = {"defaultProviderId": "p1"}
_AI_OFF = {"defaultProviderId": None}


@pytest.mark.parametrize("status", [429, 500, 503])
def test_ai_failing_while_on_is_retried_not_tagged(tmp_path, status):
    client = _unsure_then_ai(_http_error(status), ai_settings=_AI_ON)
    summary = ingredient_parser.run_parser(client, _outage_config(tmp_path, strategies=_ALL_PARSERS))

    assert summary.ai_no_answer == 1
    assert summary.tagged_for_review == 0
    assert summary.failed == 0  # the run itself worked
    assert summary.requires_review == 0
    client.patch_recipe.assert_not_called()
    review = json.loads((tmp_path / "review.json").read_text())[0]
    assert review["reason"] == "ai_no_answer"
    cache = json.loads((tmp_path / "cache.json").read_text()) if (tmp_path / "cache.json").exists() else {}
    assert "cake" not in json.dumps(cache)


def test_no_ai_set_up_skips_the_ai_and_still_tags_for_review(tmp_path):
    client = _unsure_then_ai(_http_error(500), ai_settings=_AI_OFF)
    summary = ingredient_parser.run_parser(client, _outage_config(tmp_path, strategies=_ALL_PARSERS))

    assert summary.tagged_for_review == 1
    assert summary.ai_no_answer == 0
    assert "openai" not in [c.kwargs.get("strategy") for c in client.parse_ingredients.call_args_list]


def test_a_bare_500_is_a_verdict_when_mealie_wont_say_if_ai_is_on(tmp_path):
    # Otherwise an instance with no AI, read with a token that can't see the
    # setting, would retry its unsure recipes on every run forever.
    client = _unsure_then_ai(_http_error(500), ai_settings=_http_error(403))
    summary = ingredient_parser.run_parser(client, _outage_config(tmp_path, strategies=_ALL_PARSERS))

    assert summary.tagged_for_review == 1
    assert summary.ai_no_answer == 0


def test_a_429_is_retried_even_when_mealie_wont_say_if_ai_is_on(tmp_path):
    client = _unsure_then_ai(_http_error(429), ai_settings=_http_error(403))
    summary = ingredient_parser.run_parser(client, _outage_config(tmp_path, strategies=_ALL_PARSERS))

    assert summary.ai_no_answer == 1
    assert summary.tagged_for_review == 0


def test_older_mealie_reports_ai_in_about():
    client = MagicMock()

    def request_json(method, path, **kwargs):
        if path == "/app/about":
            return {"enableOpenai": False}
        raise _http_error(404)

    client.request_json.side_effect = request_json
    assert ingredient_parser._mealie_ai_ready(client) is False


def test_run_stops_asking_a_failing_ai_but_keeps_going(tmp_path):
    weak = _parsed("flour")
    weak["confidence"] = {"average": 0.2}
    ai_calls = []

    def parse(lines, strategy):
        if strategy == "openai":
            ai_calls.append(lines)
            raise _http_error(500)
        return [weak]

    limit = ingredient_parser.AI_PAUSE_AFTER
    client = _unsure_then_ai(_http_error(500), ai_settings=_AI_ON)
    client.get_recipes.return_value = [_one_line_recipe(f"r{i}") for i in range(limit + 3)]
    client.parse_ingredients.side_effect = parse
    summary = ingredient_parser.run_parser(client, _outage_config(tmp_path, strategies=_ALL_PARSERS))

    assert len(ai_calls) == limit
    assert summary.ai_no_answer == limit + 3  # every recipe was reached, none tagged
    assert summary.tagged_for_review == 0


def test_ai_answering_unsure_still_goes_to_review(tmp_path):
    weak = _parsed("flour")
    weak["confidence"] = {"average": 0.2}
    client = _unsure_then_ai([weak], ai_settings=_AI_ON)
    summary = ingredient_parser.run_parser(client, _outage_config(tmp_path, strategies=_ALL_PARSERS))

    assert summary.tagged_for_review == 1
    assert summary.ai_no_answer == 0


def test_a_capped_preview_reports_only_this_run(tmp_path):
    """#241: two candidates, earlier previews' recipes not added to "Parsed"."""
    earlier = {"updated_at": "2026-01-01T00:00:00Z", "status": "planned_parse", "checked_at": "x"}
    recipes = []
    for slug in ("seen-1", "seen-2", "new-1", "new-2", "new-3"):
        recipe = _plain_recipe(slug)
        recipe["updatedAt"] = "2026-01-01T00:00:00Z"
        del recipe["hasParsedIngredients"]  # the scan cache is used only then
        recipes.append(recipe)
    (tmp_path / "cache.json").write_text(json.dumps({"seen-1": earlier, "seen-2": earlier}))
    base = _run_config(tmp_path, dry_run=True).__dict__
    client = _run_client(recipes[0], [_parsed("flour"), _parsed("milk")])
    client.get_recipes.return_value = recipes
    client.get_recipe.side_effect = lambda slug: next(r for r in recipes if r["slug"] == slug)

    capped = ingredient_parser.run_parser(client, ingredient_parser.ParserRunConfig(**{**base, "no_cache": False, "max_recipes": 2}))
    assert capped.total_candidates == 2
    assert capped.planned_earlier == 0

    (tmp_path / "cache.json").write_text(json.dumps({"seen-1": earlier, "seen-2": earlier}))
    whole = ingredient_parser.run_parser(client, ingredient_parser.ParserRunConfig(**{**base, "no_cache": False}))
    assert whole.planned_earlier == 2


def test_run_parser_keeps_the_line_as_written_in_original_text(tmp_path):
    """#241: "1 ½ cups milk" stays as written, not the "1 1/2 cups milk" the parser was sent."""
    recipe = {**_plain_recipe(), "recipeIngredient": [_raw_ing("1 ½ cups milk"), _raw_ing('1" piece ginger')]}
    milk, ginger = _parsed("milk", 1.5), _parsed("ginger")
    milk["ingredient"]["originalText"] = "1 1/2 cups milk"
    ginger["ingredient"]["originalText"] = "1 inch piece ginger"
    client = _run_client(recipe, [milk, ginger])
    summary = ingredient_parser.run_parser(client, _run_config(tmp_path))
    assert summary.parsed_successfully == 1
    sent_lines = client.parse_ingredients.call_args.args[0]
    assert sent_lines == ["1 1/2 cups milk", "1 inch piece ginger"]
    patched = client.patch_recipe_ingredients.call_args.args[1]
    assert [item["originalText"] for item in patched] == ["1 ½ cups milk", '1" piece ginger']


@pytest.mark.parametrize(("now", "saved"), [("t0", True), ("t1", False)])
def test_the_mid_run_check_works_on_prefetched_recipes(tmp_path, monkeypatch, now, saved):
    """List rows have no ingredients, so the prefetch reads them; the check before saving must still run."""
    full = {**_plain_recipe(), "updatedAt": "t0"}
    row = {"slug": "plain", "name": "plain", "hasParsedIngredients": False, "tags": [], "updatedAt": "t0"}

    class PrefetchClient:
        def __init__(self, **_kwargs):
            pass

        def get_recipe(self, slug):
            return dict(full)

    monkeypatch.setattr(ingredient_parser, "MealieApiClient", PrefetchClient)
    client = _run_client(row, [_parsed("flour"), _parsed("milk")])
    client.get_recipe.return_value = {**full, "updatedAt": now}  # just before saving
    summary = ingredient_parser.run_parser(client, _run_config(tmp_path))
    assert client.patch_recipe_ingredients.called is saved
    assert summary.changed_during_run == (0 if saved else 1)
