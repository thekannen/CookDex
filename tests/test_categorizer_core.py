import json
import threading

import pytest
import requests

from cookdex.categorizer_core import MealieCategorizer, parse_json_response
from tests.fakes import FakeResponse


def test_parse_json_response_handles_json_fence():
    raw = "```json\n[{\"slug\":\"abc\",\"categories\":[\"Dinner\"],\"tags\":[\"Quick\"]}]\n```"
    parsed = parse_json_response(raw)
    assert isinstance(parsed, list)
    assert parsed[0]["slug"] == "abc"


def test_parse_json_response_handles_unquoted_keys_and_trailing_comma():
    raw = "[{slug: 'abc', categories: ['Dinner'], tags: ['Quick'],}]"
    parsed = parse_json_response(raw)
    assert isinstance(parsed, list)
    assert parsed[0]["categories"] == ["Dinner"]


def test_parse_json_response_repairs_missing_commas_between_fields():
    raw = '[{"slug":"abc" "categories":["Dinner"], "tags":["Quick" "Weeknight"]}]'
    parsed = parse_json_response(raw)
    assert isinstance(parsed, list)
    assert parsed[0] == {
        "slug": "abc",
        "categories": ["Dinner"],
        "tags": ["Quick", "Weeknight"],
    }


def test_parse_json_response_returns_none_for_invalid_payload():
    parsed = parse_json_response("not-json-output")
    assert parsed is None


def test_parse_json_response_rejects_repaired_bracketed_garbage():
    for raw in ("[not-json-output]", '[{"slug":}]', "{bad}"):
        assert parse_json_response(raw) is None


def test_parse_json_response_returns_none_for_empty_and_none():
    assert parse_json_response("") is None
    assert parse_json_response("   ") is None
    assert parse_json_response(None) is None


def test_parse_json_response_valid_json_passes_through():
    raw = '[{"slug":"abc","categories":["Dinner"],"tags":["Quick"],"tools":["Blender"]}]'
    parsed = parse_json_response(raw)
    assert isinstance(parsed, list)
    assert parsed[0]["slug"] == "abc"
    assert parsed[0]["tools"] == ["Blender"]


def test_parse_json_response_does_not_corrupt_urls_in_values():
    raw = '[{"slug":"test","url":"https://example.com","categories":["Dinner"]}]'
    parsed = parse_json_response(raw)
    assert isinstance(parsed, list)
    assert parsed[0]["url"] == "https://example.com"


def test_parse_json_response_does_not_double_quote_keys():
    raw = '{"slug": "test", "categories": ["Dinner"]}'
    parsed = parse_json_response(raw)
    assert isinstance(parsed, dict) or isinstance(parsed, list)
    if isinstance(parsed, dict):
        assert parsed["slug"] == "test"


def test_parse_json_response_preserves_apostrophes():
    raw = '[{"slug":"grandmas-pie","tags":["Grandma\'s Favorite"]}]'
    parsed = parse_json_response(raw)
    assert isinstance(parsed, list)
    assert "Grandma's Favorite" in parsed[0]["tags"]


def test_parse_json_response_handles_preamble_text():
    raw = "Here are the categorized recipes:\n\n" + \
          '[{"slug":"abc","categories":["Dinner"],"tags":["Quick"]}]'
    parsed = parse_json_response(raw)
    assert isinstance(parsed, list)
    assert parsed[0]["slug"] == "abc"


def test_parse_json_response_handles_postamble_text():
    raw = '[{"slug":"abc","categories":["Dinner"]}]\n\nI hope this helps!'
    parsed = parse_json_response(raw)
    assert isinstance(parsed, list)
    assert parsed[0]["slug"] == "abc"


def test_parse_json_response_handles_truncated_array():
    raw = '[{"slug":"abc","categories":["Dinner"]},{"slug":"def","categories":["Lu'
    parsed = parse_json_response(raw)
    assert isinstance(parsed, list)
    assert len(parsed) >= 1
    assert parsed[0]["slug"] == "abc"


def test_parse_json_response_salvages_complete_items_from_mid_object_truncation():
    raw = """[
  {
    "slug": "chicken-pot-pie",
    "categories": ["Dinner"],
    "tags": ["Quick"],
    "tools": ["Blender"]
  },
  {
    "slug": "mamma-s-meatloa"""

    parsed = parse_json_response(raw)

    assert isinstance(parsed, list)
    assert parsed == [
        {
            "slug": "chicken-pot-pie",
            "categories": ["Dinner"],
            "tags": ["Quick"],
            "tools": ["Blender"],
        }
    ]


