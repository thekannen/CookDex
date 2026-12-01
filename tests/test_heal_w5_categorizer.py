"""AI categorizer: failure counting, long and repeated slugs, reviewed applies
that can't read a recipe, and removals in a Re-categorize All preview."""
import json
import re

import pytest

from cookdex import categorizer_core
from test_categorize_preview import RUN_ID, _apply_plan, _items, _Library, _recipe, run_env  # noqa: F401


def _slugs_in(prompt):
    return re.findall(r"slug=(\S+) \|", prompt)


def test_working_per_recipe_fallback_resets_the_failure_count(monkeypatch, tmp_path, run_env):  # noqa: F811
    library = _Library([_recipe(f"r{i}") for i in range(8)])

    def answer(prompt):
        library.prompts.append(prompt)
        slugs = _slugs_in(prompt)
        if len(slugs) > 1:
            return "not json"  # a small local model can't answer a whole batch
        return json.dumps([{"slug": slugs[0], "categories": ["Dinner"], "tags": [], "tools": []}])

    library.answer = answer
    cat = library.categorizer(monkeypatch, tmp_path, dry_run=True)
    cat.batch_size = 2
    cat.query_retry_base_seconds = 0
    # Each retry still waits a random moment; don't really wait for it.
    monkeypatch.setattr(categorizer_core.time, "sleep", lambda _seconds: None)
    cat.run()
    stats = cat.stats_snapshot()
    assert stats["fallback_batches"] == 4
    assert stats["recipes_planned"] == 8


def test_long_slug_is_sent_whole_and_matched(monkeypatch, tmp_path, run_env):  # noqa: F811
    slug = "grandmas-famous-slow-cooker-beef-and-barley-soup-with-root-vegetables-and-fresh-herbs"
    assert len(slug) > 80
    library = _Library([_recipe(slug)])
    cat = library.categorizer(monkeypatch, tmp_path, dry_run=True)
    cat.run()
    assert f"slug={slug} |" in library.asked[0]
    stats = cat.stats_snapshot()
    assert stats["recipes_planned"] == 1
    assert stats["fallback_batches"] == 0
    assert len(library.asked) == 1


def test_repeated_slug_from_the_model_is_skipped(monkeypatch, tmp_path, run_env):  # noqa: F811
    library = _Library([_recipe("soup")])

    def answer(prompt):
        library.prompts.append(prompt)
        return json.dumps([
            {"slug": "soup", "categories": ["Dinner"], "tags": [], "tools": []},
            {"slug": "soup", "categories": ["Lunch"], "tags": [], "tools": []},
        ])

    library.answer = answer
    library.categorizer(monkeypatch, tmp_path, dry_run=False).run()
    assert [payload["recipeCategory"][0]["name"] for _slug, payload in library.patches] == ["Dinner"]


def test_reviewed_apply_counts_an_unreadable_recipe_as_an_error(monkeypatch, tmp_path, run_env):  # noqa: F811
    library = _Library([_recipe("soup")])
    library.categorizer(monkeypatch, tmp_path, dry_run=True).run()

    _apply_plan(monkeypatch)
    cat = library.categorizer(monkeypatch, tmp_path, dry_run=False)
    # The real with_details hands back the listed recipe when it can't be opened.
    monkeypatch.setattr(cat, "with_details", lambda targets: targets)
    with pytest.raises(SystemExit) as exc_info:
        cat.run()
    assert exc_info.value.code == 1
    assert library.patches == []
    item = _items(run_env)["soup"]
    assert item["status"] == "error"
    assert "changed" not in item["error"]


def test_recategorize_all_preview_lists_what_it_removes(monkeypatch, tmp_path, run_env):  # noqa: F811
    hand_tag = {"id": "t2", "name": "Spicy", "slug": "spicy"}
    hand_cat = {"id": "2", "name": "Lunch", "slug": "lunch"}
    library = _Library([_recipe("soup", tags=[hand_tag], recipeCategory=[hand_cat])])
    library.categorizer(monkeypatch, tmp_path, dry_run=True, replace_existing=True).run()
    item = _items(run_env)["soup"]
    assert item["replace"] is True
    assert (item["categories"], item["tags"]) == (["Dinner"], ["Quick"])
    assert item["removed"] == {"categories": ["Lunch"], "tags": ["Spicy"], "tools": []}


def test_preview_without_replace_has_no_removed_key(monkeypatch, tmp_path, run_env):  # noqa: F811
    library = _Library([_recipe("soup")])
    library.categorizer(monkeypatch, tmp_path, dry_run=True).run()
    assert "removed" not in _items(run_env)["soup"]