def test_parse_json_response_handles_truncated_after_comma():
    raw = '[{"slug":"abc","categories":["Dinner"]},'
    parsed = parse_json_response(raw)
    assert isinstance(parsed, list)
    assert parsed[0]["slug"] == "abc"


def test_parse_json_response_smart_double_quotes():
    raw = '[{\u201cslug\u201d: \u201cabc\u201d, \u201ccategories\u201d: [\u201cDinner\u201d]}]'
    parsed = parse_json_response(raw)
    assert isinstance(parsed, list)
    assert parsed[0]["slug"] == "abc"


def test_parse_json_response_unwraps_object_wrapping_array():
    raw = '{"results": [{"slug":"abc","categories":["Dinner"]}]}'
    parsed = parse_json_response(raw)
    assert isinstance(parsed, list)
    assert parsed[0]["slug"] == "abc"


def test_parse_json_response_nested_brackets_in_values():
    raw = 'Result: [{"slug":"test","note":"uses [brackets] in text","categories":["Dinner"]}]'
    parsed = parse_json_response(raw)
    assert isinstance(parsed, list)
    assert parsed[0]["note"] == "uses [brackets] in text"


def test_process_batch_logs_provider_heartbeat_for_long_ollama_batch(monkeypatch, tmp_path, capsys):
    release_query = threading.Event()
    heartbeat_seen = threading.Event()

    def fake_query(_prompt):
        assert heartbeat_seen.wait(timeout=1), "heartbeat did not log while provider request was in flight"
        release_query.set()
        return '[{"slug":"slow-recipe","categories":["Dinner"],"tags":["Weeknight"],"tools":[]}]'

    categorizer = MealieCategorizer(
        mealie_url="http://example/api",
        mealie_api_key="token",
        batch_size=1,
        max_workers=1,
        replace_existing=False,
        cache_file=tmp_path / "cache.json",
        query_text=fake_query,
        provider_name="Ollama (gemma3:4b)",
        dry_run=True,
        provider_heartbeat_seconds=0.01,
    )

    original_log = categorizer.log

    def tracking_log(message):
        if "still waiting on Ollama" in message and "progress updates when this batch returns" in message:
            heartbeat_seen.set()
        original_log(message)

    monkeypatch.setattr(categorizer, "log", tracking_log)

    categorizer.set_progress_total(1)
    categorizer.process_batch(
        [{"slug": "slow-recipe", "name": "Slow Recipe", "ingredients": []}],
        ["Dinner"],
        ["Weeknight"],
        [],
        {"dinner": {"name": "Dinner"}},
        {"weeknight": {"name": "Weeknight"}},
        {},
        batch_number=1,
        batch_total=1,
    )

    out = capsys.readouterr().out

    assert release_query.is_set()
    assert "Batch 1/1 started: sending 1 recipe(s) to Ollama" in out
    assert "still waiting on Ollama" in out
    assert "progress updates when this batch returns" in out
    assert "Batch 1/1 finished" in out


def test_update_recipe_metadata_dry_run_does_not_patch(monkeypatch, tmp_path, capsys):
    def _should_not_patch(*_args, **_kwargs):
        raise AssertionError("recipes should not be patched in dry-run mode")

    monkeypatch.setattr("cookdex.categorizer_core.MealieCategorizer._patch_recipe", lambda self, *a, **k: _should_not_patch(*a, **k))

    categorizer = MealieCategorizer(
        mealie_url="http://example/api",
        mealie_api_key="token",
        batch_size=1,
        max_workers=1,
        replace_existing=False,
        cache_file=tmp_path / "cache.json",
        query_text=lambda _prompt: "[]",
        provider_name="test",
        dry_run=True,
    )

    recipe = {"slug": "test-recipe", "recipeCategory": [], "tags": [], "tools": []}
    categories_by_name = {"dinner": {"id": "1", "name": "Dinner", "slug": "dinner", "groupId": None}}
    tags_by_name = {"quick": {"id": "2", "name": "Quick", "slug": "quick", "groupId": None}}
    tools_by_name = {"blender": {"id": "3", "name": "Blender", "slug": "blender", "groupId": None}}

    updated = categorizer.update_recipe_metadata(
        recipe,
        ["Dinner"],
        ["Quick"],
        ["Blender"],
        categories_by_name,
        tags_by_name,
        tools_by_name,
    )
    out = capsys.readouterr().out

    assert updated is True
    assert "[plan] test-recipe:" in out


def test_process_batch_dry_run_does_not_skip_cached_recipe(monkeypatch, tmp_path):
    categorizer = MealieCategorizer(
        mealie_url="http://example/api",
        mealie_api_key="token",
        batch_size=1,
        max_workers=1,
        replace_existing=False,
        cache_file=tmp_path / "cache.json",
        query_text=lambda _prompt: "[]",
        provider_name="test",
        dry_run=True,
    )
    categorizer.cache = {"cached-recipe": {"categories": ["Dinner"], "tags": ["Quick"], "tools": ["Blender"]}}

    recipe = {
        "slug": "cached-recipe",
        "name": "Cached Recipe",
        "ingredients": [],
        "recipeCategory": [],
        "tags": [],
        "tools": [],
    }

    prompts: list[str] = []

    def fake_safe_query_with_retry(prompt_text, retries=None):
        prompts.append(prompt_text)
        return [{"slug": "cached-recipe", "categories": ["Dinner"], "tags": ["Quick"], "tools": ["Blender"]}]

    updates = []

    def fake_update(recipe_data, categories, tags, tools, categories_lookup, tags_lookup, tools_lookup):
        updates.append((recipe_data["slug"], categories, tags, tools))
        return True

    monkeypatch.setattr(categorizer, "safe_query_with_retry", fake_safe_query_with_retry)
    monkeypatch.setattr(categorizer, "update_recipe_metadata", fake_update)

    categorizer.process_batch(
        [recipe],
        ["Dinner"],
        ["Quick"],
        ["Blender"],
        {"dinner": {"name": "Dinner"}},
        {"quick": {"name": "Quick"}},
        {"blender": {"name": "Blender"}},
    )

    assert prompts
    assert updates == [("cached-recipe", ["Dinner"], ["Quick"], ["Blender"])]


def test_process_batch_falls_back_to_per_recipe_when_batch_parse_fails(monkeypatch, tmp_path):
    categorizer = MealieCategorizer(
        mealie_url="http://example/api",
        mealie_api_key="token",
        batch_size=2,
        max_workers=1,
        replace_existing=False,
        cache_file=tmp_path / "cache.json",
        query_text=lambda _prompt: "[]",
        provider_name="test",
        dry_run=True,
    )

    recipes = [
        {"slug": "recipe-one", "name": "One", "ingredients": [], "recipeCategory": [], "tags": [], "tools": []},
        {"slug": "recipe-two", "name": "Two", "ingredients": [], "recipeCategory": [], "tags": [], "tools": []},
    ]

    def fake_safe_query_with_retry(prompt_text, retries=None):
        if "slug=recipe-one" in prompt_text and "slug=recipe-two" in prompt_text:
            return None
        if "slug=recipe-one" in prompt_text and "food recipe classifier" in prompt_text:
            return [{"slug": "recipe-one", "categories": ["Dinner"], "tags": ["Quick"], "tools": ["Blender"]}]
        if "slug=recipe-two" in prompt_text and "food recipe classifier" in prompt_text:
            return [{"slug": "recipe-two", "categories": ["Dinner"], "tags": ["Comfort Food"], "tools": ["Dutch Oven"]}]
        return None

    updates = []

    def fake_update(recipe_data, categories, tags, tools, categories_lookup, tags_lookup, tools_lookup):
        updates.append((recipe_data["slug"], categories, tags, tools))
        return True

    monkeypatch.setattr(categorizer, "safe_query_with_retry", fake_safe_query_with_retry)
    monkeypatch.setattr(categorizer, "update_recipe_metadata", fake_update)

    categorizer.process_batch(
        recipes,
        ["Dinner"],
        ["Quick", "Comfort Food"],
        ["Blender", "Dutch Oven"],
        {"dinner": {"name": "Dinner"}},
        {
            "quick": {"name": "Quick"},
            "comfort food": {"name": "Comfort Food"},
        },
        {"blender": {"name": "Blender"}, "dutch oven": {"name": "Dutch Oven"}},
    )

    assert updates == [
        ("recipe-one", ["Dinner"], ["Quick"], ["Blender"]),
        ("recipe-two", ["Dinner"], ["Comfort Food"], ["Dutch Oven"]),
    ]


def test_process_batch_falls_back_for_missing_entries_from_partial_batch_response(monkeypatch, tmp_path):
    categorizer = MealieCategorizer(
        mealie_url="http://example/api",
        mealie_api_key="token",
        batch_size=2,
        max_workers=1,
        replace_existing=False,
        cache_file=tmp_path / "cache.json",
        query_text=lambda _prompt: "[]",
        provider_name="test",
        dry_run=True,
    )

    recipes = [
        {"slug": "recipe-one", "name": "One", "ingredients": [], "recipeCategory": [], "tags": [], "tools": []},
        {"slug": "recipe-two", "name": "Two", "ingredients": [], "recipeCategory": [], "tags": [], "tools": []},
    ]

    def fake_safe_query_with_retry(prompt_text, retries=None):
        if "slug=recipe-one" in prompt_text and "slug=recipe-two" in prompt_text:
            return [{"slug": "recipe-one", "categories": ["Dinner"], "tags": ["Quick"], "tools": ["Blender"]}]
        if "slug=recipe-two" in prompt_text and "slug=recipe-one" not in prompt_text:
            return [{"slug": "recipe-two", "categories": ["Dinner"], "tags": ["Comfort Food"], "tools": ["Dutch Oven"]}]
        return None

    updates = []

    def fake_update(recipe_data, categories, tags, tools, categories_lookup, tags_lookup, tools_lookup):
        updates.append((recipe_data["slug"], categories, tags, tools))
        return True

    monkeypatch.setattr(categorizer, "safe_query_with_retry", fake_safe_query_with_retry)
    monkeypatch.setattr(categorizer, "update_recipe_metadata", fake_update)

    categorizer.process_batch(
        recipes,
        ["Dinner"],
        ["Quick", "Comfort Food"],
        ["Blender", "Dutch Oven"],
        {"dinner": {"name": "Dinner"}},
        {
            "quick": {"name": "Quick"},
            "comfort food": {"name": "Comfort Food"},
        },
        {"blender": {"name": "Blender"}, "dutch oven": {"name": "Dutch Oven"}},
    )

    assert updates == [
        ("recipe-one", ["Dinner"], ["Quick"], ["Blender"]),
        ("recipe-two", ["Dinner"], ["Comfort Food"], ["Dutch Oven"]),
    ]
    assert categorizer.stats["model_missing_entry_count"] == 1
    assert categorizer.stats["per_recipe_fallback_attempts"] == 1


def test_process_batch_fallback_uses_split_category_and_tag_prompts(monkeypatch, tmp_path):
    categorizer = MealieCategorizer(
        mealie_url="http://example/api",
        mealie_api_key="token",
        batch_size=1,
        max_workers=1,
        replace_existing=False,
        cache_file=tmp_path / "cache.json",
        query_text=lambda _prompt: "[]",
        provider_name="test",
        dry_run=True,
    )

    recipe = {"slug": "split-recipe", "name": "Split", "ingredients": [], "recipeCategory": [], "tags": [], "tools": []}

    def fake_safe_query_with_retry(prompt_text, retries=None):
        if "food recipe classifier" in prompt_text:
            return None
        if "food recipe category selector" in prompt_text:
            return [{"slug": "split-recipe", "categories": ["Dinner"]}]
        if "food recipe tagging assistant" in prompt_text:
            return [{"slug": "split-recipe", "tags": ["Quick"]}]
        if "food recipe kitchen tool selector" in prompt_text:
            return [{"slug": "split-recipe", "tools": ["Blender"]}]
        return None

    updates = []

    def fake_update(recipe_data, categories, tags, tools, categories_lookup, tags_lookup, tools_lookup):
        updates.append((recipe_data["slug"], categories, tags, tools))
        return True

    monkeypatch.setattr(categorizer, "safe_query_with_retry", fake_safe_query_with_retry)
    monkeypatch.setattr(categorizer, "update_recipe_metadata", fake_update)

    categorizer.process_batch(
        [recipe],
        ["Dinner"],
        ["Quick"],
        ["Blender"],
        {"dinner": {"name": "Dinner"}},
        {"quick": {"name": "Quick"}},
        {"blender": {"name": "Blender"}},
    )

    assert updates == [("split-recipe", ["Dinner"], ["Quick"], ["Blender"])]


def test_process_batch_does_not_skip_cached_when_tags_missing(monkeypatch, tmp_path):
    categorizer = MealieCategorizer(
        mealie_url="http://example/api",
        mealie_api_key="token",
        batch_size=1,
        max_workers=1,
        replace_existing=False,
        cache_file=tmp_path / "cache.json",
        query_text=lambda _prompt: "[]",
        provider_name="test",
        dry_run=False,
    )
    categorizer.cache = {"needs-tags": {"categories": ["Sauce"], "tags": []}}

    recipe = {
        "slug": "needs-tags",
        "name": "Needs Tags",
        "ingredients": [],
        "recipeCategory": [{"name": "Sauce", "slug": "sauce"}],
        "tags": [],
        "tools": [{"name": "Blender", "slug": "blender"}],
    }

    def fake_safe_query_with_retry(prompt_text, retries=None):
        return [{"slug": "needs-tags", "categories": ["Sauce"], "tags": ["Quick"], "tools": ["Blender"]}]

    updates = []

    def fake_update(recipe_data, categories, tags, tools, categories_lookup, tags_lookup, tools_lookup):
        updates.append((recipe_data["slug"], categories, tags, tools))
        return True

    monkeypatch.setattr(categorizer, "safe_query_with_retry", fake_safe_query_with_retry)
    monkeypatch.setattr(categorizer, "update_recipe_metadata", fake_update)

    categorizer.process_batch(
        [recipe],
        ["Sauce"],
        ["Quick"],
        ["Blender"],
        {"sauce": {"name": "Sauce"}},
        {"quick": {"name": "Quick"}},
        {"blender": {"name": "Blender"}},
    )

    assert updates == [("needs-tags", ["Sauce"], ["Quick"], ["Blender"])]


def test_update_recipe_metadata_cache_write_permission_error_does_not_crash(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr("cookdex.categorizer_core.MealieCategorizer._patch_recipe", lambda self, *_a, **_k: FakeResponse())

    categorizer = MealieCategorizer(
        mealie_url="http://example/api",
        mealie_api_key="token",
        batch_size=1,
        max_workers=1,
        replace_existing=False,
        cache_file=tmp_path / "cache.json",
        query_text=lambda _prompt: "[]",
        provider_name="test",
        dry_run=False,
    )

    def refuse(_path, _text, **_kwargs):
        raise PermissionError("permission denied")

    monkeypatch.setattr("cookdex.categorizer_core.atomic_write_text", refuse)

    recipe = {"slug": "perm-denied-recipe", "recipeCategory": [], "tags": [], "tools": []}
    categories_by_name = {"dinner": {"id": "1", "name": "Dinner", "slug": "dinner", "groupId": None}}
    tags_by_name = {"quick": {"id": "2", "name": "Quick", "slug": "quick", "groupId": None}}
    tools_by_name = {"blender": {"id": "3", "name": "Blender", "slug": "blender", "groupId": None}}

    updated = categorizer.update_recipe_metadata(
        recipe,
        ["Dinner"],
        ["Quick"],
        ["Blender"],
        categories_by_name,
        tags_by_name,
        tools_by_name,
    )
    out = capsys.readouterr().out

    assert updated is True
    assert categorizer.cache_enabled is False
    assert "Cache disabled: cannot write" in out


# ---------------------------------------------------------------------------
# Output protocol tests
# ---------------------------------------------------------------------------


def test_plan_line_uses_colon_separator(monkeypatch, tmp_path, capsys):
    """[plan] lines must use ':' separator for frontend parser compatibility."""
    monkeypatch.setattr("cookdex.categorizer_core.MealieCategorizer._patch_recipe", lambda self, *_a, **_k: None)

    categorizer = MealieCategorizer(
        mealie_url="http://example/api",
        mealie_api_key="token",
        batch_size=1,
        max_workers=1,
        replace_existing=False,
        cache_file=tmp_path / "cache.json",
        query_text=lambda _prompt: "[]",
        provider_name="test",
        dry_run=True,
    )

    recipe = {"slug": "my-recipe", "recipeCategory": [], "tags": [], "tools": []}
    categorizer.update_recipe_metadata(
        recipe,
        ["Dinner"],
        [],
        [],
        {"dinner": {"id": "1", "name": "Dinner", "slug": "dinner", "groupId": None}},
        {},
        {},
    )
    out = capsys.readouterr().out
    assert "[plan] my-recipe: cats=Dinner" in out
    assert "->" not in out


def test_ok_line_has_idx_total(monkeypatch, tmp_path, capsys):
    """[ok] lines must have idx/total format for frontend progress bar."""
    monkeypatch.setattr("cookdex.categorizer_core.MealieCategorizer._patch_recipe", lambda self, *_a, **_k: FakeResponse())

    categorizer = MealieCategorizer(
        mealie_url="http://example/api",
        mealie_api_key="token",
        batch_size=1,
        max_workers=1,
        replace_existing=False,
        cache_file=tmp_path / "cache.json",
        query_text=lambda _prompt: "[]",
        provider_name="test",
        dry_run=False,
    )
    categorizer.set_progress_total(10)
    categorizer.advance_progress(3)

    recipe = {"slug": "ok-recipe", "recipeCategory": [], "tags": [], "tools": []}
    categorizer.update_recipe_metadata(
        recipe,
        ["Dinner"],
        [],
        [],
        {"dinner": {"id": "1", "name": "Dinner", "slug": "dinner", "groupId": None}},
        {},
        {},
    )
    out = capsys.readouterr().out
    # Counter should be 4/10 (3 previous + 1 for this recipe)
    assert "[ok] 4/10 ok-recipe" in out


def test_summary_is_json_with_title(tmp_path, capsys):
    """print_summary must emit single-line JSON with __title__."""
    import json as _json

    categorizer = MealieCategorizer(
        mealie_url="http://example/api",
        mealie_api_key="token",
        batch_size=1,
        max_workers=1,
        replace_existing=False,
        cache_file=tmp_path / "cache.json",
        query_text=lambda _prompt: "[]",
        provider_name="test",
        dry_run=True,
    )
    categorizer.set_progress_total(100)
    categorizer.advance_progress(100)
    categorizer.print_summary()
    out = capsys.readouterr().out

    assert out.startswith("[summary] ")
    json_str = out.strip().removeprefix("[summary] ")
    data = _json.loads(json_str)
    assert data["__title__"] == "AI Categorizer"
    assert "Recipes Processed" in data
    assert "Categories Added" in data


def test_parse_json_response_unwraps_json_object_mode():
    """ChatGPT json_object mode wraps arrays in an object — must unwrap."""
    raw = '{"results": [{"slug":"a","categories":["Dinner"]},{"slug":"b","tags":["Quick"]}]}'
    parsed = parse_json_response(raw)
    assert isinstance(parsed, list)
    assert len(parsed) == 2
    assert parsed[0]["slug"] == "a"
    assert parsed[1]["slug"] == "b"


def test_parse_json_response_unwraps_various_wrapper_keys():
    """The unwrapper should work regardless of the wrapper key name."""
    for key in ("results", "recipes", "data", "items"):
        raw = f'{{"{key}": [{{"slug":"test","categories":["Lunch"]}}]}}'
        parsed = parse_json_response(raw)
        assert isinstance(parsed, list), f"Failed for wrapper key '{key}'"
        assert parsed[0]["slug"] == "test"


# ---------------------------------------------------------------------------
# Failure accounting
# ---------------------------------------------------------------------------


def _live_categorizer(tmp_path, query_text=lambda _prompt: "[]", dry_run=False):
    return MealieCategorizer(
        mealie_url="http://example/api",
        mealie_api_key="token",
        batch_size=2,
        max_workers=1,
        replace_existing=False,
        cache_file=tmp_path / "cache.json",
        query_text=query_text,
        provider_name="test",
        dry_run=dry_run,
        provider_heartbeat_seconds=0,
    )


def _stub_library(monkeypatch, categorizer, recipes):
    monkeypatch.setattr(categorizer, "get_all_recipes", lambda: recipes)
    monkeypatch.setattr(categorizer, "get_all_categories", lambda: [{"id": "1", "name": "Dinner", "slug": "dinner"}])
    monkeypatch.setattr(categorizer, "get_all_tags", lambda: [])
    monkeypatch.setattr(categorizer, "get_all_tools", lambda: [])
    monkeypatch.setattr(categorizer, "with_details", lambda targets: targets)


_DINNER = {"dinner": {"id": "1", "name": "Dinner", "slug": "dinner", "groupId": None}}


def _recipe(slug):
    return {"slug": slug, "name": slug.upper(), "ingredients": [], "recipeCategory": [], "tags": [], "tools": []}


def test_run_counts_crashed_batch_recipes_and_exits_nonzero(monkeypatch, tmp_path, capsys):
    categorizer = _live_categorizer(tmp_path)
    _stub_library(monkeypatch, categorizer, [_recipe(f"r{i}") for i in range(3)])

    def crash_first_batch(batch, *args, **kwargs):
        if batch[0]["slug"] == "r0":
            raise RuntimeError("boom")
        categorizer.advance_progress(len(batch))

    monkeypatch.setattr(categorizer, "process_batch", crash_first_batch)

    with pytest.raises(SystemExit) as exc_info:
        categorizer.run()

    assert exc_info.value.code == 1
    stats = categorizer.stats_snapshot()
    assert stats["batch_crashes"] == 1
    assert stats["batch_crash_recipes"] == 2
    out = capsys.readouterr().out
    assert "[error] Batch crashed: boom" in out
    summary = json.loads(out.strip().splitlines()[-1].removeprefix("[summary] "))
    assert summary["Crashed Batches"] == 1
    assert summary["Recipes In Crashed Batches"] == 2


def test_run_exits_nonzero_when_updates_fail(monkeypatch, tmp_path):
    """The tag pipeline reads the exit code; failed PATCHes must not look like a finished layer."""
    categorizer = _live_categorizer(
        tmp_path, query_text=lambda _p: '[{"slug":"r0","categories":["Dinner"],"tags":[],"tools":[]}]'
    )
    _stub_library(monkeypatch, categorizer, [_recipe("r0")])
    monkeypatch.setattr(categorizer, "_patch_recipe", lambda *_a, **_k: FakeResponse(500))

    with pytest.raises(SystemExit) as exc_info:
        categorizer.run()

    assert exc_info.value.code == 1
    assert categorizer.stats_snapshot()["update_failures"] == 1


def test_run_exits_zero_when_everything_succeeds(monkeypatch, tmp_path):
    categorizer = _live_categorizer(
        tmp_path, query_text=lambda _p: '[{"slug":"r0","categories":["Dinner"],"tags":[],"tools":[]}]'
    )
    _stub_library(monkeypatch, categorizer, [_recipe("r0")])
    monkeypatch.setattr(categorizer, "_patch_recipe", lambda *_a, **_k: FakeResponse(200))

    categorizer.run()  # no SystemExit
    assert categorizer.stats_snapshot()["recipes_updated"] == 1


@pytest.mark.parametrize(
    "reply",
    [
        '["a", "b"]',
        '[{"slug": 5, "categories": ["Dinner"]}]',
        '[{"slug": "r0", "categories": []}, "stray", {"slug": 7}]',
    ],
)
def test_process_batch_skips_malformed_provider_items(tmp_path, reply):
    categorizer = _live_categorizer(tmp_path, query_text=lambda _p: reply, dry_run=True)
    categorizer.query_retries = 1
    categorizer.set_progress_total(1)

    categorizer.process_batch([_recipe("r0")], ["Dinner"], ["Quick"], ["Blender"], _DINNER, {}, {})

    done, total, _ = categorizer.progress_snapshot()
    assert done == total == 1


def test_patch_connection_error_counts_update_failure(monkeypatch, tmp_path, capsys):
    categorizer = _live_categorizer(tmp_path)
    categorizer.set_progress_total(1)

    def refuse(*_args, **_kwargs):
        raise requests.ConnectionError("connection refused")

    # Patched below the shared client, so its request path is what's under test.
    monkeypatch.setattr(categorizer.client.session, "request", refuse)

    updated = categorizer.update_recipe_metadata(_recipe("r0"), ["Dinner"], [], [], _DINNER, {}, {})

    assert updated is False
    assert categorizer.stats_snapshot()["update_failures"] == 1
    assert categorizer.progress_snapshot()[0] == 1
    assert "Update failed 'r0'" in capsys.readouterr().out


def test_patch_403_slug_mismatch_still_reported(monkeypatch, tmp_path, capsys):
    categorizer = _live_categorizer(tmp_path)
    calls = []

    def fake_request(method, url, **kwargs):
        calls.append((method, url))
        response = requests.Response()
        response.status_code = 403
        return response

    monkeypatch.setattr(categorizer.client.session, "request", fake_request)

    assert categorizer.update_recipe_metadata(_recipe("r0"), ["Dinner"], [], [], _DINNER, {}, {}) is False
    assert calls == [("PATCH", "http://example/api/recipes/r0")]
    assert categorizer.stats_snapshot()["update_failures"] == 1
    assert "mealie#4915" in capsys.readouterr().out


def test_parse_json_response_reads_an_answer_wrapped_in_prose_and_a_fence():
    # A server that ignores the answer schema (some llama.cpp builds with LFM2's
    # template) can get a chatty reply around the JSON.
    reply = 'Here are the labels:\n```json\n[{"slug": "soup", "categories": ["Dinner"], "tags": [], "tools": []}]\n```\nLet me know!'
    assert parse_json_response(reply) == [{"slug": "soup", "categories": ["Dinner"], "tags": [], "tools": []}]


def test_parse_json_response_wraps_a_lone_recipe_entry_in_a_list():
    # Asked about one recipe, models often answer with the entry itself
    # instead of a list holding it (issue 218).
    entry = {"slug": "frijoles-charros", "categories": ["Soup"], "tags": ["Beans", "Mexican"], "tools": []}
    assert parse_json_response(json.dumps(entry)) == [entry]
    assert parse_json_response("```json\n" + json.dumps(entry) + "\n```") == [entry]
    # A wrapped list and a bare list are unchanged.
    assert parse_json_response(json.dumps({"results": [entry]})) == [entry]
    assert parse_json_response(json.dumps([entry])) == [entry]


def test_single_recipe_object_answer_is_classified_without_fallbacks(monkeypatch):
    categorizer = MealieCategorizer.__new__(MealieCategorizer)
    answers = []

    def query_text(prompt):
        answers.append(prompt)
        return json.dumps({"slug": "frijoles-charros", "categories": ["Soup"], "tags": ["Mexican"], "tools": ["Dutch Oven"]})

    categorizer.query_text = query_text
    categorizer.query_retries = 1
    categorizer.query_retry_base_seconds = 0
    categorizer._throttle = lambda: None
    categorizer.log = lambda message: None
    categorizer.increment_stat = lambda name: None
    parsed = categorizer.safe_query_with_retry("prompt")
    entry = categorizer.extract_entry_for_slug(parsed, "frijoles-charros")
    assert entry["categories"] == ["Soup"] and entry["tools"] == ["Dutch Oven"]
    assert len(answers) == 1


def test_parse_json_response_leaves_other_lone_objects_alone():
    assert parse_json_response('{"error": "rate limited"}') == {"error": "rate limited"}


def _apply_categorizer(tmp_path):
    return MealieCategorizer(
        mealie_url="http://example/api",
        mealie_api_key="token",
        batch_size=1,
        max_workers=1,
        replace_existing=False,
        cache_file=tmp_path / "cache.json",
        query_text=lambda _prompt: "[]",
        provider_name="test",
        dry_run=False,
    )


@pytest.mark.parametrize(("fresh_stamp", "patched"), [
    ("2026-11-29T10:00:00", True),
    ("2026-11-29T10:00:00Z", True),  # #253: same instant, written another way
    ("2026-11-29T10:05:00", False),
])
def test_update_recipe_metadata_leaves_a_recipe_edited_during_the_run(monkeypatch, tmp_path, fresh_stamp, patched):
    """R5: the tag lists come from the copy read at the start; a recipe edited since is skipped."""
    sent = []
    monkeypatch.setattr(
        "cookdex.categorizer_core.MealieCategorizer._patch_recipe",
        lambda self, slug, payload: sent.append(slug) or type("R", (), {"status_code": 200, "text": "", "json": lambda s: {}})(),
    )
    categorizer = _apply_categorizer(tmp_path)
    monkeypatch.setattr(categorizer.client, "get_recipe", lambda slug: {"slug": slug, "updatedAt": fresh_stamp, "tags": [{"slug": "new"}]})
    recipe = {"slug": "soup", "updatedAt": "2026-11-29T10:00:00", "recipeCategory": [], "tags": [], "tools": []}
    tags_by_name = {"quick": {"id": "2", "name": "Quick", "slug": "quick", "groupId": None}}

    categorizer.update_recipe_metadata(recipe, [], ["Quick"], [], {}, tags_by_name, {})

    assert (sent == ["soup"]) is patched
    assert categorizer.stats.get("changed_during_run", 0) == (0 if patched else 1)
